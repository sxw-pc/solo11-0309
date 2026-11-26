"""Protected sibling pledges and deterministic weighted spreading of loan exposure."""
from fractions import Fraction
import heapq

from . import grants
from .domain import identity, integer, result, row

SCHEMA = """
CREATE TABLE IF NOT EXISTS pledges(
    epoch INTEGER NOT NULL REFERENCES epochs(epoch),
    donor TEXT NOT NULL REFERENCES scopes(scope), borrower TEXT NOT NULL REFERENCES scopes(scope),
    cap INTEGER NOT NULL, weight INTEGER NOT NULL, starts INTEGER NOT NULL,
    expires INTEGER NOT NULL, revoked INTEGER,
    PRIMARY KEY(epoch,donor,borrower)
);
"""


def pledge(db, epoch, donor, borrower, cap, weight, starts, expires):
    integer(epoch,"epoch",1)
    identity(donor)
    identity(borrower)
    integer(cap,"cap",1)
    integer(weight,"weight",1,1000)
    integer(starts,"starts")
    integer(expires,"expires",starts+1)
    book = row(db,"SELECT * FROM epochs WHERE epoch=?",epoch)
    right = row(db,"SELECT parent FROM scopes WHERE scope=?",donor)
    sibling = row(db,"SELECT parent FROM scopes WHERE scope=?",borrower)
    if not book or book["state"] == "historical" or not right or not sibling or not right["parent"] or (
        donor == borrower or right["parent"] != sibling["parent"] or starts < book["starts"]
    ):
        return result("pledge_scope_invalid",donor=donor,borrower=borrower)
    if not grants.clock(db,starts):
        return result("pledge_retroactive",donor=donor)
    if row(db,"SELECT 1 FROM pledges WHERE epoch=? AND donor=? AND borrower=?",epoch,donor,borrower):
        return result("pledge_exists",donor=donor,borrower=borrower)
    db.execute("INSERT INTO pledges VALUES(?,?,?,?,?,?,?,NULL)",(epoch,donor,borrower,cap,weight,starts,expires))
    return result("pledge_recorded",donor=donor,borrower=borrower,epoch=epoch)


def revoke(db, epoch, donor, borrower, at):
    integer(epoch,"epoch",1)
    identity(donor)
    identity(borrower)
    integer(at,"at")
    pact = row(db,"SELECT * FROM pledges WHERE epoch=? AND donor=? AND borrower=?",epoch,donor,borrower)
    book = row(db,"SELECT state FROM epochs WHERE epoch=?",epoch)
    if not pact or book["state"] == "historical" or pact["revoked"] is not None or not pact["starts"] <= at < pact["expires"] or (
        not grants.advance(db,at)
    ):
        return result("pledge_revoke_fenced",donor=donor,borrower=borrower)
    db.execute("UPDATE pledges SET revoked=? WHERE epoch=? AND donor=? AND borrower=?",
               (at,epoch,donor,borrower))
    return result("pledge_revoked",donor=donor,borrower=borrower)


def usage(db, epoch, scope):
    charges = row(db,"""SELECT COALESCE(SUM(c.units-c.refund),0) AS total,
        COALESCE(SUM(CASE WHEN c.payer=c.scope THEN c.units-c.refund ELSE 0 END),0) AS own
        FROM charges c JOIN holds h USING(hold) WHERE h.epoch=? AND c.payer=?""",epoch,scope)
    carried = row(db,"SELECT COALESCE(SUM(units),0) FROM carry WHERE epoch=? AND scope=? AND released IS NULL",
                  epoch,scope)[0]
    return charges["total"] + carried, charges["own"]


def borrowed(db, epoch, scope, donor=None):
    return row(db,"""SELECT COALESCE(SUM(c.units-c.refund),0) FROM charges c JOIN holds h USING(hold)
        WHERE h.epoch=? AND c.scope=? AND c.payer!=c.scope AND (? IS NULL OR c.payer=?)""",
        epoch,scope,donor,donor)[0]


def protected_headroom(db, epoch, basis, rights):
    # Sibling floors are claims against parent capacity even before a sibling has a hold.
    protected = 0
    for other in rights.values():
        if other["parent"] == basis["parent"] and other["scope"] != basis["scope"] and other["protected"]:
            _, own = usage(db,epoch,other["scope"])
            protected += max(0,other["protected"]-own)
    return protected


def allocate(db, epoch, at, basis, rights, need):
    scope = basis["scope"]
    if borrowed(db,epoch,scope)+need > basis["borrow_cap"]:
        return None
    candidates, available, weights = [], {}, {}
    for pledge in db.execute("""SELECT * FROM pledges WHERE epoch=? AND borrower=? AND starts<=? AND expires>?
                               AND (revoked IS NULL OR revoked>?)""",(epoch,scope,at,at,at)):
        donor = pledge["donor"]
        used, own = usage(db,epoch,donor)
        reserve = max(0,rights[donor]["protected"]-own)
        exposure = borrowed(db,epoch,scope,donor)
        room = min(pledge["cap"]-exposure,rights[donor]["cap"]-used-reserve)
        if room > 0:
            weight = pledge["weight"]
            weights[donor], available[donor] = weight, room
            candidates.append((Fraction(exposure+1,weight),donor,exposure))
    if sum(available.values()) < need:
        return None
    heapq.heapify(candidates)
    awards = {}
    for _ in range(need):
        _, donor, exposure = heapq.heappop(candidates)
        awards[donor] = awards.get(donor,0)+1
        if awards[donor] < available[donor]:
            heapq.heappush(candidates,(Fraction(exposure+2,weights[donor]),donor,exposure+1))
    return sorted(awards.items())
