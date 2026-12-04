"""The M8 read-back with every save at least a second apart.

`m8/tools/readback_m8.py` seeds each state through the application's own save
points, as fast as the test client goes. Two of the pages it reads — the
Playground home and Manage laws — list an account's laws in an order that
depends on whether two laws were added within the same second (the stored time
has one-second resolution). The tool's saves usually fall inside one second
and sometimes straddle two, so some full runs (two of the seven made on
2026-12-02) show one state's two pages with their law cards in the other order. The body hash changes; no
recorded field does. This is so on the accepted M8-Ra head `5385030` exactly as
on any later commit (see the README beside this file).

A person cannot add two laws within one second, so the order with the saves
apart is the one real accounts have. This wrapper pauses before each save and
then runs the unmodified tool, which removes that source of variation: the two
spaced read-backs taken on 2026-12-02, one per checkout, agree on all 362 rows.

Run it from the checkout to be read, so that it loads that checkout's own tool
and application code:

    PYTHONPATH=.:src .venv/bin/python <path to this file> --out <dir>

Since 2026-12-02 the tool has this built in: `readback_m8.py --tick-saves`
stamps every save one second after the one before, gives the same rows as
this wrapper and takes about 25 seconds instead of three minutes. Use that for
new comparisons. This wrapper is kept because the Rb-1a read-backs beside it
were made with it, and it still reads a checkout whose tool has no such option.
"""
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

PAUSE_SECONDS = 1.1

tool = Path("docs/design/proto-comparison-2026-10-19/m8/tools/readback_m8.py").resolve()
spec = importlib.util.spec_from_file_location("readback_m8", tool)
readback = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(readback)

_post = readback.post


def _spaced_post(client, path, data):
    time.sleep(PAUSE_SECONDS)
    return _post(client, path, data)


readback.post = _spaced_post

if __name__ == "__main__":
    sys.exit(readback.main())
