# Fixed-population activity sampling

The activity group records a public finite identity catalog, independent collector bindings, committed private snapshot digests, one uniform coordinated permutation, fixed per-collector sample sizes and complete selected-identity reports. A cut freezes all source versions before the sampler supplies a draw. The sampler's uniform-without-replacement contract and the collectors' truthful complete reports are trusted synthetic inputs, not properties proved from real-world data. A caller cannot choose a second draw for the same committed population through another cut ID.

The original full activity sets are not stored in the workbench. Commitments alone do not verify the truth of hidden activity. Administrative SQLite access is not a security boundary; role strings model pre-authorized local operators.

This first version accepts a sampling cut only for a one-collector domain. Registering another source invalidates its old cut and requires a future joint population contract; it does not silently reinterpret a single-source qualification as a union. Full-census reports must match their precommitted canonical SHA256; partial report completeness remains a trusted collector obligation.

The admission group currently binds one collector to each gated tenant. It inverts a fixed-sample hypergeometric lower tail with exact integers to produce an upper bound. It does not combine collectors, estimate their union, or support adaptive stopping. A qualifying fact does not manufacture resource capacity. The normal reserve action requires a current qualifying fact for a gated tenant and still executes the original exact root-to-leaf quota and borrowing checks. A new source version invalidates subsequent use of old qualification without rewriting the qualification or earlier admitted holds.

Commands are activity_domain, activity_source, activity_commit, activity_cut, activity_report, activity_bind and activity_qualify, routed through independent activity and admission entries. reserve accepts an optional qualification ID. The original ungated flows are unchanged. The automated cases in tests/test_activity_admission.py exercise census qualification, exact sample tails, source changes, fixed-draw uniqueness, role/scope rejection and replay.

Run from the repository root:

    python -B -m unittest discover -s tests -v

A runnable sequence uses a fresh database: grant fixtures/grant-normal.jsonl, activity fixtures/activity-normal.jsonl, admission fixtures/admission-normal.jsonl, reserve fixtures/activity-reserve.jsonl, then audit. All commands use python -B -m tenantquota --db PATH before the group.

The full executable validation entry is python -B scripts/verify_activity.py. It runs the unit suite and the four independent CLI stages followed by raw-command replay audit, using only temporary databases outside this checkout.
