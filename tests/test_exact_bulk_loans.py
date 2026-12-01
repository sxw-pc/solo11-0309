"""Exact bulk loan allocation: equivalence, proof budgets, frozen vectors.

Every test uses synthetic in-memory/temporary SQLite data and the standard
library only.  The per-unit heap walk is the exact reference oracle: the bulk
water-level route must reproduce not just the same per-donor totals but the
same ordered unit sequence, including saturation crossings and ID ties.
"""
import random
import unittest

from tenantquota import borrowing
from tenantquota.borrowing import (
    MAX_FUNDERS, ProofBudgetExhausted, ProofMeter, _build_credential, _key,
    bulk_awards, bulk_sequence, plan_loans, unit_awards, unit_sequence,
    verify_credential,
)
from support import Scenario


def donor(donor, weight, exposure, room):
    return {"donor": donor, "weight": weight, "exposure": exposure, "room": room}


def brute_force(entries, need):
    """Independent oracle: merge every donor's full normalized-key sequence."""
    sequence = []
    for entry in entries:
        for rank in range(1, entry["room"] + 1):
            sequence.append((_key(entry, rank), entry["donor"]))
    sequence.sort(key=lambda pair: (pair[0], pair[1]))
    awards = {entry["donor"]: 0 for entry in entries}
    order = []
    for _, name in sequence[:need]:
        awards[name] += 1
        order.append(name)
    return awards, order, sequence


class ExactBulkPlanner(unittest.TestCase):
    """Pure-planner tests: no database, exact arithmetic only."""

    def assert_equivalent(self, entries, need):
        expected, order, sequence = brute_force(entries, need)
        meter = ProofMeter(10 ** 18)
        awards, threshold = bulk_awards(entries, need, meter)
        self.assertEqual(awards, expected)
        # Whole-prefix equivalence, not merely equal totals.
        self.assertEqual(bulk_sequence(entries, need), order)
        self.assertEqual(unit_sequence(entries, need), order)
        # The water level is the key of the need-th unit in the merged sequence.
        self.assertEqual(threshold, sequence[need - 1][0])
        unit_meter = ProofMeter(10 ** 18)
        unit_award, _ = unit_awards(entries, need, unit_meter)
        self.assertEqual(unit_award, awards)
        credential = _build_credential(entries, need, awards, threshold, "bulk", meter)
        self.assertTrue(verify_credential(credential))
        return meter, unit_meter, credential

    def test_worked_example_saturates_donor_before_truncation(self):
        # A: weight 2, net borrowing 3, only one unit left; B: weight 1, fresh.
        entries = [donor("A", 2, 3, 1), donor("B", 1, 0, 20)]
        meter, _, credential = self.assert_equivalent(entries, 6)
        self.assertEqual(credential["loans"], [["A", 1], ["B", 5]])
        # A saturates after its single unit; every later unit goes to B.
        self.assertEqual(bulk_sequence(entries, 6), ["B", "A", "B", "B", "B", "B"])
        # A naive proportional split (2:1) would award A two units — forbidden.
        self.assertNotIn(("A", 2), map(tuple, credential["loans"]))
        self.assertEqual(meter.comparisons, 0)

    def test_saturation_crossing_moves_every_later_boundary(self):
        entries = [donor("A", 2, 3, 1), donor("B", 1, 0, 10)]
        prefixes = {need: bulk_sequence(entries, need) for need in range(1, 7)}
        self.assertEqual(prefixes[1], ["B"])
        self.assertEqual(prefixes[2], ["B", "A"])
        self.assertEqual(prefixes[3], ["B", "A", "B"])
        self.assertEqual(prefixes[6], ["B", "A", "B", "B", "B", "B"])
        for need in range(1, 7):
            self.assertEqual(prefixes[need], unit_sequence(entries, need))

    def test_id_tiebreak_is_exact_at_shared_water_level(self):
        entries = [donor("x", 1, 0, 3), donor("y", 1, 0, 3)]
        self.assertEqual(bulk_sequence(entries, 1), ["x"])
        self.assertEqual(bulk_sequence(entries, 3), ["x", "y", "x"])
        self.assertEqual(bulk_sequence(entries, 6), ["x", "y", "x", "y", "x", "y"])
        self.assert_equivalent(entries, 5)
        # Reversed registration order must not change the ID ordering rule.
        reversed_entries = [donor("y", 1, 0, 3), donor("x", 1, 0, 3)]
        self.assertEqual(bulk_sequence(reversed_entries, 3), ["x", "y", "x"])

    def test_integer_remainders_never_round_to_proportional_split(self):
        entries = [donor("p", 3, 0, 100), donor("q", 7, 0, 100)]
        for need in (1, 2, 5, 10, 17, 40, 100):
            self.assert_equivalent(entries, need)

    def test_existing_net_exposure_shifts_ordering_boundary(self):
        # Donor A already carries exposure: its next keys start higher.
        entries = [donor("A", 1, 5, 10), donor("B", 1, 0, 10)]
        self.assertEqual(bulk_sequence(entries, 4), ["B", "B", "B", "B"])
        self.assert_equivalent(entries, 12)

    def test_room_boundary_is_never_crossed(self):
        entries = [donor("small", 100, 0, 2), donor("big", 1, 0, 50)]
        _, _, credential = self.assert_equivalent(entries, 20)
        small = next(f for f in credential["funders"] if f["donor"] == "small")
        self.assertEqual(small["units"], 2)
        self.assertEqual(small["rank_interval"], [1, 2])

    def test_exhaustive_small_cases_match_reference_oracle(self):
        rng = random.Random(20261201)
        for _ in range(3000):
            count = rng.randint(1, MAX_FUNDERS)
            entries = [donor(f"d{index}", rng.randint(1, 20),
                             rng.randint(0, 30), rng.randint(1, 40))
                       for index in range(count)]
            need = rng.randint(1, sum(e["room"] for e in entries))
            self.assert_equivalent(entries, need)

    def test_large_unequal_weights_and_rooms_match_oracle(self):
        rng = random.Random(77)
        entries = [donor(f"fund-{index}", rng.randint(1, 1000),
                         rng.randint(0, 10 ** 6), rng.randint(1, 5000))
                   for index in range(MAX_FUNDERS)]
        need = rng.randint(1, sum(e["room"] for e in entries))
        self.assert_equivalent(entries, need)

    def test_ten_thousand_units_fit_in_a_200_comparison_window(self):
        entries = [donor("a", 7, 100, 3000), donor("b", 13, 50, 4000),
                   donor("c", 3, 25, 2000), donor("d", 1, 0, 1000)]
        need = 10_000
        bulk_meter = ProofMeter(200)
        awards, threshold = bulk_awards(entries, need, bulk_meter)
        self.assertEqual(sum(awards.values()), need)
        self.assertLessEqual(bulk_meter.comparisons, 200)
        expected, order, _ = brute_force(entries, need)
        self.assertEqual(awards, expected)
        self.assertEqual(bulk_sequence(entries, need), order)
        # The per-unit proof route cannot fit the same 200-comparison window.
        unit_meter = ProofMeter(10 ** 18)
        unit_awards(entries, need, unit_meter)
        self.assertGreater(unit_meter.comparisons, 200)
        self.assertGreater(unit_meter.comparisons, bulk_meter.probes)

    def test_meter_reports_real_comparisons_and_cannot_be_understated(self):
        entries = [donor("a", 2, 0, 50), donor("b", 3, 0, 50)]
        meter = ProofMeter(10 ** 18)
        unit_awards(entries, 40, meter)
        # Every one of the 40 units costs at least one heap ordering comparison.
        self.assertGreaterEqual(meter.comparisons, 40)
        bulk_meter = ProofMeter(10 ** 18)
        bulk_awards(entries, 40, bulk_meter)
        # The water-level route orders fractions by arithmetic: zero fraction
        # comparisons, and its probe count is the actual number of level checks.
        self.assertEqual(bulk_meter.comparisons, 0)
        self.assertGreater(bulk_meter.probes, 0)
        # A defensive window still fails closed even if a bound were optimistic.
        tight = ProofMeter(5)
        with self.assertRaises(ProofBudgetExhausted):
            unit_awards(entries, 40, tight)

    def test_credential_rejects_tampered_boundaries_and_vectors(self):
        entries = [donor("a", 2, 0, 50), donor("b", 1, 0, 50)]
        meter = ProofMeter(10 ** 18)
        awards, threshold = bulk_awards(entries, 30, meter)
        credential = _build_credential(entries, 30, awards, threshold, "bulk", meter)
        self.assertTrue(verify_credential(credential))

        def tampered(**changes):
            copy = {**credential, **changes}
            self.assertFalse(verify_credential(copy))

        stolen = [list(pair) for pair in credential["loans"]]
        stolen[0][1] += 1
        stolen[1][1] -= 1
        tampered(loans=stolen)
        tampered(need=31)
        tampered(threshold=[threshold.numerator + 1, threshold.denominator])
        bad_funders = [dict(funder) for funder in credential["funders"]]
        # Push the declared room below the units actually awarded from it.
        funded = next(funder for funder in bad_funders if funder["units"] > 0)
        funded["room"] = funded["units"] - 1
        tampered(funders=bad_funders)
        bad_weight = [dict(funder) for funder in credential["funders"]]
        bad_weight[1]["weight"] += 1
        tampered(funders=bad_weight)
        tampered(route="approximate")
        self.assertFalse(verify_credential({"need": 1, "funders": []}))

    def test_unit_route_credential_verifies_without_water_level(self):
        entries = [donor(f"d{index}", index + 1, 0, 100) for index in range(5)]
        meter = ProofMeter(10 ** 18)
        awards, _ = unit_awards(entries, 250, meter)
        credential = _build_credential(entries, 250, awards, None, "unit", meter)
        self.assertTrue(verify_credential(credential))
        self.assertIsNone(credential["threshold"])
        # The bulk route may never carry more than four funders.
        bulk_credential = dict(credential, route="bulk")
        self.assertFalse(verify_credential(bulk_credential))


class BulkLedgerContracts(Scenario):
    """End-to-end ledger contracts using temporary synthetic data."""

    def build_book(self, donors, app_cap=100, borrow_cap=10 ** 9):
        self.send("scope", scope="pool")
        self.send("scope", scope="region", parent="pool")
        self.send("scope", scope="app", parent="region")
        for name in donors:
            self.send("scope", scope=name, parent="region")
        self.send("epoch", epoch=1, starts=0)
        scopes = [("pool", 10 ** 9, 0), ("region", 10 ** 9, 0),
                  ("app", app_cap, borrow_cap)]
        scopes += [(name, 10 ** 9, 0) for name in donors]
        for name, cap, bc in scopes:
            self.send("grant", epoch=1, scope=name, cap=cap, protected=0, borrow_cap=bc)
        self.assertEqual(self.send("activate", epoch=1, at=0)["status"],
                         "epoch_activated")

    def pledge(self, name, weight, cap=10 ** 6):
        self.send("pledge", epoch=1, donor=name, borrower="app", cap=cap,
                  weight=weight, starts=0, expires=999)

    def reserve(self, hold, units, proof_budget=200, at=1):
        return self.send("reserve", hold=hold, tenant="app", epoch=1, at=at,
                         expires=900, units=units, burst=True,
                         meters=["m"], proof_budget=proof_budget)

    def test_10000_unit_request_completes_inside_200_comparison_budget(self):
        donors = ["alpha", "bravo", "charlie", "delta"]
        self.build_book(donors)
        for name, weight in zip(donors, (7, 13, 3, 1)):
            self.pledge(name, weight)
        receipt = self.reserve("big", 10_000, proof_budget=200)
        self.assertEqual(receipt["status"], "reserved")
        self.assertLessEqual(receipt["comparisons"], 200)
        credential = receipt["credentials"][0]
        self.assertEqual(credential["route"], "bulk")
        self.assertEqual(credential["comparisons"], 0)
        self.assertEqual(len(credential["funders"]), MAX_FUNDERS)
        self.assertEqual(sum(units for _, units in credential["loans"]), 9_900)
        # The persisted credential independently verifies from stored bytes.
        stored = borrowing.load_credential(self.ledger.db, "big", 2)
        self.assertTrue(verify_credential(stored))
        self.assertEqual(stored["loans"], credential["loans"])
        # Charges are the exact same frozen funding vector.
        charges = [row for row in self.rows("charges")
                   if row["hold"] == "big" and row["payer"] != row["scope"]]
        self.assertEqual(sorted((c["payer"], c["units"]) for c in charges),
                         [tuple(pair) for pair in credential["loans"]])

    def test_per_unit_route_waits_when_window_is_too_small(self):
        donors = [f"p{index}" for index in range(1, 6)]
        self.build_book(donors)
        for index, name in enumerate(donors, start=1):
            self.pledge(name, index)
        pending = self.reserve("blocked", 10_000, proof_budget=200)
        self.assertEqual(pending["status"], "allocation_proof_pending")
        self.assertTrue(pending["recoverable"])
        self.assertEqual(pending["funder_count"], 5)
        self.assertGreater(pending["required_comparisons"], 200)
        # Budget exhaustion never partially debits anything.
        self.assertEqual(self.rows("holds"), [])
        self.assertEqual(self.rows("charges"), [])
        self.assertEqual(self.rows("allocation_credentials"), [])
        # Recovery re-confirms the live funding boundary in a fresh window.
        retry = self.reserve("recovered", 10_000, proof_budget=10 ** 9, at=2)
        self.assertEqual(retry["status"], "reserved")
        self.assertEqual(retry["credentials"][0]["route"], "unit")
        self.assertGreater(retry["comparisons"], 200)
        self.assertEqual(retry["comparisons"],
                         retry["credentials"][0]["comparisons"])

    def test_refund_changes_later_allocation_but_never_history(self):
        donors = ["alpha", "bravo", "charlie", "delta"]
        self.build_book(donors)
        for name, weight in zip(donors, (7, 13, 3, 1)):
            self.pledge(name, weight)
        first = self.reserve("first", 10_000)
        self.assertEqual(first["status"], "reserved")
        first_loans = [tuple(pair) for pair in first["credentials"][0]["loans"]]

        self.send("reading", hold="first", meter="m", revision=1, units=4_000,
                  measured=10, arrived=10, final=True)
        settled = self.send("finalize", hold="first", at=11)
        self.assertEqual(settled["status"], "reconciled")
        self.assertEqual(settled["units"], 4_000)
        # Refunds are conserved per donor against the frozen vector.
        refunded = sum(r["refund"] for r in settled["refunds"] if r["payer"] in donors)
        consumed = sum(r["consumed"] for r in settled["refunds"] if r["payer"] in donors)
        self.assertEqual(refunded + consumed, sum(units for _, units in first_loans))
        # Historical charges keep the original vector; only the refund column moves.
        historical = [row for row in self.rows("charges") if row["hold"] == "first"]
        self.assertEqual(sorted((c["payer"], c["units"]) for c in historical
                                if c["payer"] != c["scope"]), first_loans)
        self.assertTrue(any(c["refund"] > 0 for c in historical))

        # The next loan sees reduced net exposure (refunds returned capacity),
        # so its boundary differs from a fresh ledger's.
        second = self.reserve("second", 10_000, at=12)
        self.assertEqual(second["status"], "reserved")
        second_credential = second["credentials"][0]
        self.assertTrue(verify_credential(second_credential))
        # Exposures embedded in the second credential equal consumed (net) units.
        net_by_donor = {r["payer"]: r["consumed"] for r in settled["refunds"]
                        if r["payer"] in donors}
        for funder in second_credential["funders"]:
            self.assertEqual(funder["exposure"], net_by_donor[funder["donor"]])
        self.assertTrue(
            borrowing.load_credential(self.ledger.db, "first", 2)["loans"]
            == [list(pair) for pair in first_loans])
        self.assertTrue(self.ledger.audit()["verified"])

    def test_settlement_consumes_frozen_vector_after_revoke_or_weight_change(self):
        donors = ["alpha", "bravo", "charlie", "delta"]
        self.build_book(donors)
        for name, weight in zip(donors, (7, 13, 3, 1)):
            self.pledge(name, weight)
        receipt = self.reserve("held", 5_000)
        frozen = [tuple(pair) for pair in receipt["credentials"][0]["loans"]]
        # A later revocation must not recompute the recorded donors.
        self.assertEqual(self.send("revoke", epoch=1, donor="alpha",
                                   borrower="app", at=5)["status"], "pledge_revoked")
        self.send("reading", hold="held", meter="m", revision=1, units=2_500,
                  measured=10, arrived=10, final=True)
        settled = self.send("finalize", hold="held", at=11)
        self.assertEqual(settled["status"], "reconciled")
        paid = sorted((r["payer"], r["consumed"] + r["refund"])
                      for r in settled["refunds"] if r["payer"] in donors)
        self.assertEqual(paid, frozen)
        self.assertTrue(all(row["consumed"] == 11
                            for row in self.rows("allocation_credentials")))
        # Re-finalizing returns the original adjudication without re-planning.
        again = self.send("finalize", hold="held", at=12)
        self.assertEqual(again["status"], "already_reconciled")
        self.assertEqual(again["units"], 2_500)

    def test_tampered_funding_vector_blocks_settlement_without_refunds(self):
        donors = ["alpha", "bravo", "charlie", "delta"]
        self.build_book(donors)
        for name, weight in zip(donors, (7, 13, 3, 1)):
            self.pledge(name, weight)
        receipt = self.reserve("held", 5_000)
        self.assertEqual(receipt["status"], "reserved")
        level = 2
        self.send("reading", hold="held", meter="m", revision=1, units=2_500,
                  measured=10, arrived=10, final=True)
        # Move a single unit between two frozen donors outside the journal.
        self.ledger.db.execute(
            "UPDATE charges SET units=units+1 WHERE hold=? AND level=? AND payer=?",
            ("held", level, donors[0]))
        self.ledger.db.execute(
            "UPDATE charges SET units=units-1 WHERE hold=? AND level=? AND payer=?",
            ("held", level, donors[1]))
        drift = self.send("finalize", hold="held", at=11)
        self.assertEqual(drift["status"], "allocation_vector_drift")
        self.assertEqual(drift["level"], level)
        self.assertEqual({row["refund"] for row in self.rows("charges")}, {0})
        self.assertTrue(all(row["consumed"] is None
                            for row in self.rows("allocation_credentials")))
        # Restoring the exact frozen vector allows settlement normally.
        self.ledger.db.execute(
            "UPDATE charges SET units=units-1 WHERE hold=? AND level=? AND payer=?",
            ("held", level, donors[0]))
        self.ledger.db.execute(
            "UPDATE charges SET units=units+1 WHERE hold=? AND level=? AND payer=?",
            ("held", level, donors[1]))
        settled = self.send("finalize", hold="held", at=12)
        self.assertEqual(settled["status"], "reconciled")

    def test_funding_shortfall_and_cap_rules_remain_unchanged(self):
        self.build_book(["only"], app_cap=100)
        self.pledge("only", 1, cap=50)
        denied = self.reserve("too-big", 10_000)
        self.assertEqual(denied["status"], "reservation_denied")
        self.assertEqual(denied["missing"], 9_900)
        self.assertEqual(self.rows("charges"), [])
        # The single-request 10,000-unit ceiling is untouched.
        with self.assertRaises(ValueError):
            self.reserve("over-ceiling", 10_001)

    def test_default_budget_keeps_historical_reservation_contract(self):
        # Existing callers that never declare a budget still reserve exactly as before.
        self.build_book(["alpha", "bravo"])
        self.pledge("alpha", 2)
        self.pledge("bravo", 3)
        receipt = self.send("reserve", hold="legacy", tenant="app", epoch=1, at=1,
                            expires=900, units=250, burst=True, meters=["m"])
        self.assertEqual(receipt["status"], "reserved")
        self.assertEqual(receipt["comparisons"], 0)
        self.assertEqual(receipt["credentials"][0]["route"], "bulk")
        self.assertTrue(self.ledger.audit()["verified"])


if __name__ == "__main__":
    unittest.main()
