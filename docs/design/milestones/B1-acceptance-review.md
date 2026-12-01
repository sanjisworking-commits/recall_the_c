# B1 — Entitlement foundation · review for local acceptance

| Item | Value |
|---|---|
| Status | **Accepted (local), as carried in the tested stack, by the owner on 2026-12-01 (§6).** Not green on its own commit; the three original failing tests, the later correction, the half-built 5-4 and every blocker of §4 are retained. Not hosted acceptance, a merge, a migration or an activation |
| What is reviewed | PR #230, branch `pg-b1-entitlement-foundation`, head `56bdd82` (unchanged since 2026-11-05), based on `pg-m2-act-head` |
| Why now | M8-Rb changes the resolver B1 introduced; the M8-R plan made B1's acceptance a precondition of that work |
| Record so far | B1 has no milestone file. Its record is PR #230's description and its dated comments (2026-11-03 and four of 2026-11-05). This review does not rewrite them |
| Where a sign-off would be recorded | this file, against the owner's direct answer |

## 1. What B1 is

The owner-approved decisions of the tier-revision plan (v3.9), implemented behind one flag, `PLAYGROUND_TIER_MODEL` (`monthly` by default = behaviour before B1; `choices` = the new model). Authority: implementation of the decisions approved on 2026-11-02 only (`ENTITLEMENT_DECISIONS.md` §2), then three reviewer follow-ups on 2026-11-05 within that authority.

## 2. Scope against the approved decisions

| Decision (approved 2026-11-02) | In B1 | Evidence |
|---|---|---|
| 5-9a additive permanent-choice ledger | yes — `user_playground_choice`, insert-only, unique per account and law | migration `20261103_0028`; `tests/test_free_law_choices.py`; Postgres module |
| 5-21 no backfill, deletion or reset | yes — the migration is schema-only; its downgrade is refused | migration tests; executed on a throwaway Postgres |
| 5-19 consume only on a successful save, atomically | yes — choice, roster membership, overlay membership and sections in one transaction; failure outcomes classified by evidence (`rolled_back` / success / `unknown`) | SQLite and Postgres commit-boundary tests |
| 5-23 automatic continuation; Keep / decline retired | yes — carry-forward at the next save point; removed laws are not carried | month-boundary tests on both databases |
| 5-22 one activation flag, off by default | yes | resolver matrix tests |
| 5-6a existing permissions on existing personal material | yes — Calendar create / edit gated, existing material untouched | gate tests |
| **5-4 paid → Free** | **in part.** Built: the ledger is never edited by a paid period; saved data is kept; removed laws do not return. **Not built: the user's explicit selection of the remaining allowance, and any restriction of the laws added while paying.** A former payer under `choices` has 0 of 3 choices used and every law usable (finding H2, pinned by `test_known_defect_h2_…` in M8-Ra) | `M8-Ra.md` §3 |

**PR #230's description says B1 "implements … 5-4".** That overstates it: the preservation half is built, the selection half is not. The description carries a dated correction from this review; the gap itself is M8-Rb's R3 and R4.

Also in B1, beyond those decisions and **not behind the flag**:

| Change | Reaches `monthly` users |
|---|---|
| Max is no longer sold (offers, gate selectors, create and change routes refuse it); existing Max subscriptions are recognised unchanged | **yes** — built on the reviewer's note of 2026-11-05; the owner's "Max never offered" is recorded on 2026-11-07 (M5 Q7) |
| B1-B02: one reconciliation per provider subscription at a time (webhook and support reconcile) | **yes**, not visible |
| The Add page no longer creates a month's period for an account that cannot open the Playground | **yes**, not visible |

## 3. Verification on exact commits

| Check | Commit | Date | Result |
|---|---|---|---|
| Full suite, local (`-m "not integration"`) | `56bdd82` | 2026-12-01 | **3 failed / 3994 passed / 163 skipped / 14 deselected** (684.4 s) — the same three tests as every earlier run of B1 |
| CI, pull-request run 42005975003, pytest executed | `56bdd82` | 2026-11-05 | 3 failed / 3994 passed / 163 skipped / 14 deselected |
| Postgres integration modules (ledger, atomic save, concurrency, B02 lock, B03, two-connection pool) on a throwaway local Postgres 17.11, migrations applied to `0028` | `56bdd82` | 2026-12-01 | **13 passed** (also 13 passed on 2026-11-05, as recorded on the PR) |
| The same Postgres modules | stack head `5385030` | 2026-12-01 | **13 passed** |
| Full suite, local and CI, with B1's code underneath ten later batches | `0f36525` (M8-Ra) | 2026-11-28 | local 4426 passed / 177 skipped / 0 failed; CI 4425 passed / 0 failed |

**B1 is not green on its own commit, and has never been.** The three failures are `tests/test_devices_m4c.py::test_existing_registered_device_stays_allowed_at_churn_cap`, `::test_admin_reset_does_not_erase_replacement_history` and `::test_admin_clears_replacement_lock_with_audit`. They fail identically at B1's branch point `6b45d27`, before any B1 change; they depend on the real date and were corrected two batches later (`1b7d245`, "Pin the fixture clock in the three device-replacement tests", in M5). Every branch above B1 contains `56bdd82`, and the suite is green at the head of the stack with those tests passing.

**B1's own source since `56bdd82`:** the resolver, the ledger and roster repositories, the subscription service, the webhook processor and the migration are unchanged in the ten branches above it. Three files under B1's directories were added to later, for presentation: `entitlements/dependencies.py` (cohort predicates), `devices/routes.py` and `subscriptions/routes.py` (labels).

CI has no Postgres service: the integration modules run only locally. Under `monthly` no code path queries the ledger table (every read is guarded by the flag or by the `ledger` argument).

## 4. What acceptance would have to leave open

**Activation blockers** — `choices` must not be switched on while any stands:

- **H2**: paid → Free selection missing (the unbuilt half of 5-4).
- **H3**: under `choices` only an account with *no* subscription row is Free, so a checkout that was started and abandoned removes the Free Playground. The row has no practical automatic expiry (`M8-Rb-plan.md` F4).
- **5-6b** (deferred by the owner), **5-20** and **5-13** (unresolved): B1 isolates them — every interrupted or ended subscription keeps its previous disposition; there is no operational write guard (B1-F20) and no billing containment (B1-F21).

**Findings from the M8-Rb inspection that concern code B1 touched or relied on** (none is a regression introduced by B1):

- a payment record never grants access; the resolver reads status and stored dates only;
- a webhook event left in `processing` is acknowledged on every retry and never reprocessed;
- cancel, plan change and checkout completion do not take the B1-B02 lock;
- `ReconciliationBusy` is not handled in the support reconcile (a 500);
- under `choices` a live row with an elapsed stored period gives no Playground at all.

**Engineering items left open by the PR itself:** B1-B04 (unknown plan id flag), B1-B05 (reconciliation script); the month's period row is written in its own transaction before the save.

**Before any merge** (not asked for here): migration `0028` is applied by hand — nothing applies migrations on deploy — and it is not applied to staging or production.

**NOT RUN:** hosted and staging checks; provider behaviour; Postgres under CI.

## 5. The decision

| Option | Meaning |
|---|---|
| **A — accept B1 (local) at `56bdd82` as carried in the stack** | B1's code becomes the accepted local foundation for M8-Rb. The three device-test failures on its own commit are recorded as pre-existing and corrected at `1b7d245`; the evidence of green is the stack head. H2, H3, the blockers and the findings of §4 stay open. *Recommended by this review* |
| B — require green on B1's own branch first | the device-test correction and the date corrections are brought down to B1 and merged up through ten branches, changing every accepted head above it for no change in behaviour |
| C — not yet | name what is missing |

Local acceptance would not be hosted acceptance, a merge, a deployment, a migration of any shared database or an activation of `choices`.

## 6. Owner sign-off

**Accepted (local), as carried, 2026-12-01.** Asked directly whether to accept B1 locally — with the question stating that it is not green on its own commit (three device tests that already failed before B1 and were corrected later at `1b7d245`), that the stack on top of it is green, and that decision 5-4 is only half built — the owner answered: "Accept as carried". The alternatives offered — require green on B1's own branch first; not yet — were not chosen.

| | |
|---|---|
| Accepted | PR #230 head `56bdd82`, as carried in the stack (evidence of green: `0f36525`, 4426 passed locally, 4425 in CI) |
| Retained on the record | the three failing tests on `56bdd82` itself and their correction at `1b7d245`; 5-4 built in part (H2); H3; 5-6b, 5-20, 5-13; the findings and engineering items of §4; every NOT RUN entry |
| Does not give | hosted acceptance, merge, application of migration `0028` to any shared database, deployment, `choices` activation |
