"""Is "a claimer holds the attempt its own statement wrote" pinned by tests,
in both stores?

Ten changes are made in turn to the two event stores. Eight put a second read
of the row back where a claim, or the statement after it, hands its result to
the caller; two make ``fill_references`` hand back the identifiers a delivery
brought instead of the row's. The Rb-1a tests are run against each: the SQLite
module always, the Postgres module when ``PLAYGROUND_PG_TEST_URL`` names a
disposable local Postgres.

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
PG_URL = os.environ.get("PLAYGROUND_PG_TEST_URL", "").strip()

_SQLITE_ROW_NOW = (
    "        return webhook_event_from_mapping(\n"
    '            self.conn.execute(_SELECT + " WHERE id = ?", (%s,)).fetchone()\n'
    "        )\n"
)
_POSTGRES_ROW_NOW = (
    'self._one("SELECT " + self._columns() + " FROM subscription_webhook_event WHERE id = %%s", (%s,))'
)

MUTATIONS = [
    ("K1 SQLite first reservation: the row is read back after the insert", SQLITE,
     "        # The row as the insert wrote it, not as it is by now.\n"
     "        return webhook_event_from_mapping(inserted[0]), True\n",
     "        return self.get_event_by_provider_event_id(provider_event_id, provider=provider), True\n"),
    ("K2 SQLite retry of a failed event: the row is read back after the claim", SQLITE,
     "        return webhook_event_from_mapping(claimed[0])\n\n    def mark_event_status(\n",
     "        return self.get_event_by_provider_event_id(provider_event_id, provider=provider)\n\n"
     "    def mark_event_status(\n"),
    ("K3 SQLite takeover: the row is read back after the claim", SQLITE,
     "                _dt_iso(stale_before),\n            ),\n        ).fetchall()\n        self.conn.commit()\n"
     "        if len(claimed) != 1:\n            return None\n        return webhook_event_from_mapping(claimed[0])\n",
     "                _dt_iso(stale_before),\n            ),\n        ).fetchall()\n        self.conn.commit()\n"
     "        if len(claimed) != 1:\n            return None\n" + _SQLITE_ROW_NOW % "event_id"),
    ("K4 SQLite fill_references: gives back the row as it is by then", SQLITE,
     "        return replace(\n            event,\n"
     '            provider_payment_id=kept[0]["provider_payment_id"],\n'
     '            provider_dispute_id=kept[0]["provider_dispute_id"],\n        )\n',
     _SQLITE_ROW_NOW % "event.id"),
    ("K5 SQLite fill_references: gives back the identifiers the delivery brought, not the row's", SQLITE,
     '            provider_payment_id=kept[0]["provider_payment_id"],\n'
     '            provider_dispute_id=kept[0]["provider_dispute_id"],\n',
     "            provider_payment_id=provider_payment_id or event.provider_payment_id,\n"
     "            provider_dispute_id=provider_dispute_id or event.provider_dispute_id,\n"),
    ("K6 Postgres first reservation: the row is read back after the insert", POSTGRES,
     "        assert row is not None\n        return webhook_event_from_mapping(row), True\n",
     "        assert row is not None\n        return " + _POSTGRES_ROW_NOW % "row_id" + ", True\n"),
    ("K7 Postgres retry of a failed event: the row is read back after the claim", POSTGRES,
     "        if row is None:\n            return None\n        return webhook_event_from_mapping(row)\n\n"
     "    def mark_event_status(\n",
     "        if row is None:\n            return None\n        return " + _POSTGRES_ROW_NOW % 'row["id"]' + "\n\n"
     "    def mark_event_status(\n"),
    ("K8 Postgres takeover: the row is read back after the claim", POSTGRES,
     "        return self.fill_references(\n            webhook_event_from_mapping(row),\n",
     "        return self.fill_references(\n            " + _POSTGRES_ROW_NOW % "event_id" + ",\n"),
    ("K9 Postgres fill_references: gives back the row as it is by then", POSTGRES,
     "        return replace(\n            event,\n"
     '            provider_payment_id=row["provider_payment_id"],\n'
     '            provider_dispute_id=row["provider_dispute_id"],\n        )\n',
     "        return " + _POSTGRES_ROW_NOW % "event.id" + "\n"),
    ("K10 Postgres fill_references: gives back the identifiers the delivery brought, not the row's", POSTGRES,
     '            provider_payment_id=row["provider_payment_id"],\n'
     '            provider_dispute_id=row["provider_dispute_id"],\n',
     "            provider_payment_id=provider_payment_id or event.provider_payment_id,\n"
     "            provider_dispute_id=provider_dispute_id or event.provider_dispute_id,\n"),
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
