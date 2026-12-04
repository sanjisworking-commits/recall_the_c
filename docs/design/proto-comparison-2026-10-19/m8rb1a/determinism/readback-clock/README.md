# The read-back's reference instant (`--as-of`) · evidence

Record: `docs/design/milestones/M8-Rb1a.md` §6.3. Made 2026-12-04 on branch `pg-m8rb1a-determinism`, tool at `1235344`. Follows `../README.md` §3, finding N1. Tooling only. Not accepted.

## What was still wrong after `--tick-saves`

`--tick-saves` fixed the order of the saves. The read-back was still tied to the moment it was made:

- the pages carry dates, so two read-backs made on different days differ for that reason alone;
- the tool counted its states' dates from the UTC date while the Playground's day is the Asia/Kolkata date, so between 00:00 and 05:30 IST it seeded a different day from the one the application was in;
- "read both sides in one sitting" does not help a sitting that crosses midnight.

## What changed

`readback_m8.py --as-of <instant>` is an explicit reference instant shared by the tool's states and the application's clock.

| | Without `--as-of` | With `--as-of` |
|---|---|---|
| The clock the application reads | the real one | **stands still at the instant** for the whole run (`fakedate_plugin.freeze`) |
| The states' dates (billing periods, "learned yesterday") | counted from the real time at start | counted from the instant |
| Which calendar those dates are in | **Asia/Kolkata**, the application's — until 2026-12-04 the UTC date | the same |
| The process time zone | **set to Asia/Kolkata** | the same |
| Recorded in `readback.json` → `clock` | `pinned: false`, `timezone`, `today` | `as_of`, `pinned: true`, `timezone`, `today` |

An instant written without an offset is read as Asia/Kolkata. The tool refuses to run if the application's own time zone is no longer the one it assumes. `diff_readback_m8.py` prints a note when the two read-backs it compares differ in `clock`. From 05:30 to midnight IST the UTC and Asia/Kolkata dates are the same, so a real-clock read-back made then is what it was before.

Not pinned: the database's own clock (`CURRENT_TIMESTAMP`) and `time.monotonic`. No row was seen to depend on either.

## Results — `runs.json` has every digest

All on 2026-12-04, 11:33–11:37 IST, tool at `1235344`, each run about 14 s.

| Check | Runs | Result |
|---|---|---|
| Same instant, same result | 6 × `--as-of 2026-12-04T12:00:00+05:30 --tick-saves` | **six byte-identical files**; one is kept in `readback-asof-2026-12-04T1200-1235344/` |
| Baseline against candidate | the accepted M8-Ra head `5385030` (worktree `pg-m8ra`, not written to) read twice with the same options | byte-identical to each other; **against this branch: 362 rows identical, 0 changed, 0 in one only** (`diff-baseline-5385030-vs-1235344-as-of-the-same-instant.json`) |
| **A read-back from another day is reproduced** | `--as-of 2026-12-02T09:17:05+05:30 --tick-saves`, run on the 4th | **362 rows identical, 0 changed** against the read-back committed on the 2nd, which was made at that moment on the real clock (`diff-evidence-of-2-dec-vs-read-on-4-dec-as-of-then.json`); all 364 rows equal in every recorded field |
| A run cannot cross a date boundary | `--as-of 2026-12-02T23:59:58+05:30` — two seconds before midnight, the run takes 14 | the same 364 rows as at 09:17 that day (`diff-as-of-0917-vs-235958-same-day.json`) |
| The machine's zone does not matter | `--as-of 2026-12-02T01:30:00+05:30`, once normally and once from a process started with `TZ=UTC` | byte-identical files |
| The real clock still works | `--tick-saves` alone, at 11:36 IST on the 4th | the same rows as `--as-of` noon that day |
| The 05:30 IST edge | `--as-of` 01:30 against 09:17, the same Asia/Kolkata day | 336 rows identical, **26 changed — the Devices page of every state, and nothing else** (`diff-as-of-0917-vs-0130-same-day.json`). Before the change 96 rows differed (`../README.md` N1) |

**The 26 Devices rows are the application's, read correctly.** The Devices page prints each device's "Last seen" and "Registered" stamps as they are stored, in UTC and without saying so: at 01:30 IST on 2 December it reads "Last seen 01 Dec 2026 20:00 · Registered 01 Dec 2026". The read-back normalises clock times, not dates, so before 05:30 IST the page's date is the day before. Not changed — it is a page, not the tool — and noted for the programme in `M8-Rb1a.md` §6.3.

**Evidence made before this change.** A read-back made with the real clock between 05:30 and midnight IST is reproduced by `--as-of` at that moment (the third row). One made between 00:00 and 05:30 IST — the two spaced read-backs of `../../README.md`, made at about 02:30 IST on 2 December — was seeded from the UTC date and is not reproduced by this tool, by design: read as of 02:30 IST that day, 70 of the 362 rows differ from the committed candidate (billing 18, Calendar 22, Today 22, home 4, Profile 4), because the states' dates are now the application's day and not the day before. Their comparison with each other stands.

## Commands

    TOOLS=docs/design/proto-comparison-2026-10-19/m8/tools

    # both sides of a comparison: the same instant, the same options
    PYTHONPATH=.:src <python> $TOOLS/readback_m8.py --out <candidate dir> --as-of 2026-12-04T12:00:00+05:30 --tick-saves
    (cd <baseline checkout> && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src <python> <this checkout>/$TOOLS/readback_m8.py \
        --out <baseline dir> --as-of 2026-12-04T12:00:00+05:30 --tick-saves)
    <python> $TOOLS/diff_readback_m8.py <baseline dir>/readback.json <candidate dir>/readback.json --out <dir>
