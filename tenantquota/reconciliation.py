"""Versioned meter evidence and conserved refund vectors across quota epochs."""
from collections import defaultdict

from . import borrowing, grants
from .domain import boolean, identity, integer, result, row
from .store import encode

SCHEMA = """
CREATE TABLE IF NOT EXISTS meter_readings(
    hold TEXT NOT NULL, meter TEXT NOT NULL, revision INTEGER NOT NULL, units INTEGER NOT NULL,
    measured INTEGER NOT NULL, arrived INTEGER NOT NULL, final INTEGER NOT NULL,
    PRIMARY KEY(hold,meter,revision), FOREIGN KEY(hold,meter) REFERENCES hold_meters(hold,meter)
);
CREATE TABLE IF NOT EXISTS reconciliations(
    hold TEXT PRIMARY KEY REFERENCES holds(hold), epoch INTEGER NOT NULL, settled INTEGER NOT NULL,
    units INTEGER NOT NULL, readings TEXT NOT NULL, refunds TEXT NOT NULL, carry_released INTEGER NOT NULL
);
"""


def reading(db, hold, meter, revision, units, measured, arrived, final):
    identity(hold)
    identity(meter)
    integer(revision,"revision",1)
    integer(units,"units",0,100_000)
    integer(measured,"measured")
    integer(arrived,"arrived",measured)
    boolean(final,"final")
    work = row(db,"SELECT * FROM holds WHERE hold=?",hold)
    if not work or work["state"] == "settled" or not work["opened"] <= measured < work["expires"]:
        return result("meter_hold_fenced",hold=hold,meter=meter)
    if not row(db,"SELECT 1 FROM hold_meters WHERE hold=? AND meter=?",hold,meter):
        return result("meter_not_bound",hold=hold,meter=meter)
    previous = row(db,"SELECT * FROM meter_readings WHERE hold=? AND meter=? ORDER BY revision DESC",hold,meter)
    if revision != (previous["revision"]+1 if previous else 1) or (
        previous and (measured < previous["measured"] or previous["final"] and not final)
    ) or not grants.advance(db,arrived):
        return result("meter_revision_fenced",hold=hold,meter=meter)
    db.execute("INSERT INTO meter_readings VALUES(?,?,?,?,?,?,?)",
               (hold,meter,revision,units,measured,arrived,final))
    return result("meter_recorded",hold=hold,meter=meter,revision=revision,final=final)


def expire(db, hold, at):
    identity(hold)
    integer(at,"at")
    work = row(db,"SELECT * FROM holds WHERE hold=?",hold)
    if not work or work["state"] != "open" or at < work["expires"] or not grants.advance(db,at):
        return result("expiry_fenced",hold=hold)
    db.execute("UPDATE holds SET state='review' WHERE hold=?",(hold,))
    return result("expired_awaiting_meter",hold=hold,still_reserved=work["requested"])


def consumption(charges, actual):
    """Spend owned units first, then apportion actual borrowed units by frozen loan shares."""
    own = next((line for line in charges if line["scope"] == line["payer"]),None)
    keep = {}
    if own:
        keep[own["payer"]] = min(own["units"],actual)
        actual -= keep[own["payer"]]
    loans = [line for line in charges if line["scope"] != line["payer"]]
    total = sum(line["units"] for line in loans)
    residues = []
    for line in loans:
        payer = line["payer"]
        keep[payer],residue = divmod(actual*line["units"],total)
        residues.append((-residue,payer))
    left = actual - sum(keep[line["payer"]] for line in loans)
    for _,payer in sorted(residues)[:left]:
        keep[payer] += 1
    return keep


def verify_hold_credentials(db, hold):
    """Re-check every frozen allocation credential against the recorded charges.

    Settlement must consume the original funding vector: a later pledge
    revocation or weight change cannot recompute a different set of donors.  The
    check fails closed (before any refund is written) if a credential is missing,
    no longer self-verifies, or its real per-donor vector diverges from the
    frozen charges on the hold.
    """
    loan_levels = {r["level"] for r in db.execute(
        "SELECT DISTINCT level FROM charges WHERE hold=? AND payer!=scope", (hold,))}
    if not loan_levels:
        return None
    credential_rows = db.execute(
        "SELECT level, evidence FROM allocation_credentials WHERE hold=? ORDER BY level",
        (hold,)).fetchall()
    if not credential_rows:
        return result("allocation_credential_missing", hold=hold)
    levels = {record["level"]: borrowing.load_credential(db, hold, record["level"])
              for record in credential_rows}
    if set(levels) != loan_levels:
        return result("allocation_credential_missing", hold=hold,
                      levels=sorted(loan_levels), credentials=sorted(levels))
    for level, evidence in levels.items():
        if evidence is None or not borrowing.verify_credential(evidence):
            return result("allocation_credential_invalid", hold=hold, level=level)
        frozen = row(db, """SELECT COALESCE(SUM(units),0) AS total FROM charges
            WHERE hold=? AND level=? AND payer!=scope""", hold, level)["total"]
        if frozen != evidence["need"]:
            return result("allocation_vector_drift", hold=hold, level=level,
                          frozen=frozen, need=evidence["need"])
        actual = dict(db.execute("""SELECT payer, SUM(units) FROM charges
            WHERE hold=? AND level=? AND payer!=scope GROUP BY payer""", (hold, level)).fetchall())
        if actual != dict((donor, units) for donor, units in evidence["loans"]):
            return result("allocation_vector_drift", hold=hold, level=level)
    return None


def refunds_for(db, hold, actual):
    levels = defaultdict(list)
    for line in db.execute("SELECT * FROM charges WHERE hold=? ORDER BY level,payer",(hold,)):
        levels[line["level"]].append(line)
    refunds = []
    for level,charges in levels.items():
        keep = consumption(charges,actual)
        for line in charges:
            payer = line["payer"]
            refund = line["units"]-keep[payer]
            db.execute("UPDATE charges SET refund=? WHERE hold=? AND level=? AND payer=?",
                       (refund,hold,level,payer))
            refunds.append({"scope":line["scope"],"payer":payer,"refund":refund,"consumed":keep[payer]})
    return refunds


def finalize(db, hold, at):
    identity(hold)
    integer(at,"at")
    work = row(db,"SELECT * FROM holds WHERE hold=?",hold)
    previous = row(db,"SELECT epoch,units FROM reconciliations WHERE hold=?",hold)
    if previous:
        return result("already_reconciled",hold=hold,epoch=previous["epoch"],units=previous["units"])
    if not work or at < work["opened"] or not grants.advance(db,at):
        return result("reconciliation_fenced",hold=hold)
    evidence = db.execute("""SELECT m.meter,r.revision,r.units,r.final FROM hold_meters m
        LEFT JOIN meter_readings r ON m.hold=r.hold AND m.meter=r.meter AND r.revision=(
            SELECT MAX(x.revision) FROM meter_readings x WHERE x.hold=m.hold AND x.meter=m.meter
        ) WHERE m.hold=? ORDER BY m.meter""",(hold,)).fetchall()
    missing = [r["meter"] for r in evidence if not r["final"]]
    if missing:
        return result("meters_pending",hold=hold,missing=missing)
    units = sum(r["units"] for r in evidence)
    if units > work["requested"]:
        db.execute("UPDATE holds SET state='review' WHERE hold=?",(hold,))
        return result("meter_overrun",hold=hold,units=units,reserved=work["requested"])
    drift = verify_hold_credentials(db, hold)
    if drift is not None:
        db.execute("UPDATE holds SET state='review' WHERE hold=?",(hold,))
        return drift
    refunds = refunds_for(db,hold,units)
    borrowing.mark_consumed(db, hold, at)
    active = grants.current(db)["epoch"]
    freed = row(db,"SELECT COALESCE(SUM(units),0) FROM carry WHERE epoch=? AND hold=? AND released IS NULL",
                active,hold)[0]
    db.execute("UPDATE carry SET released=? WHERE hold=? AND released IS NULL",(at,hold))
    db.execute("INSERT INTO reconciliations VALUES(?,?,?,?,?,?,?)",
               (hold,work["epoch"],at,units,encode([dict(r) for r in evidence]),encode(refunds),freed))
    db.execute("UPDATE holds SET state='settled' WHERE hold=?",(hold,))
    return result("reconciled",hold=hold,epoch=work["epoch"],active_epoch=active,
                  units=units,refunds=refunds,carry_released=freed)
