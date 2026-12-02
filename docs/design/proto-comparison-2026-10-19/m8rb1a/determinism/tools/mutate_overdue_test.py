"""Which version of the Calendar's Overdue test notices a broken Calendar?

Five safeguards are removed from the Calendar one at a time — each a one-line
change to the template or the view — and two versions of
`test_f11_overdue_legend_matches_the_month_grid` are run against each, on a
simulated 1st of a month and on a simulated 16th:

  new   the test in this checkout
  old   the test exactly as it was at `3a33d8b`, copied out of git into a
        temporary file

    PYTHONPATH=src .venv/bin/python <this file>

THIS EDITS FILES UNDER `src/` WHILE IT RUNS. Each file is written back,
byte for byte, as soon as its runs are over, also when a run fails; the script
refuses to start unless `src/` is unchanged, and says at the end whether it
still is. Do not run anything else in this checkout at the same time. If it is
killed half-way, `git checkout -- src` puts the file back.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = "docs/design/proto-comparison-2026-10-19/m8/tools"
TEMPLATE = Path("src/constitution_memorizer/web/templates/calendar.html")
VIEW = Path("src/constitution_memorizer/web/calendar_view.py")
TEST = "test_f11_overdue_legend_matches_the_month_grid"
NEW = f"tests/test_calendar_family.py::{TEST}"
OLD_COMMIT = "3a33d8b"
CHIP = ("""          class="calendar-chip is-{{ chip.kind | replace('_', '-') }}{% if chip.kind == 'due' and day.is_past %} is-overdue{% endif %}"
          href="/learn/{{ chip.unit_id }}\"""")
MUTATIONS = [
    ("M1 month grid: a missed review's chip is not marked overdue", TEMPLATE, CHIP,
     CHIP.replace("{% if chip.kind == 'due' and day.is_past %} is-overdue{% endif %}", "")),
    ("M2 week view: a missed review's card is 'due', never 'overdue'", VIEW,
     '            state = "overdue" if day.is_past else "due"', '            state = "due"'),
    ("M3 phone grid: a missed day's bar is 'due', never 'overdue'", VIEW,
     '            return "overdue" if self.is_past else "due"', '            return "due"'),
    ("M4 toolbar legend: no Overdue item", TEMPLATE,
     """      <span class="calendar-legend-item"><span class="calendar-swatch is-overdue" aria-hidden="true"></span>Overdue</span>
      {% if calendar.has_review_capacity %}""", "      {% if calendar.has_review_capacity %}"),
    ("M5 month grid: the review due today is marked overdue too", TEMPLATE, CHIP,
     CHIP.replace("chip.kind == 'due' and day.is_past", "chip.kind == 'due'")),
]
DATES = [("1st", "2027-01-01T10:00:00+05:30"), ("16th", "2027-01-16T10:00:00+05:30")]


def src_status() -> str:
    return subprocess.run(["git", "status", "--short", "--", "src"], capture_output=True, text=True, check=True).stdout.strip()


def old_test_file(folder: Path) -> str:
    module = subprocess.run(["git", "show", f"{OLD_COMMIT}:tests/test_calendar_family.py"], capture_output=True, text=True, check=True).stdout
    body = module.split(f"def {TEST}", 1)[1].split("\n\n\n", 1)[0]
    path = folder / "test_old_f11.py"
    path.write_text(
        f'"""The test exactly as it was at {OLD_COMMIT}."""\n'
        "import re\nfrom datetime import date, timedelta\nfrom pathlib import Path\n\nimport pytest\n\n"
        "from tests.test_account_family import USER, _client\nfrom tests.test_calendar_family import ROOT, _main\n\n\n"
        f"def test_old_f11{body}\n", encoding="utf-8")
    return str(path)


def outcome(test: str, fake_now: str) -> str:
    env = dict(os.environ, FAKE_NOW=fake_now, PYTHONPATH=f"src:.:{TOOLS}", PYTHONDONTWRITEBYTECODE="1")
    out = subprocess.run([sys.executable, "-m", "pytest", "-p", "fakedate_plugin", "-q", "-p", "no:cacheprovider", test],
                         env=env, capture_output=True, text=True).stdout.strip().splitlines()
    last = out[-1] if out else "?"
    return "FAILED" if " failed" in last else "skipped" if " skipped" in last else "passed" if " passed" in last else last[:40]


def main() -> int:
    if src_status():
        print("src/ has uncommitted changes; not starting")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        runs = [(f"{name} test, {day}", test, moment) for name, test in (("new", NEW), ("old", old_test_file(Path(tmp))))
                for day, moment in DATES]
        print(f"{'':62}" + "".join(f"{label:>16}" for label, _t, _m in runs))
        print(f"{'nothing removed':62}" + "".join(f"{outcome(t, m):>16}" for _l, t, m in runs), flush=True)
        for label, path, old, new in MUTATIONS:
            original = path.read_bytes()
            text = original.decode("utf-8")
            assert text.count(old) == 1, (label, text.count(old))
            try:
                path.write_text(text.replace(old, new), encoding="utf-8")
                print(f"{label:62}" + "".join(f"{outcome(t, m):>16}" for _l, t, m in runs), flush=True)
            finally:
                path.write_bytes(original)
            assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(original).digest()
    print("every file written back; git status of src/:", src_status() or "clean")
    return 0 if not src_status() else 1


if __name__ == "__main__":
    sys.exit(main())
