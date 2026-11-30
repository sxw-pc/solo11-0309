"""Bounded metering responsibility handoff: coverage, not meter names, settles.

A failed source must not pin a reservation forever. A handoff names at most one
predecessor and one successor covering the same logical metering responsibility,
either as a full-window replacement or as a sealed prefix plus non-overlapping
suffix. The original funding vector never changes, unproven usage is never
treated as zero, and a transferred interval can only be billed once.
"""
import json

from tenantquota import open_ledger
from tenantquota.domain import Invalid
from support import Scenario


class MeterSuccession(Scenario):
    def bootstrap(self, meters=("legacy",)):
        self.send("scope", scope="pool")
        self.send("scope", scope="app", parent="pool")
        self.send("epoch", epoch=1, starts=0)
        self.send("grant", epoch=1, scope="pool", cap=100, protected=0, borrow_cap=0)
        self.send("grant", epoch=1, scope="app", cap=20, protected=0, borrow_cap=0)
        self.assertEqual(self.send("activate", epoch=1, at=0)["status"], "epoch_activated")
        self.meters = list(meters)

    def hold(self, hold="hold-a", units=15, meters=None, expires=40):
        return self.send("reserve", hold=hold, tenant="app", epoch=1, at=1, expires=expires,
                         units=units, burst=False, meters=list(self.meters if meters is None else meters))

    def read(self, meter, at, units, rev=1, hold="hold-a", measured=None, final=True):
        if measured is None:
            measured = at
        return self.send("reading", hold=hold, meter=meter, revision=rev, units=units,
                         measured=measured, arrived=at, final=final)

    def succeed(self, predecessor, successor, mode, at, hold="hold-a"):
        return self.send("succeed", hold=hold, predecessor=predecessor,
                         successor=successor, mode=mode, at=at)

    def finalize(self, at, hold="hold-a"):
        return self.send("finalize", hold=hold, at=at)

    def balance(self, epoch, scope="pool"):
        return self.send("balance", epoch=epoch, scope=scope)

    def evidence(self, hold="hold-a"):
        return self.rows("reconciliations")[0]["readings"] if (
            self.rows("reconciliations")) else None

    def roll_epoch(self, epoch=2, starts=20, cap=100):
        self.send("epoch", epoch=epoch, starts=starts)
        self.send("grant", epoch=epoch, scope="pool", cap=cap, protected=0, borrow_cap=0)
        self.send("grant", epoch=epoch, scope="app", cap=cap, protected=0, borrow_cap=0)
        return self.send("activate", epoch=epoch, at=starts)

    def reset_ledger(self):
        """Start a fresh empty ledger inside one test for parallel scenarios."""
        self.ledger.db.close()
        self.path = self.root / f"work-{self.n}.sqlite"
        self.ledger = open_ledger(self.path)
        self.addCleanup(lambda: self.ledger.db.close())
        self.n = 0

    def test_full_route_settles_on_successor_alone_and_never_doubles_legacy_prefix(self):
        self.bootstrap()
        self.hold()
        # Failed source leaves only an un-finalised prefix of 4.
        self.assertEqual(self.read("legacy", 10, 4, final=False)["status"], "meter_recorded")
        self.assertEqual(self.succeed("legacy", "retake", "full", 12)["status"], "meter_succeeded")
        # Successor independently proves the whole window as 7.
        self.assertEqual(self.read("retake", 14, 7)["status"], "meter_recorded")
        # The legacy 4 must not be added to the successor's 7.
        receipt = self.finalize(15)
        self.assertEqual(receipt["status"], "reconciled")
        self.assertEqual(receipt["units"], 7)
        self.assertEqual(self.balance(1)["charged"], 7)
        self.assertEqual(self.balance(1)["free"], 93)
        stored = {r["meter"]: r for r in json.loads(self.evidence())}
        self.assertNotIn("legacy", stored)
        self.assertEqual((stored["retake"]["units"], stored["retake"]["coverage"]), (7, "full"))
        self.compare_fresh_replay()

    def test_segment_route_sums_sealed_prefix_and_non_overlapping_suffix_once(self):
        self.bootstrap()
        self.hold()
        self.read("legacy", 10, 4)
        handoff = self.succeed("legacy", "retake", "segment", 12)
        self.assertEqual((handoff["status"], handoff["prefix_revision"], handoff["prefix_units"]),
                         ("meter_succeeded", 1, 4))
        self.read("retake", 14, 3)
        receipt = self.finalize(15)
        self.assertEqual(receipt["status"], "reconciled")
        self.assertEqual(receipt["units"], 7)
        stored = {r["meter"]: r for r in json.loads(self.evidence())}
        self.assertEqual((stored["legacy"]["units"], stored["legacy"]["coverage"]), (4, "prefix"))
        self.assertEqual((stored["retake"]["units"], stored["retake"]["coverage"]), (3, "suffix"))
        self.assertEqual(self.balance(1)["charged"], 7)
        self.compare_fresh_replay()

    def test_segment_route_waits_for_sealed_prefix_while_full_route_may_settle(self):
        # Same input: legacy prefix 4 exists but is not yet final.
        for mode in ("segment", "full"):
            self.reset_ledger()
            self.bootstrap()
            self.hold(hold="hold-a")
            self.read("legacy", 10, 4, final=False)
            decision = self.succeed("legacy", "retake", mode, 12)
            if mode == "segment":
                self.assertEqual(decision["status"], "predecessor_prefix_unsealed")
                # No binding, no succession row: the unfinalised prefix cannot be sealed.
                self.assertEqual(self.rows("meter_successions"), [])
                self.assertEqual(
                    self.read("retake", 14, 3)["status"], "meter_not_bound")
                # A plausible-looking 3 cannot trigger any refund while coverage is incomplete.
                pending = self.finalize(15)
                self.assertEqual(pending["status"], "meters_pending")
                self.assertEqual(pending["missing"], ["legacy"])
                self.assertEqual(self.balance(1)["charged"], 15)
            else:
                self.assertEqual(decision["status"], "meter_succeeded")
                self.read("retake", 14, 7)
                self.assertEqual(self.finalize(15)["units"], 7)
                self.assertEqual(self.balance(1)["charged"], 7)

    def test_late_legacy_revision_after_handoff_cannot_reclaim_billing_authority(self):
        for mode, expected in (("full", 7), ("segment", 7)):
            self.reset_ledger()
            self.bootstrap()
            self.hold()
            if mode == "segment":
                self.read("legacy", 10, 4)
            else:
                self.read("legacy", 10, 4, final=False)
            self.succeed("legacy", "retake", mode, 12)
            self.read("retake", 14, 3 if mode == "segment" else 7)
            # A legal historical revision from the old source arrives late.
            late = self.read("legacy", 16, 9, rev=2,
                             final=True if mode == "segment" else False)
            self.assertEqual(late["status"], "meter_recorded")
            receipt = self.finalize(17)
            self.assertEqual(receipt["status"], "reconciled")
            self.assertEqual(receipt["units"], expected)
            self.assertEqual(self.balance(1)["charged"], expected)
            # Re-finalize is idempotent and equally blind to the legacy revision.
            again = self.finalize(18)
            self.assertEqual((again["status"], again["units"]), ("already_reconciled", expected))

    def test_settled_usage_drives_original_and_successor_epoch_balances(self):
        self.bootstrap()
        self.hold()
        self.read("legacy", 10, 4)
        self.succeed("legacy", "retake", "segment", 12)
        rolled = self.roll_epoch()
        # The unresolved hold still occupies the successor epoch via carry,
        # full units at every level of the frozen funding vector (pool + app).
        self.assertEqual(rolled["carry_units_by_level"], 30)
        self.assertEqual(self.balance(2)["charged"], 15)
        self.read("retake", 22, 3)
        receipt = self.finalize(23)
        self.assertEqual((receipt["epoch"], receipt["active_epoch"], receipt["units"],
                          receipt["carry_released"]), (1, 2, 7, 30))
        # Real assessed usage belongs to the original epoch; carry is released later.
        self.assertEqual(self.balance(1)["charged"], 7)
        self.assertEqual(self.balance(2)["charged"], 0)
        # A successor-epoch request can now use the freed balance on the same vector.
        follow = self.send("reserve", hold="next", tenant="app", epoch=2, at=24, expires=50,
                           units=6, burst=False, meters=["retake"])
        self.assertEqual(follow["status"], "reserved")
        self.assertEqual(self.balance(2)["charged"], 6)
        self.compare_fresh_replay()

    def test_unrelated_bound_lanes_remain_authoritative_after_handoff(self):
        self.bootstrap(meters=("legacy", "worker"))
        self.hold()
        self.read("legacy", 10, 4)
        self.succeed("legacy", "retake", "segment", 12)
        self.read("retake", 14, 3)
        pending = self.finalize(15)
        self.assertEqual(pending["status"], "meters_pending")
        self.assertEqual(pending["missing"], ["worker"])
        self.read("worker", 16, 2)
        receipt = self.finalize(17)
        self.assertEqual(receipt["units"], 9)
        self.assertEqual(self.balance(1)["charged"], 9)

    def test_handoff_is_bounded_and_fenced_but_keeps_funding_vector_intact(self):
        self.bootstrap()
        before = self.hold()
        self.assertEqual(before["status"], "reserved")
        original = {(c["scope"], c["payer"]): c["units"] for c in before["charges"]}
        self.read("legacy", 10, 4)
        # Unknown predecessor, unknown hold and settled holds are fenced.
        self.assertEqual(self.succeed("ghost", "retake", "segment", 11)["status"], "meter_not_bound")
        self.assertEqual(self.send("succeed", hold="missing", predecessor="legacy",
                                   successor="retake", mode="segment", at=11)["status"],
                         "succession_fenced")
        self.succeed("legacy", "retake", "segment", 12)
        # Bounded handoff: neither chaining off the successor nor replacing the
        # predecessor a second time can register another succession.
        self.assertEqual(self.succeed("retake", "third", "full", 13)["status"], "succession_exists")
        self.assertEqual(self.succeed("legacy", "third", "full", 13)["status"], "succession_exists")
        # The successor must be a fresh lane, and modes are validated.
        self.assertEqual(self.succeed("legacy", "legacy", "full", 13)["status"], "successor_meter_taken")
        with self.assertRaises(Invalid):
            self.succeed("legacy", "other", "weighted", 13)
        # Charges are untouched by the responsibility transfer.
        after = {(c["scope"], c["payer"]): c["units"] for c in self.rows("charges")}
        self.assertEqual(after, original)

    def test_failed_handoff_writes_nothing_and_holds_still_settle_by_old_rules(self):
        self.bootstrap()
        self.hold()
        self.read("legacy", 10, 4)
        self.interrupt("meter_successions")
        with self.assertRaises(Exception):
            self.succeed("legacy", "retake", "segment", 12)
        self.reopen()
        # The rolled-back handoff left no successor lane behind.
        self.assertEqual(self.read("retake", 13, 3)["status"], "meter_not_bound")
        # The ordinary path still works once the original source proves a final reading.
        self.read("legacy", 14, 7, rev=2)
        receipt = self.finalize(15)
        self.assertEqual((receipt["status"], receipt["units"]), ("reconciled", 7))
        self.compare_fresh_replay()
