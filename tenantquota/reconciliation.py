"""Versioned meter evidence and conserved refund vectors across quota epochs."""
from collections import defaultdict

from . import grants
from .domain import Invalid, boolean, identity, integer, result, row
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


def latest_reading(db, hold, meter):
    return row(db,"""SELECT meter,revision,units,final FROM meter_readings
        WHERE hold=? AND meter=? AND revision=(
            SELECT MAX(revision) FROM meter_readings WHERE hold=? AND meter=?)""",
               hold,meter,hold,meter)


def covered_evidence(db, hold):
    """Latest evidence for every currently authoritative metering lane.

    A handoff transfers the logical metering responsibility away from the
    predecessor: under ``full`` coverage only the successor's whole-window reading
    is authoritative, while a ``segment`` handoff pairs the sealed predecessor
    prefix with the successor's non-overlapping suffix. Late predecessor revisions
    stay in the reading history but never regain billing authority for the
    transferred interval.
    """
    evidence, missing = [], []

    def admit(meter, coverage):
        reading = latest_reading(db,hold,meter)
        if reading is None or not reading["final"]:
            missing.append(meter)
        if reading is not None:
            evidence.append(dict(reading, coverage=coverage))

    succession = row(db,"SELECT * FROM meter_successions WHERE hold=?",hold)
    if not succession:
        for lane in db.execute("SELECT meter FROM hold_meters WHERE hold=? ORDER BY meter",(hold,)):
            admit(lane["meter"],"full")
        return evidence, missing
    predecessor, successor, mode = (succession["predecessor"],
                                    succession["successor"],succession["mode"])
    if mode == "segment":
        # The prefix was sealed at handoff: later predecessor revisions are kept
        # as history but cannot reopen the transferred interval.
        evidence.append({"meter":predecessor,"revision":succession["prefix_revision"],
                         "units":succession["prefix_units"],"final":1,"coverage":"prefix"})
    admit(successor,"full" if mode == "full" else "suffix")
    for lane in db.execute("SELECT meter FROM hold_meters WHERE hold=? ORDER BY meter",(hold,)):
        if lane["meter"] not in (predecessor,successor):
            admit(lane["meter"],"full")
    return evidence, missing


def finalize(db, hold, at):
    identity(hold)
    integer(at,"at")
    work = row(db,"SELECT * FROM holds WHERE hold=?",hold)
    previous = row(db,"SELECT epoch,units FROM reconciliations WHERE hold=?",hold)
    if previous:
        return result("already_reconciled",hold=hold,epoch=previous["epoch"],units=previous["units"])
    if not work or at < work["opened"] or not grants.advance(db,at):
        return result("reconciliation_fenced",hold=hold)
    evidence, missing = covered_evidence(db, hold)
    if missing:
        return result("meters_pending",hold=hold,missing=missing)
    units = sum(r["units"] for r in evidence)
    if units > work["requested"]:
        db.execute("UPDATE holds SET state='review' WHERE hold=?",(hold,))
        return result("meter_overrun",hold=hold,units=units,reserved=work["requested"])
    refunds = refunds_for(db,hold,units)
    active = grants.current(db)["epoch"]
    freed = row(db,"SELECT COALESCE(SUM(units),0) FROM carry WHERE epoch=? AND hold=? AND released IS NULL",
                active,hold)[0]
    db.execute("UPDATE carry SET released=? WHERE hold=? AND released IS NULL",(at,hold))
    db.execute("INSERT INTO reconciliations VALUES(?,?,?,?,?,?,?)",
               (hold,work["epoch"],at,units,encode([dict(r) for r in evidence]),encode(refunds),freed))
    db.execute("UPDATE holds SET state='settled' WHERE hold=?",(hold,))
    return result("reconciled",hold=hold,epoch=work["epoch"],active_epoch=active,
                  units=units,refunds=refunds,carry_released=freed)
