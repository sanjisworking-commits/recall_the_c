"""Redo provider events that a handler began and did not finish.

M8-Rb plan R14, trigger 1. A provider event is claimed before it is handled;
if the process dies mid-way the row stays ``processing``. This command takes
such events up again once their claim has run out (five minutes), working from
the identifiers each row kept. It needs no redelivery from the provider.

    .venv/bin/python scripts/reclaim_webhook_events.py
    .venv/bin/python scripts/reclaim_webhook_events.py --limit 20

It reads the same environment as the application (DATABASE_URL, the provider
keys) and uses the application's own wiring. It is safe to run on a schedule,
from several places at once and while the application is serving: an abandoned
event goes to exactly one claimant.

Its report is one line of counts — no ids, no e-mail addresses, no payment
details. (The application prints its own start-up lines before it.)
Exit status: 0 when the pass ran, 2 when billing is not configured.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main(argv: list[str] | None = None) -> int:
    from constitution_memorizer.asgi import create_hosted_app
    from constitution_memorizer.subscriptions.reclaim import (
        COMMAND_RECLAIM_LIMIT,
        reclaim_for_app,
    )

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=COMMAND_RECLAIM_LIMIT)
    args = parser.parse_args(argv)

    app = create_hosted_app()
    pool = getattr(app.state, "db_pool", None)
    try:
        if pool is not None:
            pool.open(wait=True, timeout=30)
        try:
            summary = reclaim_for_app(app, limit=args.limit)
        except RuntimeError as exc:
            print(f"not run: {exc}", file=sys.stderr)
            return 2
    finally:
        if pool is not None:
            pool.close()
    print(
        f"examined={summary.examined} completed={summary.completed} "
        f"problem={summary.problem} deferred={summary.deferred} lost={summary.lost}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
