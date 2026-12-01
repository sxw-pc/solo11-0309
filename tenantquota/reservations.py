"""Atomically charge a request against every inherited entitlement level."""
from . import borrowing, grants
from .domain import Invalid, boolean, identity, integer, result, row

SCHEMA = """
CREATE TABLE IF NOT EXISTS holds(
    hold TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES scopes(scope),
    epoch INTEGER NOT NULL REFERENCES epochs(epoch), opened INTEGER NOT NULL,
    expires INTEGER NOT NULL, requested INTEGER NOT NULL, state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hold_meters(
    hold TEXT NOT NULL REFERENCES holds(hold), meter TEXT NOT NULL, PRIMARY KEY(hold,meter)
);
CREATE TABLE IF NOT EXISTS charges(
    hold TEXT NOT NULL REFERENCES holds(hold), level INTEGER NOT NULL,
    scope TEXT NOT NULL REFERENCES scopes(scope), payer TEXT NOT NULL REFERENCES scopes(scope),
    units INTEGER NOT NULL CHECK(units>0), refund INTEGER NOT NULL DEFAULT 0,
    CHECK(refund>=0 AND refund<=units), PRIMARY KEY(hold,level,payer)
);
CREATE INDEX IF NOT EXISTS payer_charges ON charges(payer,hold);
"""


def meter_names(meters):
    if not isinstance(meters,list) or not 1 <= len(meters) <= 32:
        raise Invalid("hold requires 1–32 meters")
    values = [identity(meter) for meter in meters]
    if len(set(values)) != len(values):
        raise Invalid("duplicate hold meter")
    return sorted(values)


def reserve(db, hold, tenant, epoch, at, expires, units, burst, meters,
            proof_budget=borrowing.DEFAULT_PROOF_BUDGET):
    identity(hold)
    identity(tenant)
    integer(epoch,"epoch",1)
    integer(at,"at")
    integer(expires,"expires",at+1)
    integer(units,"units",1,10_000)
    boolean(burst,"burst")
    meters = meter_names(meters)
    if row(db,"SELECT 1 FROM holds WHERE hold=?",hold):
        raise Invalid("hold already exists")
    book = grants.current(db)
    if not book or epoch != book["epoch"] or at < book["starts"] or not grants.advance(db,at):
        return result("reservation_epoch_fenced",hold=hold,active=book["epoch"] if book else None)
    rights = grants.effective(db,epoch)
    chain = grants.lineage(rights,tenant)
    if len(chain) < 2 or row(db,"SELECT 1 FROM scopes WHERE parent=?",tenant):
        return result("leaf_entitlement_required",hold=hold,tenant=tenant)
    charges = []
    credentials = []
    for level,basis in enumerate(chain):
        scope = basis["scope"]
        used,_ = borrowing.usage(db,epoch,scope)
        floors = borrowing.protected_headroom(db,epoch,chain[level+1],rights) if level+1 < len(chain) else 0
        own = min(units,max(0,basis["cap"]-used-floors))
        shortfall = units-own
        if own:
            charges.append((hold,level,scope,scope,own))
        if shortfall:
            plan = borrowing.plan_loans(db,epoch,at,basis,rights,shortfall,proof_budget) if burst and level else None
            if plan is None:
                return result("reservation_denied",hold=hold,scope=scope,own_units=own,
                              missing=shortfall,sibling_floor=floors)
            if plan.get("status") == "proof_pending":
                # Recoverable: nothing has been written, no unit is debited and
                # the caller may retry once another proof window is available.
                return result("allocation_proof_pending",hold=hold,scope=scope,missing=shortfall,
                              budget=plan["budget"],required_comparisons=plan["required_comparisons"],
                              funder_count=plan["funder_count"],recoverable=True)
            if not borrowing.verify_credential(plan):
                return result("allocation_proof_invalid",hold=hold,scope=scope)
            credentials.append((level,plan))
            charges.extend((hold,level,scope,donor,value) for donor,value in plan["loans"])
    db.execute("INSERT INTO holds VALUES(?,?,?,?,?,?,'open')",(hold,tenant,epoch,at,expires,units))
    db.executemany("INSERT INTO hold_meters VALUES(?,?)",[(hold,meter) for meter in meters])
    db.executemany("INSERT INTO charges(hold,level,scope,payer,units) VALUES(?,?,?,?,?)",charges)
    borrowing.save_credentials(db,hold,credentials)
    return result("reserved",hold=hold,epoch=epoch,meters=meters,
                  proof_budget=proof_budget,
                  comparisons=sum(evidence["comparisons"] for _,evidence in credentials),
                  credentials=[evidence for _,evidence in credentials],
                  charges=[{"scope":scope,"payer":payer,"units":value}
                           for _,_,scope,payer,value in charges])


def inspect(db, epoch, scope):
    integer(epoch,"epoch",1)
    identity(scope)
    basis = grants.effective(db,epoch).get(scope)
    if not basis:
        return result("entitlement_missing",epoch=epoch,scope=scope)
    used,own = borrowing.usage(db,epoch,scope)
    return result("balance",epoch=epoch,scope=scope,cap=basis["cap"],charged=used,own=own,
                  borrowed=borrowing.borrowed(db,epoch,scope),free=max(0,basis["cap"]-used))
