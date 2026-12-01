"""Reclaim of provider events abandoned mid-handling (M8-Rb plan R14).

``WebhookProcessor.reclaim_abandoned`` does the work. This module holds what
its three triggers share. None of them is a redelivery of the event:

1. the command ``scripts/reclaim_webhook_events.py``, for a scheduled job or an
   operator — the application has no scheduler of its own, so scheduling it is
   a deployment step;
2. one pass when the hosted application starts (``web/app.py``);
3. a small pass after any provider delivery has been answered
   (``webhook_routes.py``).

All three are safe to run at once, from any number of processes.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

STARTUP_RECLAIM_LIMIT = 20
OPPORTUNISTIC_RECLAIM_LIMIT = 2
COMMAND_RECLAIM_LIMIT = 50


def reclaim_quietly(processor: Any, *, limit: int) -> Any:
    """Run a reclaim pass; a failure is logged and never propagates.

    Returns the pass's summary, or ``None`` if it could not run."""

    reclaim = getattr(processor, "reclaim_abandoned", None)
    if reclaim is None:
        return None
    try:
        return reclaim(limit=limit)
    except Exception:  # noqa: BLE001 — best effort; the next trigger retries
        logger.exception("subscription webhook reclaim pass failed")
        return None


def reclaim_for_app(app: Any, *, limit: int = COMMAND_RECLAIM_LIMIT) -> Any:
    """One reclaim pass with the application's own wiring. Raises
    ``RuntimeError`` when the application has no webhook processor (billing is
    not configured), so that a scheduled job fails visibly instead of doing
    nothing in silence."""

    processor = getattr(app.state, "webhook_processor", None)
    if processor is None:
        raise RuntimeError("webhook processor is not configured")
    return processor.reclaim_abandoned(limit=limit)
