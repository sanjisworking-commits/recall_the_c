# Rb-1a — the lease is rechecked when an abandoned event is taken over · evidence

Record: `docs/design/milestones/M8-Rb1a.md` §2 and §6.3. Found on review on 2026-12-04; corrected the same day on branch `pg-m8rb1a-determinism` (draft PR #250) in `689bc21` (source) and `7397375`, `092358e` (tests). **Not accepted.** No schema change, no migration.

## The defect

`claim_stale` — the one statement by which a reclaim pass or a redelivery takes over an event whose handler did not finish — succeeded on two conditions: the row is still `processing`, and its attempt is the one the caller read. Neither says the claim is still abandoned. A reclaim that cannot finish (provider unreachable, subscription busy, a failed write) puts the event off: the row stays `processing` **at the same attempt** and its lease is restarted (`WebhookProcessor._defer`).

So, in both stores:

1. a reclaim (the holder) takes an abandoned event and is slow — its claim runs out while it is still at work;
2. a second pass (the scanner) lists the event as abandoned;
3. the holder gives up and puts the event off: same status, same attempt, new lease;
4. the scanner takes what it listed — status and attempt match — and retries the event at once.

That breaks the rule the record states (§2, *A reclaim that cannot finish*): the next attempt comes no sooner than one lease later. Each time it happens, one of the event's bounded attempts is spent without the pause before it, and the provider is asked again at once; an event is then given up as a problem event sooner than the rule intends. The holder has finished by step 4, so the two never worked on the event at the same moment, and an outcome is still written only by the worker that holds the claim.

**How it can arise.** Step 1 needs a holder that is still at work after its lease has run out. Its own work is bounded far below the lease (a ten-second lock wait, a timeout on each provider request), so this takes a stalled process or a clock that steps, not ordinary slowness. It was not seen happening; it was found by reading, and is closed by construction.

## The correction

The lease is part of the compare-and-set. `claim_stale` takes the limit as a required argument, and both callers pass the one they already had — the reclaim pass the limit it listed by, a redelivery the limit it judged the row by.

| Store | Condition added to the takeover |
|---|---|
| Postgres | `AND updated_at <= %s` |
| SQLite | `AND julianday(updated_at) <= julianday(?)` — the stamps are ISO text there, compared as times (to the millisecond) whatever offset or precision each was written with |

## Tests

| Test | Store | Shows |
|---|---|---|
| `test_a_reclaim_pass_leaves_an_event_whose_lease_was_renewed_after_it_listed_it` | SQLite, one file, two connections | **the exact sequence with two real reclaim passes**; the scanner's pass ends `examined 1, lost 1` and calls the provider not at all. On the source before the change it ends `examined 1, deferred 1`: it took the event |
| `test_rb1a_a_reclaim_pass_leaves_an_event_whose_lease_was_renewed_after_it_listed_it` | Postgres, two pooled connections | the same |
| `test_a_claim_renewed_after_the_scan_is_not_taken_over`, `test_rb1a_a_claim_renewed_after_the_scan_is_not_taken_over` | both | the sequence at the store: list, put off, claim → nothing; a lease later, taken |
| `test_a_redelivery_does_not_take_over_a_claim_renewed_after_it_read_the_row`, `test_rb1a_a_redelivery_takes_an_expired_claim_and_not_one_renewed_after_it_read_the_row` | both | the other caller: a redelivery owns nothing if the claim was renewed between its read and its takeover, and still takes an expired one |
| `test_the_takeover_and_the_list_agree_on_when_a_lease_has_run_out` | SQLite | a claim exactly at the limit is listed and taken; one second inside it is neither |
| `test_the_takeover_reads_the_stored_lease_as_a_time_however_it_was_written` (5 cases) | SQLite | one instant in five ISO spellings (`+00:00`, microseconds, `+05:30`, `Z`, no offset) is judged alike |
| `test_claiming_an_abandoned_event_is_one_compare_and_set`, `test_an_outcome_is_written_only_while_the_claim_is_held`, `test_rb1a_claim_is_one_compare_and_set_and_outcomes_need_the_claim` | both | existing; they now age the claim and pass the limit, and re-age it before each further condition, so the attempt and the status are each still shown to stop a takeover on their own |

Counts: `tests/test_billing_safety_rb1a.py` 58 → 67 cases; `tests/test_subscription_billing_postgres.py` 11 → 14 (integration marker).

The new threaded tests were also run repeatedly in one process to see whether they are steady: the four SQLite sequence tests 40 times each (160 passed), the four Postgres ones 25 times each (100 passed).

## Verification — 2026-12-04, candidate `092358e` (source `689bc21`)

| Check | Result |
|---|---|
| The regression test on the source before the change | **fails**: the scanner's pass ends `(examined 1, lost 0, completed 0, deferred 1, problem 0)` — it took the event |
| `tests/test_billing_safety_rb1a.py` | 67 passed |
| Postgres modules on a throwaway local Postgres 17.11, migrations at `0029` (`postgres-run.txt`) | **24 passed** — `test_subscription_billing_postgres.py` 14, `test_free_law_choices_postgres.py` 10 |
| Mutation check (`mutation-check.txt`, made by `tools/mutate_lease_recheck.py`) | **6 of 6 caught** — below |
| Full local suite and CI | `M8-Rb1a.md` §6.3, rows L3 and C2 |

The throwaway cluster was made with `initdb` in a scratch directory for this run, listened on `127.0.0.1:54329` only, and was stopped and removed afterwards. No shared database was touched; the change needs no migration.

### Mutation check

Each line is one change made to the source, the tests run against it, and the change undone (`git status` of `src/` clean afterwards).

| Changed | SQLite module | Postgres module |
|---|---|---|
| nothing | 67 passed | 14 passed |
| L1 SQLite takeover: no lease condition | **10 failed** | — |
| L2 SQLite takeover: the lease compared as text, not as a time | **5 failed** | — |
| L3 Postgres takeover: no lease condition | — | **3 failed** |
| L4 the reclaim pass gives the takeover "now" instead of the limit it listed by | **1 failed** | **1 failed** |
| L5 SQLite redelivery gives the takeover "now" | **1 failed** | — |
| L6 Postgres redelivery gives the takeover "now" | — | **1 failed** |

**The first run caught five of the six.** At `1235344`, L2 passed all 67 tests: the two limits of the spellings test happened to sort the same way as text as they do as times. The test was corrected in `092358e` — the limits are now written in the other offset from the stored stamp, so that a string comparison judges every spelling wrongly against one limit or the other — and the check above is the run on that commit.

## An independent read of the takeover code — found, not changed

After the correction, a separate automated review was given the code and the six rules it is meant to keep, not the conclusion, and asked for any sequence that breaks them. By its own account — its figures were not re-run here — it found none against the corrected takeover on a common clock: on SQLite in 8,400 random interleavings of the real processor, a harness that does find the defect again once the lease condition is removed; on Postgres by reading only. It reported two further things, **both reproduced here separately and neither changed** — they were not what the review of 2026-12-04 asked for, and the first would change `src/`. *(Later the same day the owner directed C1 to be corrected: `a03b257`, `../claim-readback/README.md`. C2 is unchanged.)*

| # | What | Status |
|---|---|---|
| C1 | **A claimer learns which attempt it holds from a second read of the row.** In the SQLite store `reserve_event`, `claim_failed_for_retry` and `claim_stale` write the claim, commit, and then read the row back; `fill_references` returns the row as it is then, in both stores. A worker held up for a whole lease between its claiming statement and that read, while another worker takes the event, is told it holds the other's attempt — and its outcome write is then accepted. Reproduced at the store: a worker that claimed attempt 2 was told attempt 3, which another held, and its `processed` was written. On Postgres the insert and the takeover use `RETURNING` and are safe; the window there is `fill_references`, on a redelivery that carries a payment or dispute identifier | Present since Rb-1a was built; the same order of unlikelihood as the defect above (a process stalled for five minutes, here between two adjacent statements). **Proposed:** each claim returns what its own statement wrote (`RETURNING`, or refuse ownership if the re-read row is not at the attempt just written), and `fill_references` returns the event it was given with only the two references filled in. Not done: it is a further source change, for the owner to direct. **Corrected on 2026-12-04, as proposed, at the owner's direction: `a03b257` — `../claim-readback/README.md`** |
| C2 | **A duplicate delivery leaves the local SQLite connection inside an open write transaction.** The `INSERT` fails on the unique event id under Python's implicit `BEGIN`, and the not-owned return neither commits nor rolls back. Reproduced: `in_transaction` is true afterwards and a second connection's write is refused, "database is locked", until the application next commits | Local store only, and only matters to a second process — the reclaim command run beside a serving local application. Older than Rb-1a. **Proposed:** end the transaction in that branch |

Its doubts, **not verified here**, for whoever reviews next: both the stamp and the limit come from application clocks, so a claimer whose clock runs ahead takes over that much early, and stamps are floored to the second (a claim can be taken up to a second early); the SQLite list parses stamps with Python and the takeover with `julianday`, which agree for everything the application writes; the start-up pass runs once, when the event whose abandonment caused the restart is still inside its lease (the record's D2); a provider retry that arrives while the first handler is still at work is acknowledged, so if that handler then fails nothing redelivers the event (the record's D3 assumes a redelivery); the per-subscription advisory lock is session-level and the hosted pool may be in transaction mode (B1-B02, not checked against the hosted pooler); `mark_event_status` still accepts a write without an attempt, which no caller in `src/` uses.

## Commands

    # the regression tests
    PYTHONPATH=src <python> -m pytest -q -p no:cacheprovider tests/test_billing_safety_rb1a.py
    PLAYGROUND_PG_TEST_URL=postgresql://postgres@127.0.0.1:54329/pgb1 PYTHONPATH=src <python> -m pytest -m integration -q -rA \
        -p no:cacheprovider tests/test_subscription_billing_postgres.py tests/test_free_law_choices_postgres.py

    # the throwaway cluster (Homebrew PostgreSQL 17; LC_ALL is needed on macOS)
    initdb -D <scratch>/data -U postgres --auth=trust -E UTF8 --no-locale
    LC_ALL=en_US.UTF-8 pg_ctl -D <scratch>/data -l <scratch>/server.log \
        -o "-p 54329 -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" -w start
    createdb -h 127.0.0.1 -p 54329 -U postgres pgb1
    pg_ctl -D <scratch>/data stop

    # the mutation check (edits src/ while it runs and writes it back: run nothing else beside it)
    PLAYGROUND_PG_TEST_URL=postgresql://postgres@127.0.0.1:54329/pgb1 PYTHONPATH=src <python> \
        docs/design/proto-comparison-2026-10-19/m8rb1a/lease-recheck/tools/mutate_lease_recheck.py
