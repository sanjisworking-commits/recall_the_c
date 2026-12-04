# Rb-1a follow-up — the two determinism observations (O2, O3) · evidence

Record: `docs/design/milestones/M8-Rb1a.md` §6.2. Made 2026-12-02 on branch `pg-m8rb1a-determinism`, cut from `pg-m8rb1a-billing-safety` at `3a33d8b`.

**Tests and tooling only: no file under `src/` differs from `3a33d8b` at `fdf41fb`, the last commit this page describes.** Nothing here is accepted, merged or deployed, and nothing here is part of the Rb-1a candidate as verified at `d4fc43b`.

**Later commits on the same branch (2026-12-04, `M8-Rb1a.md` §6.3) are outside that statement:** `689bc21` changes `src/` — the lease recheck, `../lease-recheck/` — and two of the findings of §3 below were then acted on: N1 by `readback_m8.py --as-of` (`readback-clock/`), N2 by removing the exception (`date-sweep/screen9-month-ends*.json`).

| Commit | Kind | What |
|---|---|---|
| `025dac3` | tests | `tests/test_calendar_family.py::test_f11_overdue_legend_matches_the_month_grid` runs on every date |
| `ffe83ad` | tooling | `m8/tools/sweep_test_dates.py` — chosen tests at many simulated dates; a skip counts against a date as a failure does |
| `23c48f5` | tooling | `m8/tools/readback_m8.py --tick-saves`; `diff_readback_m8.py` says when two read-backs were not made the same way; a pointer in `m8rb1a/tools/readback_spaced.py` |
| after it | documents | this folder with its two evidence tools (`tools/`), `M8-Rb1a.md` §6.2, a note in `m8rb1a/README.md` |

**Full local suite at `23c48f5`, run twice: 4483 passed, 164 skipped, 22 deselected, 0 failed** (`full-suite.txt`). 795 s and 821 s, each beside other runs; alone the suite takes about 510 s. Against `d4fc43b` on the same date (4482 / 165 / 22): the Calendar test passes instead of skipping, nothing else. The 164 skips: 155 need Playwright, 9 need corpus files. **Not run for this branch:** CI (the branch is not pushed), the Postgres integration modules, the Playwright-gated tests.

## 1. O3 — the Overdue test skipped itself on the 1st and 2nd of every month

**Before.** The test seeds one review missed two days ago and one due today, then reads the current month's Calendar. On the 1st and 2nd the missed day is on the previous month's page, so the test began with `pytest.skip("needs a past day in the current month")` and verified nothing.

**Now.** The missed review is read on the month page that holds its day — the Calendar route's `?year=&month=`, the previous month on the 1st and 2nd — and the review due today on the default page. From the 3rd on both are the default page, exactly as before. No assertion was removed.

**Two of its checks never depended on an overdue item, on any date.** Found while rewriting, shown before anything was changed (a Free account with no progress row at all):

| Old check | Passed because |
|---|---|
| week view: `"calendar-week-card is-overdue" in week or 'is-overdue"' in <everything after the week grid starts>` | the week legend's swatch, `calendar-swatch is-overdue"`, is on every week page |
| phone grid: `"is-overdue" in <the phone block>` | the phone legend's bar, `cal-m-legend-bar is-overdue`, is on every page |

They now read what their comments said: the missed day's own column in the week that holds it — on a Sunday or Monday that is the week before today's, which the old check did not look at — and the missed day's own cell in the phone grid; and, beside each, the review due today (a `due` card, a `due` bar, not overdue).

| File | What it shows |
|---|---|
| `date-sweep/four-dates.txt` | the test at `23c48f5` on the real clock (2026-12-02, a 2nd) and at a simulated 1st, 2nd, 16th and 31st: **passed at each, skipped at none** |
| `date-sweep/before-every-date.json` | the test as it was at `3a33d8b`, every date from 2026-12-01 to 2028-03-31: 455 passed, **32 skipped — the 1st and 2nd of each of the 16 months** |
| `date-sweep/after-every-date.json` | the same 487 dates at `23c48f5`: **487 passed, 0 skipped, 0 failed** (every weekday, every day of the month, two year ends, 29 February 2028) |
| `date-sweep/after-month-edges-at-night.json` | each month's 1st at 00:05 and 02:00 IST, 2nd at 00:05, last day at 23:50: 64 of 64 passed |
| `date-sweep/after-utc.json` | 8 moments with `TZ=UTC`, the zone CI runs in: 8 of 8 passed |
| `date-sweep/mutation-check.txt` | below |
| `date-sweep/screen9-month-ends.json`, `screen9-month-ends-utc.json` | *2026-12-04, N2:* the two desktop Calendar tests without their month-end exception — passed at the last day of each of 16 months at 10:00 and 23:50 IST, at 4 other dates, and at 4 moments under `TZ=UTC` |
| `date-sweep/screen9-exception-mutation.txt` | *2026-12-04, N2:* with a scheduled chip stripped of its class, the tests as they were still passed on a month's last day; as they are, they fail |

**Mutation check** (`tools/mutate_overdue_test.py`, which edits two files under `src/` one line at a time and writes each back; `git status` clean afterwards). Five safeguards removed in turn; the new test and the test as it was at `3a33d8b`, each on a simulated 1st and 16th:

| Removed | New, 1st | New, 16th | Old, 1st | Old, 16th |
|---|---|---|---|---|
| nothing | passed | passed | skipped | passed |
| M1 month grid: a missed review's chip is not marked overdue | **failed** | **failed** | skipped | failed |
| M2 week view: a missed review's card is `due`, never `overdue` | **failed** | **failed** | skipped | *passed* |
| M3 phone grid: a missed day's bar is `due`, never `overdue` | **failed** | **failed** | skipped | *passed* |
| M4 toolbar legend: no Overdue item | **failed** | **failed** | skipped | failed |
| M5 month grid: the review due today is marked overdue too | **failed** | **failed** | skipped | failed |

The new test catches all five on both dates. The old one caught none on the 1st, and never caught M2 or M3.

**Other date-conditional skips in the suite: none.** At `3a33d8b` the tests contain 69 `pytest.skip(` calls; 68 remain, and each depends on whether a data or corpus file is present (`learning_units.json`, the reviewed and the parsed corpus, the Bare Act PDF), on what such a file contains, or on `PLAYGROUND_PG_TEST_URL`. The other skip mechanisms — `importorskip("playwright")`, `importorskip("docling")`, and four `skipif` marks (Node, the raw and reviewed corpus) — do not read a date either.

## 2. O2 — the read-back was not the same on every run

**Cause, confirmed by stamping one store at a time.** The roster lists an account's laws by the time each was added, stored to the second, tie broken by law id (`ORDER BY created_at ASC, law_id ASC`). The tool's saves follow one another within milliseconds: usually a state's laws share one second (BNS before NDPS, by id), now and then they straddle two (NDPS before BNS, by time). Stamping the roster store's saves a second apart gives the "apart" page on its own; stamping the overlay store's alone changes nothing — checked on `plus` / `monthly`, `paused` under both models and `free` / `choices`.

**`--tick-saves`.** Every save is stamped one second after the one before it, starting from the real time when the state's database is made. Only the stamp functions of the two Playground stores are replaced (`playground/roster/repository.py::_utc_now`, `playground/repository.py::_utc_now_iso`) — both, so that what one save writes still shares one instant; every other clock stays real. Without the option nothing is replaced and the tool behaves as before.

All runs below: 2026-12-02, 09:05–09:36 IST, one machine. `readback/runs.json` has every digest, of the file and of its rows alone.

| Runs | Result |
|---|---|
| **6 × `--tick-saves`** at `23c48f5`, about 22 s each | **one result: the six `readback.json` files are byte-identical** (SHA-256 `2dbf86e2213d…`); one of them is kept in `readback/readback-tick-23c48f5/` |
| 1 × the spaced wrapper (1.1 s before each save, real clock), 181 s | **the same rows as `--tick-saves`**: 362 page rows identical, 0 changed (`readback/diff-spaced-vs-tick.json`); all 364 rows equal in every recorded field |
| 7 × real clock (the default) at `23c48f5` | **three different results**: five alike; run 4 differs in one row, `paused` / `choices` home; run 6 in one row, `expired_fixture` / `choices` home (`readback/diff-real-clock-run1-vs-run4.json`, `…run6.json`) — body hash only, no recorded field |
| 3 × real clock with the tool as it was at `3a33d8b` (one before any change; two from the untouched worktree `pg-m8rb1a`) | **one has the same rows as the five alike — the default is unchanged, row for row.** The other two are a fourth and a fifth result: two rows, `cancel_at_end` / `monthly` home and Manage laws — the difference recorded in `M8-Rb1a.md` §6.1 — and those two with `halted` / `monthly` home, three rows, made while two suite runs were loading the machine |
| 2 × `--tick-saves` on the accepted M8-Ra head `5385030` (worktree `pg-m8ra`, read with this branch's tool file; the worktree was not written to) | byte-identical to each other; **against this branch: 362 rows identical, 0 changed, 0 in one only** (`readback/diff-baseline-5385030-vs-23c48f5.json`) — row R of `M8-Rb1a.md` §6 again, in under a minute for both sides instead of six |

So with the option the result did not vary in eight runs on two checkouts, and the spaced run makes nine with the same rows; without it, ten runs gave five different results — six alike, four each different.

**The test suite does not share the problem.** Run with every stamp of the two Playground stores one second later than the last (`tools/playground_tick_plugin.py`; checked to take effect: two adds over HTTP share a stamp without it and are seconds apart with it), the whole suite gives the same 4483 passed, 164 skipped, 0 failed (`full-suite.txt`). No test depends on two saves sharing a second.

**What the variation can touch is wider than first recorded.** `M8-Rb1a.md` §6.1 describes two rows of one `monthly` state. The runs above show it in `choices` states as well, and as a single row for a gated account (paused, halted, period ended): its home still shows the cards, while its Manage laws address serves the gate page, which lists no laws. The two orders compared in full — a real-clock run whose saves all shared a second against `--tick-saves` — differ in **34 rows: the home of 22 state × model combinations and the Manage laws of 12**, 15 under `monthly` and 19 under `choices`, body hash only (`readback/diff-real-clock-vs-tick.json`). Any of them can flip in a real-clock run.

**Reading an older checkout.** The tool now takes the checkout it reads — the units file, and the commit it records — from where the application was imported, not from where the tool file lies. Run from its own checkout, as documented, that is the same directory as before. Run from another checkout's directory it reads that checkout and records that checkout's commit:

    cd <older checkout> && PYTHONPATH=.:src <python> <this checkout>/docs/design/proto-comparison-2026-10-19/m8/tools/readback_m8.py --out <dir> --tick-saves

## 3. Found, not changed

| # | What | Why it is left |
|---|---|---|
| N1 | **A read-back is tied to the day it is made, and to the half of the day.** The pages carry dates, and the tool takes its "today" from the UTC date while the application's Playground day is the Asia/Kolkata date. Between 00:00 and 05:30 IST the two differ: the seeded section is then learned two days ago instead of yesterday, and the billing periods end a day earlier. The spaced read-backs committed for Rb-1a were both made in that window (`captured_on` 2026-12-01; committed at 02:44 IST on the 2nd); against a run of the same source at 09:17 IST the same day, **96 of 362 rows differ in body** — billing 18, Calendar 22, Devices 26, Today 22, home 4, Profile 4 — and no recorded field does (`readback/diff-committed-spaced-d4fc43b-vs-today.json`). The Manage laws rows are all identical. **The time of day accounts for all of it:** read again with the Python clock shifted to 01:30 IST on the 2nd (`fakedate_plugin`), `--tick-saves` at this branch gives **362 rows identical, 0 changed** against the committed spaced candidate (`readback/diff-committed-spaced-d4fc43b-vs-clock-at-0130.json`); shifted to 09:20 IST it gives 362 identical against the 09:17 run | Not a difference between two runs made together, so the Rb-1a comparison stands: its baseline and candidate were read in one sitting. **Read both sides of a comparison in one sitting, not across 00:00 or 05:30 IST** — or shift the clock to the moment the older side was read, as above. Seeding from the Playground's own day would remove the 05:30 edge and changes what the tool seeds; not done. ***2026-12-04: done — `--as-of` and dates in the application's zone, `readback-clock/README.md`*** |
| N2 | `tests/test_halted_calendar_screen9.py` and `tests/test_expired_calendar_screen9.py`, `…canonical_month_uses_live_state`: `assert any("is-scheduled" in cls for cls in kinds) or scheduled.month != day.month`. On a month's last day the second half makes the first unnecessary, although since the correction of 2026-11-28 the next month's chips are read and the chip's link is checked | Not a skip, and outside the two problems asked for. **Tried without committing:** with the `or …` removed, both tests pass at five month ends (2026-12-31, 2027-01-31, 2027-02-28, 2027-04-30, 2028-02-29) and at three other dates. The chip's link is already checked on that day; what is not is its class. ***2026-12-04: removed in `7c98dcc`; both tests pass at 16 month ends*** |
| N3 | Three Playwright-gated capture tests guard three assertions with `if other_iso != today` | They do not run here (Playwright is not installed); not assessed |
| N4 | The application's ordering of two laws with one stored add-time | See `M8-Rb1a.md` §6.2: not changed, by instruction; an opinion is given there |

## 4. Commands

All from the checkout; `<python>` is the repository's Python 3.12 virtualenv interpreter.

    T=tests/test_calendar_family.py::test_f11_overdue_legend_matches_the_month_grid
    TOOLS=docs/design/proto-comparison-2026-10-19/m8/tools

    # the full local suite (M8-Rb1a.md §6.2, row L2)
    PYTHONPATH=src <python> -m pytest -m "not integration" -q -rs -p no:cacheprovider

    # the test at one simulated date (date-sweep/four-dates.txt)
    FAKE_NOW=2027-01-01T10:00:00+05:30 PYTHONPATH=src:$TOOLS <python> -m pytest -p fakedate_plugin -rA -p no:cacheprovider $T

    # the sweeps; "before" is the first of these run from a worktree of 3a33d8b with this checkout's sweep_test_dates.py
    PYTHONPATH=src <python> $TOOLS/sweep_test_dates.py --from 2026-12-01 --to 2028-03-31 --jobs 8 --out <file> $T
    PYTHONPATH=src <python> $TOOLS/sweep_test_dates.py --dates <moments, comma-separated> --jobs 8 --out <file> $T
    PYTHONPATH=src <python> $TOOLS/sweep_test_dates.py --dates <moments, comma-separated> --tz UTC --out <file> $T

    # the mutation check (edits src/ while it runs and writes it back: run nothing else beside it)
    PYTHONPATH=src <python> docs/design/proto-comparison-2026-10-19/m8rb1a/determinism/tools/mutate_overdue_test.py

    # the read-backs, and their comparison
    PYTHONPATH=.:src <python> $TOOLS/readback_m8.py --out <dir> --tick-saves
    PYTHONPATH=.:src <python> $TOOLS/readback_m8.py --out <dir>
    PYTHONPATH=.:src <python> docs/design/proto-comparison-2026-10-19/m8rb1a/tools/readback_spaced.py --out <dir>
    (cd <worktree of 5385030> && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src <python> <this checkout>/$TOOLS/readback_m8.py --out <dir> --tick-saves)
    <python> $TOOLS/diff_readback_m8.py <baseline dir>/readback.json <candidate dir>/readback.json --out <dir>
    shasum -a 256 <dir>/readback.json

    # a read-back as at another moment (N1)
    FAKE_NOW=2026-12-02T01:30:00+05:30 PYTHONPATH=.:src:$TOOLS <python> -c "import fakedate_plugin, runpy, sys; sys.argv = ['readback_m8.py', '--out', '<dir>', '--tick-saves']; runpy.run_path('$TOOLS/readback_m8.py', run_name='__main__')"
