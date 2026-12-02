"""Run chosen tests once per simulated date and say where they did not pass.

One pytest process per date, each with `fakedate_plugin` (beside this file)
shifting the Python clock to that date. A skip counts against a date just as a
failure does: a test that skips itself on some dates is not verifying anything
on them (found 2026-12-02: the Calendar's Overdue check skipped on the 1st and
2nd of every month, which a sweep that looks only for failures cannot see).

    PYTHONPATH=src .venv/bin/python …/m8/tools/sweep_test_dates.py \\
        --from 2026-12-01 --to 2028-03-31 --out <file.json> <test id> [<test id> …]

    --at     time of day and offset for every date (default 10:00:00+05:30)
    --dates  comma-separated ISO date-times instead of --from/--to
    --tz     run the tests with this TZ (e.g. UTC, as on CI); default: the machine's zone
    --jobs   processes at a time (default 6)

What the plugin does not shift, this does not cover: the database's own clock
and `time.monotonic`. See `fakedate_plugin.py`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
COUNT_RE = re.compile(r"(\d+) (passed|skipped|failed|errors?|xfailed|xpassed)\b")


def run_at(fake_now: str, tests: list[str], tz: str | None) -> dict:
    env = dict(os.environ, FAKE_NOW=fake_now, PYTHONPATH=os.pathsep.join(filter(None, [str(TOOLS), os.environ.get("PYTHONPATH", "")])))
    if tz:
        env["TZ"] = tz
    proc = subprocess.run([sys.executable, "-m", "pytest", "-p", "fakedate_plugin", "-rA", "-p", "no:cacheprovider", *tests],
                          env=env, capture_output=True, text=True)
    out = proc.stdout
    summary = out.strip().splitlines()[-1] if out.strip() else proc.stderr.strip()[-200:]
    counts = {kind.rstrip("s") if kind.startswith("error") else kind: int(n) for n, kind in COUNT_RE.findall(summary)}
    seen = re.search(r"date\.today\(\) = (\S+?)\)", out)
    today = seen.group(1) if seen else ""
    return {
        "fake_now": fake_now,
        "date_today_in_tests": today,
        "weekday": date.fromisoformat(today).strftime("%a") if today else "",
        "passed": counts.get("passed", 0), "skipped": counts.get("skipped", 0),
        "failed": counts.get("failed", 0), "errors": counts.get("error", 0),
        "exit": proc.returncode,
        "not_passed": [line for line in out.splitlines() if line.startswith(("SKIPPED", "FAILED", "ERROR"))],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tests", nargs="+")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--at", default="10:00:00+05:30")
    ap.add_argument("--dates", default="")
    ap.add_argument("--tz", default="")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    if args.dates:
        moments = [d.strip() for d in args.dates.split(",") if d.strip()]
    else:
        day, last = date.fromisoformat(args.start), date.fromisoformat(args.end)
        moments = []
        while day <= last:
            moments.append(f"{day.isoformat()}T{args.at}")
            day += timedelta(days=1)
    for moment in moments:
        datetime.fromisoformat(moment)  # a malformed date-time stops the sweep before it starts
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda m: run_at(m, args.tests, args.tz or None), moments))
    clean = [r for r in results if r["exit"] == 0 and r["passed"] > 0 and not (r["skipped"] or r["failed"] or r["errors"])]
    other = [r for r in results if r not in clean]
    report = {"tests": args.tests, "tz": args.tz or "machine",
              "moments": moments if args.dates else {"from": args.start, "to": args.end, "at": args.at},
              "count": len(results), "all_passed": len(clean),
              "skipped_at": [r["fake_now"] for r in results if r["skipped"]],
              "failed_at": [r["fake_now"] for r in results if r["failed"] or r["errors"] or (r["exit"] != 0 and not r["skipped"])],
              "weekdays_seen": sorted({r["weekday"] for r in results}),
              "days_of_month_seen": sorted({int(r["date_today_in_tests"][8:10]) for r in results if r["date_today_in_tests"]}),
              "dates_seen_in_tests": [r["date_today_in_tests"] for r in results] if args.dates else "one per moment",
              "not_all_passed": other}  # full detail only where something did not pass
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, indent=1) + "\n")
    print(f"{len(results)} simulated moments: every test passed at {len(clean)}; skipped at {len(report['skipped_at'])}; "
          f"failed at {len(report['failed_at'])}")
    for r in other:
        print(f"  {r['fake_now']} ({r['weekday']}): {r['passed']} passed, {r['skipped']} skipped, {r['failed']} failed, {r['errors']} errors"
              + "".join(f"\n      {line[:150]}" for line in r["not_passed"]))
    return 0 if not other else 1


if __name__ == "__main__":
    sys.exit(main())
