"""pytest plugin: every stamp the two Playground stores take from the clock is
one second later than the last.

    PYTHONPATH=src:docs/design/proto-comparison-2026-10-19/m8rb1a/determinism/tools \
    .venv/bin/python -m pytest -p playground_tick_plugin -m "not integration" -q -rf -p no:cacheprovider

A test that passes normally and fails here depends on two saves sharing one
second: it would fail whenever they straddle a second boundary, as the page
read-back did (`m8/tools/readback_m8.py`, `SaveClock`). An explicit `now`
passed by a test is left as it is. The same idea as `m8/tools/tickstamp_plugin.py`,
for the roster and overlay stores instead of the progress repository.
"""
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture(autouse=True)
def _ticking_playground_stamps(monkeypatch):
    from constitution_memorizer.playground import repository as overlay_store
    from constitution_memorizer.playground.roster import repository as roster_store

    real = roster_store._utc_now
    state = {"at": datetime.now(timezone.utc).replace(microsecond=0)}

    def tick():
        state["at"] += timedelta(seconds=1)
        return state["at"]

    monkeypatch.setattr(roster_store, "_utc_now", lambda now=None: real(now if now is not None else tick()))
    monkeypatch.setattr(overlay_store, "_utc_now_iso", lambda: tick().isoformat())
