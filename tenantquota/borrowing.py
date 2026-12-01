"""Protected sibling pledges and deterministic weighted spreading of loan exposure.

Loan allocation picks, for every integer unit, the donor whose *next* normalized
exposure ``(net_exposure + rank) / weight`` is minimal, breaking ties on donor ID.
Two exact routes produce that same merged key sequence:

* ``unit_awards``  – the original heap walk, one rational comparison per unit of
  reordering work, kept as the reference oracle and as the fallback route;
* ``bulk_awards``  – a discrete water-level / saturation-boundary route that
  locates the threshold key of the ``need``-th unit with integer/rational
  arithmetic only, then assigns whole donor intervals below the threshold and
  resolves threshold ties on donor ID.  It performs no per-unit expansion.

Every route is metered by a :class:`ProofMeter` that counts actual ordering
comparisons between normalized-exposure fractions.  A caller-declared proof
budget is a single arbitration work window: when the cheapest exact route cannot
finish inside it, no unit is debited and a recoverable ``proof_pending`` plan is
returned.  Approximate allocation is never promised.
"""
from fractions import Fraction
import heapq

from . import grants
from .domain import identity, integer, result, row
from .store import decode, encode

# A bulk credential may cover at most four funding donors.
MAX_FUNDERS = 4
# Default arbitration window: generous enough that historical callers that do
# not declare a budget keep using the exact bulk route.
DEFAULT_PROOF_BUDGET = 1_000_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS pledges(
    epoch INTEGER NOT NULL REFERENCES epochs(epoch),
    donor TEXT NOT NULL REFERENCES scopes(scope), borrower TEXT NOT NULL REFERENCES scopes(scope),
    cap INTEGER NOT NULL, weight INTEGER NOT NULL, starts INTEGER NOT NULL,
    expires INTEGER NOT NULL, revoked INTEGER,
    PRIMARY KEY(epoch,donor,borrower)
);
CREATE TABLE IF NOT EXISTS allocation_credentials(
    hold TEXT NOT NULL REFERENCES holds(hold), level INTEGER NOT NULL,
    need INTEGER NOT NULL, route TEXT NOT NULL, comparisons INTEGER NOT NULL,
    threshold TEXT, evidence TEXT NOT NULL, consumed INTEGER,
    PRIMARY KEY(hold,level)
);
"""


class ProofBudgetExhausted(Exception):
    """Internal signal that a route crossed its declared comparison window."""


class ProofMeter:
    """Meters the real work of an allocation route.

    ``comparisons`` counts ordering decisions between two normalized-exposure
    fractions.  Arithmetic on fractions is not a comparison and is accounted
    separately as ``probes`` (water-level evaluations).  The meter is the only
    counter ever persisted, so recorded costs cannot diverge from executed work.
    """

    __slots__ = ("budget", "comparisons", "probes")

    def __init__(self, budget):
        self.budget = budget
        self.comparisons = 0
        self.probes = 0

    def fraction(self, numerator, denominator=1):
        return CountedFraction(self, numerator, denominator)

    def probe(self):
        self.probes += 1

    def guard(self):
        if self.comparisons > self.budget:
            raise ProofBudgetExhausted(self.comparisons)


class CountedFraction:
    """A Fraction whose every ordering comparison is reported to a meter."""

    __slots__ = ("value", "meter")

    def __init__(self, meter, numerator, denominator=1):
        self.value = Fraction(numerator, denominator)
        self.meter = meter

    def __lt__(self, other):
        self.meter.comparisons += 1
        self.meter.guard()
        return self.value < other.value

    def __eq__(self, other):
        self.meter.comparisons += 1
        self.meter.guard()
        return self.value == other.value

    def __le__(self, other):
        self.meter.comparisons += 1
        self.meter.guard()
        return self.value <= other.value

    def __gt__(self, other):
        self.meter.comparisons += 1
        self.meter.guard()
        return self.value > other.value

    def __ge__(self, other):
        self.meter.comparisons += 1
        self.meter.guard()
        return self.value >= other.value

    __hash__ = None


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
    # Net of refunds: a refunded unit lowers the donor's exposure immediately,
    # which moves every later allocation's ordering boundary.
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


def _eligible_donors(db, epoch, at, basis, rights):
    """Freeze the exact funding boundary each donor starts this allocation with."""
    scope = basis["scope"]
    entries = []
    for pledge in db.execute("""SELECT * FROM pledges WHERE epoch=? AND borrower=? AND starts<=? AND expires>?
                               AND (revoked IS NULL OR revoked>?)""",(epoch,scope,at,at,at)):
        donor = pledge["donor"]
        used, own = usage(db,epoch,donor)
        reserve = max(0,rights[donor]["protected"]-own)
        exposure = borrowed(db,epoch,scope,donor)
        room = min(pledge["cap"]-exposure,rights[donor]["cap"]-used-reserve)
        if room > 0:
            entries.append({"donor": donor, "weight": pledge["weight"],
                            "exposure": exposure, "room": room})
    entries.sort(key=lambda entry: entry["donor"])
    return entries


def _key(entry, rank):
    return Fraction(entry["exposure"] + rank, entry["weight"])


def _below_count(entry, level):
    """How many of this donor's ranks have a normalized key strictly below level."""
    k = level * entry["weight"] - entry["exposure"]
    ceil_k = -((-k.numerator) // k.denominator)
    return max(0, min(entry["room"], ceil_k - 1))


def _at_level(entry, level):
    """Whether the donor owns a rank whose key equals level exactly."""
    k = level * entry["weight"] - entry["exposure"]
    return 1 if k.denominator == 1 and 1 <= k.numerator <= entry["room"] else 0


def bulk_awards(entries, need, meter):
    """Exact water-level allocation equivalent to the per-unit heap walk.

    Each donor contributes the strictly increasing key sequence
    ``(e+1)/w, ..., (e+room)/w``.  The threshold is the key of the ``need``-th
    pair in the merge of those sequences.  For every candidate donor we binary
    search the first rank whose number of sequence keys ``<=`` its own level
    reaches ``need``; a donor whose whole sequence lies below that level simply
    saturates.  Threshold ties are then filled on donor ID, exactly as the heap
    tuple comparison would.  No loop runs ``need`` times and no approximate
    proportional split is used.
    """
    total_room = sum(entry["room"] for entry in entries)
    if not 1 <= need <= total_room:
        raise ValueError("need outside available funding")
    threshold = None
    for entry in entries:
        lo, hi, rank = 1, entry["room"], None
        while lo <= hi:
            mid = (lo + hi) // 2
            meter.probe()
            level = _key(entry, mid)
            reached = sum(_below_count(other, level) + _at_level(other, level)
                          for other in entries)
            if reached >= need:
                rank, hi = mid, mid - 1
            else:
                lo = mid + 1
        if rank is None:
            continue  # this donor saturates before the threshold
        level = _key(entry, rank)
        below = sum(_below_count(other, level) for other in entries)
        if below < need:
            threshold = level
            break
    if threshold is None:  # pragma: no cover - total_room >= need guarantees a level
        raise AssertionError("water level unreachable")
    awards, tied = {entry["donor"]: 0 for entry in entries}, []
    for entry in entries:
        donor = entry["donor"]
        awards[donor] = _below_count(entry, threshold)
        if _at_level(entry, threshold):
            tied.append(donor)
    open_slots = need - sum(awards.values())
    for donor in sorted(tied)[:open_slots]:
        awards[donor] += 1
    if sum(awards.values()) != need:  # pragma: no cover - invariant of the level math
        raise AssertionError("bulk allocation lost units")
    return awards, threshold


def unit_awards(entries, need, meter):
    """Reference route: pop the minimum next-key donor one unit at a time."""
    total_room = sum(entry["room"] for entry in entries)
    if not 1 <= need <= total_room:
        raise ValueError("need outside available funding")
    heap = []
    for entry in entries:
        heap.append((meter.fraction(entry["exposure"] + 1, entry["weight"]),
                     entry["donor"], entry["exposure"], entry["weight"], entry["room"]))
    heapq.heapify(heap)
    awards = {entry["donor"]: 0 for entry in entries}
    for _ in range(need):
        _, donor, exposure, weight, room = heapq.heappop(heap)
        awards[donor] += 1
        if awards[donor] < room:
            heapq.heappush(heap, (meter.fraction(exposure + awards[donor] + 1, weight),
                                  donor, exposure, weight, room))
    return awards, None


def unit_sequence(entries, need):
    """The ordered donor ID of each awarded unit under the heap rule."""
    meter = ProofMeter(10 ** 18)
    heap = [(meter.fraction(e["exposure"] + 1, e["weight"]), e["donor"],
             e["exposure"], e["weight"], e["room"]) for e in entries]
    heapq.heapify(heap)
    awards = {e["donor"]: 0 for e in entries}
    sequence = []
    for _ in range(need):
        _, donor, exposure, weight, room = heapq.heappop(heap)
        sequence.append(donor)
        awards[donor] += 1
        if awards[donor] < room:
            heapq.heappush(heap, (meter.fraction(exposure + awards[donor] + 1, weight),
                                  donor, exposure, weight, room))
    return sequence


def bulk_sequence(entries, need):
    """Expand a bulk result back into per-unit donor order using its own rule."""
    meter = ProofMeter(10 ** 18)
    awards, threshold = bulk_awards(entries, need, meter)
    sequence = []
    for entry in entries:
        for rank in range(1, awards[entry["donor"]] + 1):
            level = _key(entry, rank)
            if level < threshold:
                sequence.append((level, entry["donor"]))
            else:
                sequence.append((threshold, entry["donor"]))
    sequence.sort(key=lambda pair: (pair[0], pair[1]))
    return [donor for _, donor in sequence]


def _unit_comparison_bound(funder_count, need):
    """Provable upper bound on heap comparisons before the route is started."""
    depth = funder_count.bit_length()
    return 2 * funder_count + 2 * need * (depth + 1)


def _build_credential(entries, need, awards, threshold, route, meter):
    funders = []
    for entry in entries:
        units = awards[entry["donor"]]
        funders.append({
            "donor": entry["donor"], "weight": entry["weight"],
            "exposure": entry["exposure"], "room": entry["room"], "units": units,
            "rank_interval": [1, units] if units else None,
            "first_key": [entry["exposure"] + 1, entry["weight"]],
            "last_awarded_key": [entry["exposure"] + units, entry["weight"]] if units else None,
        })
    return {
        "need": need, "route": route,
        "comparisons": meter.comparisons, "probes": meter.probes,
        "threshold": [threshold.numerator, threshold.denominator] if threshold is not None else None,
        "funder_limit": MAX_FUNDERS,
        "funders": funders,
        "loans": [[donor, awards[donor]]
                  for donor in sorted(awards) if awards[donor]],
    }


def verify_credential(evidence):
    """Independently re-derive the allocation from the frozen funding boundaries.

    The evidence alone must prove that no awarded prefix crossed a donor's room,
    the protected/capacity boundary encoded in ``room``, the integer remainder,
    or the ID tie order at the threshold.
    """
    if not isinstance(evidence, dict):
        return False
    funders = evidence.get("funders")
    # The batch (bulk) credential is limited to four funders; the exact unit
    # route is the only route allowed beyond that boundary.
    if not isinstance(funders, list) or not 1 <= len(funders) <= 32:
        return False
    need = evidence.get("need")
    if type(need) is not int or need < 1:
        return False
    entries, seen = [], set()
    for funder in funders:
        try:
            donor = funder["donor"]
            weight, exposure, room, units = (funder["weight"], funder["exposure"],
                                             funder["room"], funder["units"])
        except (KeyError, TypeError):
            return False
        if not isinstance(donor, str) or donor in seen:
            return False
        seen.add(donor)
        if any(type(v) is not int for v in (weight, exposure, room, units)):
            return False
        if weight < 1 or exposure < 0 or not 0 <= units <= room:
            return False
        interval = funder.get("rank_interval")
        if units == 0:
            if interval is not None or funder.get("last_awarded_key") is not None:
                return False
        elif interval != [1, units] or funder.get("last_awarded_key") != [exposure + units, weight]:
            return False
        if funder.get("first_key") != [exposure + 1, weight]:
            return False
        entries.append({"donor": donor, "weight": weight, "exposure": exposure, "room": room})
    if sum(f["units"] for f in funders) != need:
        return False
    if sum(e["room"] for e in entries) < need:
        return False
    meter = ProofMeter(10 ** 18)
    entries.sort(key=lambda entry: entry["donor"])
    route = evidence.get("route")
    if route == "bulk":
        if len(funders) > MAX_FUNDERS:
            return False
        awards, threshold = bulk_awards(entries, need, meter)
        if evidence.get("threshold") != [threshold.numerator, threshold.denominator]:
            return False
    elif route == "unit":
        awards, _ = unit_awards(entries, need, meter)
        # The unit route records no water level; any stored threshold must be null.
        if evidence.get("threshold") is not None:
            return False
    else:
        return False
    if any(awards[f["donor"]] != f["units"] for f in funders):
        return False
    loans = [[donor, units] for donor, units in sorted(awards.items()) if units]
    return evidence.get("loans") == loans


def plan_loans(db, epoch, at, basis, rights, need, proof_budget=DEFAULT_PROOF_BUDGET):
    """Plan an exact loan allocation inside a caller-declared proof window.

    Returns ``None`` when funding is impossible (the caller denies the whole
    request), a ``proof_pending`` plan when no exact route fits the window, or
    a verifiable credential whose ``loans`` vector is the real funding vector.
    The pending path never mutates state, so no partial debit can occur.
    """
    integer(proof_budget, "proof_budget", 1)
    scope = basis["scope"]
    if borrowed(db, epoch, scope) + need > basis["borrow_cap"]:
        return None
    entries = _eligible_donors(db, epoch, at, basis, rights)
    if sum(entry["room"] for entry in entries) < need:
        return None
    funder_count = len(entries)
    if funder_count <= MAX_FUNDERS:
        # The water-level route orders fractions only through arithmetic; its
        # rational comparison count is zero, so any positive window admits it.
        meter = ProofMeter(proof_budget)
        awards, threshold = bulk_awards(entries, need, meter)
        return _build_credential(entries, need, awards, threshold, "bulk", meter)
    bound = _unit_comparison_bound(funder_count, need)
    if bound > proof_budget:
        return {"status": "proof_pending", "scope": scope, "need": need,
                "budget": proof_budget, "required_comparisons": bound,
                "funder_count": funder_count, "recoverable": True,
                "reason": "proof_window_exhausted"}
    meter = ProofMeter(proof_budget)
    try:
        awards, threshold = unit_awards(entries, need, meter)
    except ProofBudgetExhausted:
        return {"status": "proof_pending", "scope": scope, "need": need,
                "budget": proof_budget, "required_comparisons": bound,
                "funder_count": funder_count, "recoverable": True,
                "reason": "proof_window_exhausted"}
    return _build_credential(entries, need, awards, threshold, "unit", meter)


def allocate(db, epoch, at, basis, rights, need):
    """Backward-compatible per-unit allocation, retained as the exact oracle."""
    scope = basis["scope"]
    if borrowed(db, epoch, scope) + need > basis["borrow_cap"]:
        return None
    entries = _eligible_donors(db, epoch, at, basis, rights)
    if sum(entry["room"] for entry in entries) < need:
        return None
    awards, _ = unit_awards(entries, need, ProofMeter(10 ** 18))
    return sorted((donor, units) for donor, units in awards.items() if units)


def save_credentials(db, hold, credentials):
    rows = []
    for level, evidence in credentials:
        threshold = evidence["threshold"]
        threshold_text = f"{threshold[0]}/{threshold[1]}" if threshold is not None else None
        rows.append((hold, level, evidence["need"], evidence["route"],
                     evidence["comparisons"], threshold_text, encode(evidence)))
    db.executemany("""INSERT INTO allocation_credentials
        (hold,level,need,route,comparisons,threshold,evidence,consumed)
        VALUES(?,?,?,?,?,?,?,NULL)""", rows)


def load_credential(db, hold, level):
    record = row(db, "SELECT * FROM allocation_credentials WHERE hold=? AND level=?", hold, level)
    if record is None:
        return None
    return decode(record["evidence"])


def mark_consumed(db, hold, at):
    db.execute("UPDATE allocation_credentials SET consumed=? WHERE hold=? AND consumed IS NULL",
               (at, hold))
