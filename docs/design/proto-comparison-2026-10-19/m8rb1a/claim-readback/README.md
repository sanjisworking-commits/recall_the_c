# Rb-1a — a claimer holds the attempt its own statement wrote · evidence

Record: `docs/design/milestones/M8-Rb1a.md` §2 and §6.4. Found on 2026-12-04 by an independent read of the takeover code (finding C1 of `../lease-recheck/README.md`); corrected the same day, at the owner's direction, on branch `pg-m8rb1a-determinism` (draft PR #250) in `a03b257` (source) and `bc9ccff` (tests). **Not accepted.** No schema change, no migration.

## The defect

A worker that claims an event has to know which claim it made: every outcome it writes is conditional on the row still being `processing` at *its* attempt. It learnt that attempt from a second read of the row.

| Store | Claim | How the claimer learnt its attempt |
|---|---|---|
| SQLite | the first reservation (`reserve_event`) | insert, commit, **then read the row back** |
| SQLite | the retry of a `failed` event (`claim_failed_for_retry`) | update, commit, **then read the row back** |
| SQLite | the takeover of an abandoned event (`claim_stale`) | update, commit, **then read the row back** |
| both | `fill_references` — the statement that keeps the identifiers a redelivery brought, run after its claim | returned **the row as it was by then** |
| Postgres | the three claims | `RETURNING` — already what the statement wrote |

So:

1. a worker claims an event, at attempt *n*;
2. it is held up for longer than the lease before its next statement — a stalled process;
3. another worker lists the event as abandoned and takes it over, at attempt *n* + 1, and is at work on it;
4. the first worker runs again, reads the row, and is told it holds attempt *n* + 1;
5. it does the event's work and writes the outcome with that attempt — accepted, although the claim is the other worker's.

That breaks the rule the record states (§2, *Outcomes need the claim*): an outcome was written by a worker that did not hold the event, and the worker that did hold it is refused when it finishes. Both do the event's work. The work is idempotent — one payment record per payment — so no second record follows; but which outcome stands, and which delivery is acknowledged, was no longer decided by the claim. The attempt limit was read from the same wrong figure.

**How it can arise.** Step 2 needs a process stalled for a whole lease — five minutes — between two adjacent statements. It was not seen happening; it was found by reading, and is reproduced by a hook that holds the worker up at that point.

## The correction

Each claim hands its caller the row as its own statement wrote it. The row is not read again to learn what was claimed.

| Where | Now |
|---|---|
| SQLite `reserve_event`, `claim_failed_for_retry`, `claim_stale` | the statement ends in `RETURNING`, and the row it returns is what the caller gets |
| `fill_references`, both stores | returns the event it was given with the two identifiers as the row now holds them, and nothing else of the row. The identifiers are filled whoever holds the event by then — they are facts about the event — and are still never overwritten |
| Postgres claims | unchanged |

The statements' conditions are unchanged, so who gets an event is as it was. A worker that lost its event while held up is now refused the outcome like any handler that outlived its lease: a delivery is answered 503 and not acknowledged, a reclaim pass counts the event as lost.

**What it needs.** `RETURNING` came with SQLite 3.35 (March 2021); until now, by a search of the source, the newest SQLite feature in use was the upsert of 3.24. Only the local store is concerned: the hosted application keeps events in Postgres. Here SQLite is 3.53.3; the unit tests exercise every claim, so a runner with an older SQLite fails them outright.

## Tests

"Held up" is done without threads or sleeps. On SQLite the worker has its own connection to one database file, opened as the application opens its own, and that connection runs "what happens meanwhile" straight after the worker's next commit. On Postgres the worker has a pool that does the same when the connection it is using is given back, or — for `fill_references` — the test steps in just before that statement. Meanwhile is always the same: the claim is made as old as the lease, and another worker lists the event and takes it over, as a reclaim pass does. Each test checks that this did happen.

| Test | Store | Shows |
|---|---|---|
| `test_a_claimer_held_up_after_its_claim_holds_the_attempt_it_wrote` (4 cases: first delivery, redelivery of a failed event, redelivery of an abandoned event, reclaim pass) | SQLite, one file, three connections | the held-up worker comes back holding the attempt it wrote; its outcome is refused and the row untouched; the other worker's outcome is accepted. **Before the change it is told the other's attempt** — 2 instead of 1, 3 instead of 2 |
| `test_a_worker_held_up_after_its_claim_cannot_finish_an_event_another_worker_took` (the same 4) | SQLite | the same through the processor: a delivery does its work and is answered 503, not owned; a reclaim pass ends `examined 1, lost 1`. **Before the change the delivery is answered 200 and owned, and the pass ends `completed 1`** |
| `test_filling_the_references_keeps_the_callers_own_claim` | SQLite | `fill_references` gives back the caller's event with the dispute it brought and the payment the row already had; the row's claim is not touched; with nothing to fill, the same object comes back. **Before the change it gave back attempt 3 to the holder of attempt 2** |
| `test_rb1a_filling_the_references_keeps_the_callers_own_claim` | Postgres | the same |
| `test_rb1a_a_redelivery_held_up_before_its_references_cannot_finish_an_event_another_took` (2 cases: the event found `failed`, and found abandoned) | Postgres | the two ways a redelivery claims there, through the processor, held up between the claim and `fill_references`: 503, not owned; the row is the other worker's, whose outcome is accepted; no advisory lock left. **Before the change: 200 and owned** |
| `test_rb1a_a_claimer_held_up_after_its_claim_holds_the_attempt_it_wrote` (3 cases: first delivery, retry of a failed event, takeover) | Postgres | the three claiming statements, which already returned what they wrote, under the same sequence. **These three pass before the change too**: they pin what was right, and the mutation check below shows they would catch its loss |

Counts: `tests/test_billing_safety_rb1a.py` 67 → 76 cases; `tests/test_subscription_billing_postgres.py` 14 → 20 (integration marker).

## Verification — 2026-12-04, candidate `bc9ccff` (source `a03b257`)

| Check | Result |
|---|---|
| The new tests on the source before the change, `fd35e87` (`before-the-change.txt`) | SQLite: **all 9 new cases fail**; Postgres: **3 fail** (`fill_references`), the 3 that pin the claiming statements pass |
| `tests/test_billing_safety_rb1a.py` | 76 passed |
| Postgres modules on a throwaway local Postgres 17.11, migrations at `0029` (`postgres-run.txt`) | **30 passed** — `test_subscription_billing_postgres.py` 20, `test_free_law_choices_postgres.py` 10 |
| Mutation check of this correction (`mutation-check.txt`, made by `tools/mutate_claim_readback.py`) | **10 of 10 caught** — below |
| Mutation check of the lease recheck, run again on this source (`mutation-check.txt`, second part) | **6 of 6 caught**, as on `092358e` |
| The new tests repeated in one process | the 9 SQLite cases 40 times each (360 passed), the 6 Postgres cases 25 times each (150 passed) |
| Full local suite | **4501 passed, 164 skipped, 31 deselected, 0 failed** at `bc9ccff` (623 s) — 9 more passing and 6 more deselected than the 4492 / 25 before, the new cases (`full-suite.txt`) |
| Page read-back | at `bc9ccff`, `--as-of 2026-12-04T12:00:00+05:30 --tick-saves`, read twice (byte-identical files), against the read-back of `1235344` committed in `../determinism/readback-clock/`: **362 rows identical, 0 changed, 0 in one only** — the two files differ in the recorded commit and in nothing else (`readback-diff-1235344-vs-bc9ccff.json`) |
| CI | the pull-request run on the pushed head, in the checks of PR #250 (`M8-Rb1a.md` §6.4, row C3) |

The throwaway cluster was made with `initdb` in a scratch directory for this run, listened on `127.0.0.1:54329` only, and was stopped and removed afterwards. No shared database was touched; the change needs no migration.

### Mutation check

Each line is one change made to the source, the tests run against it, and the change undone (`git status` of `src/` clean afterwards). K1–K4 and K6–K9 put a second read of the row back; K5 and K10 make `fill_references` hand back the identifiers the delivery brought instead of the row's.

| Changed | SQLite module | Postgres module |
|---|---|---|
| nothing | 76 passed | 20 passed |
| K1 SQLite first reservation: the row read back after the insert | **2 failed** | — |
| K2 SQLite retry of a failed event: the row read back after the claim | **2 failed** | — |
| K3 SQLite takeover: the row read back after the claim | **4 failed** | — |
| K4 SQLite `fill_references`: the row as it is by then | **2 failed** | — |
| K5 SQLite `fill_references`: the delivery's identifiers, not the row's | **1 failed** | — |
| K6 Postgres first reservation: the row read back after the insert | — | **1 failed** |
| K7 Postgres retry of a failed event: the row read back after the claim | — | **1 failed** |
| K8 Postgres takeover: the row read back after the claim | — | **1 failed** |
| K9 Postgres `fill_references`: the row as it is by then | — | **3 failed** |
| K10 Postgres `fill_references`: the delivery's identifiers, not the row's | — | **1 failed** |

All ten were caught on the first run; no test was changed after it.

## Found, not changed

- **A duplicate delivery still leaves the local SQLite connection inside an open write transaction** (C2 of `../lease-recheck/README.md`). It is in the same function and was not asked for; it is not touched.
- **The SQLite `mark_event_status` still reads the row back after its write**, for its return value. Nothing is decided from it: the processor uses it for one log line, whose attempt figure can therefore be another worker's if the event is claimed again in between. The Postgres one returns what it wrote.
- The unverified doubts of the independent read (`../lease-recheck/README.md`) are as they were.

## Commands

    # the tests
    PYTHONPATH=src <python> -m pytest -q -p no:cacheprovider tests/test_billing_safety_rb1a.py
    PLAYGROUND_PG_TEST_URL=postgresql://postgres@127.0.0.1:54329/pgb1 PYTHONPATH=src <python> -m pytest -m integration -q -rA \
        -p no:cacheprovider tests/test_subscription_billing_postgres.py tests/test_free_law_choices_postgres.py

    # the mutation check (edits src/ while it runs and writes it back: run nothing else beside it)
    PLAYGROUND_PG_TEST_URL=postgresql://postgres@127.0.0.1:54329/pgb1 PYTHONPATH=src <python> \
        docs/design/proto-comparison-2026-10-19/m8rb1a/claim-readback/tools/mutate_claim_readback.py

The throwaway cluster is made as in `../lease-recheck/README.md`.
