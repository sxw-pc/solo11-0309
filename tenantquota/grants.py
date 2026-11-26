"""Immutable hierarchy, staged entitlement books, and quota epoch activation."""
from .domain import Invalid, identity, integer, result, row

SCHEMA = """
CREATE TABLE IF NOT EXISTS scopes(
    scope TEXT PRIMARY KEY, parent TEXT REFERENCES scopes(scope), kind TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pool ON scopes(kind) WHERE kind='pool';
CREATE TABLE IF NOT EXISTS epochs(
    epoch INTEGER PRIMARY KEY, starts INTEGER UNIQUE NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grants(
    epoch INTEGER NOT NULL REFERENCES epochs(epoch), scope TEXT NOT NULL REFERENCES scopes(scope),
    cap INTEGER NOT NULL, protected INTEGER NOT NULL, borrow_cap INTEGER NOT NULL,
    PRIMARY KEY(epoch,scope)
);
CREATE TABLE IF NOT EXISTS quota_clock(singleton INTEGER PRIMARY KEY CHECK(singleton=1),at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS carry(
    epoch INTEGER NOT NULL REFERENCES epochs(epoch), hold TEXT NOT NULL REFERENCES holds(hold),
    scope TEXT NOT NULL REFERENCES scopes(scope), units INTEGER NOT NULL, released INTEGER,
    PRIMARY KEY(epoch,hold,scope)
);
"""


def scope(db, scope, parent=None):
    identity(scope)
    if parent is not None:
        identity(parent)
    if row(db,"SELECT 1 FROM scopes WHERE scope=?",scope):
        raise Invalid("scope already exists")
    if row(db,"SELECT 1 FROM epochs WHERE state!='staged'"):
        return result("topology_frozen",scope=scope)
    if parent is None and row(db,"SELECT 1 FROM scopes WHERE parent IS NULL"):
        return result("pool_exists",scope=scope)
    if parent and not row(db,"SELECT 1 FROM scopes WHERE scope=?",parent):
        return result("parent_missing",scope=scope)
    db.execute("INSERT INTO scopes VALUES(?,?,?)",(scope,parent,"pool" if parent is None else "tenant"))
    return result("scope_registered",scope=scope)


def epoch(db, epoch, starts):
    integer(epoch,"epoch",1)
    integer(starts,"starts")
    previous = row(db,"SELECT * FROM epochs ORDER BY epoch DESC")
    clock = row(db,"SELECT at FROM quota_clock")
    if (epoch != (previous["epoch"]+1 if previous else 1) or
        previous and starts <= previous["starts"] or clock and starts <= clock["at"]):
        return result("epoch_order_conflict",epoch=epoch)
    db.execute("INSERT INTO epochs VALUES(?,?,'staged')",(epoch,starts))
    return result("epoch_staged",epoch=epoch)


def grant(db, epoch, scope, cap, protected, borrow_cap):
    integer(epoch,"epoch",1)
    identity(scope)
    integer(cap,"cap")
    integer(protected,"protected",0,cap)
    integer(borrow_cap,"borrow_cap")
    basis = row(db,"SELECT * FROM scopes WHERE scope=?",scope)
    book = row(db,"SELECT state FROM epochs WHERE epoch=?",epoch)
    if not basis or not book or book["state"] != "staged":
        return result("grant_book_unavailable",scope=scope)
    if basis["parent"] is None and (borrow_cap or protected):
        raise Invalid("the pool cannot borrow or have a sibling guarantee")
    db.execute("INSERT OR REPLACE INTO grants VALUES(?,?,?,?,?)",(epoch,scope,cap,protected,borrow_cap))
    return result("grant_staged",epoch=epoch,scope=scope)


def effective(db, epoch):
    """An omitted node inherits the nearest explicit cap, without an independent guarantee."""
    return {r["scope"]:r for r in db.execute("""WITH RECURSIVE rights(scope,parent,cap,protected,borrow_cap,basis) AS (
        SELECT s.scope,s.parent,g.cap,g.protected,g.borrow_cap,s.scope FROM scopes s
        JOIN grants g ON g.scope=s.scope AND g.epoch=? WHERE s.parent IS NULL
        UNION ALL
        SELECT s.scope,s.parent,COALESCE(g.cap,r.cap),COALESCE(g.protected,0),COALESCE(g.borrow_cap,0),
               CASE WHEN g.scope IS NULL THEN r.basis ELSE s.scope END
        FROM scopes s JOIN rights r ON r.scope=s.parent LEFT JOIN grants g ON g.scope=s.scope AND g.epoch=?
    ) SELECT * FROM rights ORDER BY scope""",(epoch,epoch))}


def lineage(rights, tenant):
    parents = []
    current = rights.get(tenant)
    while current is not None:
        parents.append(current)
        current = rights.get(current["parent"])
    return list(reversed(parents))


def clock(db, at):
    last = row(db,"SELECT at FROM quota_clock")
    return last is None or at >= last["at"]


def advance(db, at):
    if not clock(db,at):
        return False
    db.execute("INSERT OR REPLACE INTO quota_clock VALUES(1,?)",(at,))
    return True


def current(db):
    return row(db,"SELECT * FROM epochs WHERE state='active'")


def activate(db, epoch, at):
    integer(epoch,"epoch",1)
    integer(at,"at")
    book = row(db,"SELECT * FROM epochs WHERE epoch=?",epoch)
    previous = current(db)
    if not book or book["state"] != "staged" or (previous and epoch != previous["epoch"]+1) or (
        not previous and epoch != 1
    ) or at < book["starts"] or not clock(db,at):
        return result("activation_fenced",epoch=epoch)
    rights = effective(db,epoch)
    if not rights:
        return result("pool_grant_required",epoch=epoch)
    child_floors = {}
    for basis in rights.values():
        parent = basis["parent"]
        if parent:
            child_floors[parent] = child_floors.get(parent,0) + basis["protected"]
            if basis["cap"] > rights[parent]["cap"]:
                return result("grant_exceeds_parent",epoch=epoch,scope=basis["scope"])
    for parent,total in sorted(child_floors.items()):
        if total > rights[parent]["cap"]:
            return result("protection_overbooked",epoch=epoch,scope=parent,required=total)
    advance(db,at)
    if previous:
        db.execute("UPDATE epochs SET state='historical' WHERE epoch=?",(previous["epoch"],))
    db.execute("UPDATE epochs SET state='active' WHERE epoch=?",(epoch,))
    # Carry every unresolved hold's original payer vector, including lending siblings.
    db.execute("""INSERT INTO carry(epoch,hold,scope,units,released)
        SELECT ?,c.hold,c.payer,SUM(c.units),NULL FROM charges c JOIN holds h USING(hold)
        WHERE h.state IN ('open','review') GROUP BY c.hold,c.payer""",(epoch,))
    carry_total = row(db,"SELECT COALESCE(SUM(units),0) FROM carry WHERE epoch=?",epoch)[0]
    return result("epoch_activated",epoch=epoch,carry_units_by_level=carry_total)


def inspect(db, epoch, tenant):
    integer(epoch,"epoch",1)
    identity(tenant)
    rights = effective(db,epoch)
    chain = lineage(rights,tenant)
    return result("entitlement_found" if chain else "entitlement_missing",epoch=epoch,
                  chain=[dict(r) for r in chain])
