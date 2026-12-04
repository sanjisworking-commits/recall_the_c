"""Is the lease recheck in the takeover pinned by tests, in both stores?

Six one-line changes are made in turn to the event stores and the reclaim
pass — each removes or defeats the recheck somewhere — and the Rb-1a tests are
run against each: the SQLite module always, the Postgres module when
``PLAYGROUND_PG_TEST_URL`` names a disposable local Postgres.

    PLAYGROUND_PG_TEST_URL=postgresql://postgres@127.0.0.1:54329/pgb1 \\
    PYTHONPATH=src .venv/bin/python <this file>

THIS EDITS FILES UNDER `src/` WHILE IT RUNS. Each file is written back, byte
for byte, as soon as its runs are over, also when a run fails; the script
refuses to start unless `src/` is unchanged, and says at the end whether it
still is. Do not run anything else in this checkout at the same time. If it is
killed half-way, `git checkout -- src` puts the file back.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

SQLITE = Path("src/constitution_memorizer/subscriptions/webhook_repository.py")
POSTGRES = Path("src/constitution_memorizer/subscriptions/webhook_postgres.py")
PROCESSOR = Path("src/constitution_memorizer/subscriptions/webhooks.py")
PG_URL = os.environ.get("PLAYGROUND_PG_TEST_URL", "").strip()

MUTATIONS = [
    ("L1 SQLite takeover: no lease condition", SQLITE,
     "              AND julianday(updated_at) <= julianday(?)\n", "              AND ? IS NOT NULL\n"),
    ("L2 SQLite takeover: the lease compared as text, not as a time", SQLITE,
     "              AND julianday(updated_at) <= julianday(?)\n", "              AND updated_at <= ?\n"),
    ("L3 Postgres takeover: no lease condition", POSTGRES,
     '"AND attempt_count = %s AND updated_at <= %s RETURNING "', '"AND attempt_count = %s AND %s IS NOT NULL RETURNING "'),
    ("L4 reclaim pass: the takeover is given 'now', not the scan's limit", PROCESSOR,
     "                stale_before=stale_before,\n            )\n            if claimed is None:",
     "                stale_before=self._now(),\n            )\n            if claimed is None:"),
    ("L5 SQLite redelivery: the takeover is given 'now', not the limit it read by", SQLITE,
     "                    stale_before=stale_before,\n", "                    stale_before=_utc_now(),\n"),
    ("L6 Postgres redelivery: the takeover is given 'now', not the limit it read by", POSTGRES,
     "                    stale_before=stale_before,\n", "                    stale_before=_utc_now(),\n"),
]


def src_status() -> str:
    return subprocess.run(["git", "status", "--short", "--", "src"], capture_output=True, text=True, check=True).stdout.strip()


def failing(module: str, *, integration: bool) -> str:
    env = dict(os.environ, PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
    args = [sys.executable, "-m", "pytest", "-q", "-rf", "-p", "no:cacheprovider", module]
    if integration:
        if not PG_URL:
            return "not run (no PLAYGROUND_PG_TEST_URL)"
        args[3:3] = ["-m", "integration"]
    out = subprocess.run(args, env=env, capture_output=True, text=True).stdout
    names = sorted({re.sub(r"^FAILED [^:]+::", "", line).split(" - ")[0] for line in out.splitlines() if line.startswith("FAILED ")})
    summary = out.strip().splitlines()[-1] if out.strip() else "?"
    passed = re.search(r"(\d+) passed", summary)
    if not names:
        return f"none failed ({passed.group(1) if passed else '?'} passed)"
    return f"{len(names)} failed: " + ", ".join(names)


def run_both(label: str) -> None:
    print(label)
    print("    SQLite   tests/test_billing_safety_rb1a.py:", failing("tests/test_billing_safety_rb1a.py", integration=False))
    print("    Postgres tests/test_subscription_billing_postgres.py:",
          failing("tests/test_subscription_billing_postgres.py", integration=True), flush=True)


def main() -> int:
    if src_status():
        print("src/ has uncommitted changes; not starting")
        return 2
    run_both("nothing changed")
    for label, path, old, new in MUTATIONS:
        original = path.read_bytes()
        text = original.decode("utf-8")
        assert text.count(old) == 1, (label, text.count(old))
        try:
            path.write_text(text.replace(old, new), encoding="utf-8")
            run_both(label)
        finally:
            path.write_bytes(original)
        assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(original).digest()
    print("every file written back; git status of src/:", src_status() or "clean")
    return 0 if not src_status() else 1


if __name__ == "__main__":
    sys.exit(main())
