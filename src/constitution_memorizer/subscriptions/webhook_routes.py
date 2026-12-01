"""Machine Razorpay subscription webhook. No session, no CSRF, no app.py logic."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask

from constitution_memorizer.subscriptions.reclaim import (
    OPPORTUNISTIC_RECLAIM_LIMIT,
    reclaim_quietly,
)

# M8-Rb plan R14, trigger 3: after any delivery has been answered, a small
# bounded reclaim of events abandoned mid-handling. It runs after the response,
# so it never delays the acknowledgement the provider is waiting for.
#
# Where it runs depends on the store. Hosted (a Postgres pool): on a worker
# thread, so a slow provider cannot hold up other requests — every repository
# call there takes its own pooled connection. Local SQLite: on the event loop,
# like every other handler, because that store is ONE connection shared by the
# whole process and must never be used from two threads at once.


async def _reclaim_on_event_loop(processor: object, limit: int) -> None:
    reclaim_quietly(processor, limit=limit)


def create_webhook_router() -> APIRouter:
    router = APIRouter()

    @router.post("/api/billing/subscriptions/webhook/razorpay")
    async def razorpay_subscription_webhook(request: Request) -> JSONResponse:
        raw_body = await request.body()
        signature = request.headers.get("X-Razorpay-Signature") or ""
        event_id = request.headers.get("X-Razorpay-Event-Id") or ""
        processor = getattr(request.app.state, "webhook_processor", None)
        if processor is None:
            return JSONResponse({"ok": False, "error": "unavailable"}, status_code=503)
        result = processor.process_delivery(raw_body, signature, event_id)
        body: dict[str, object] = {"ok": result.status_code < 300}
        if result.error:
            body["error"] = result.error
        background = None
        if result.error not in {"invalid_signature", "config"}:
            # Only a delivery that proved it came from the provider triggers work.
            if getattr(request.app.state, "db_pool", None) is not None:
                background = BackgroundTask(
                    reclaim_quietly, processor, limit=OPPORTUNISTIC_RECLAIM_LIMIT
                )
            else:
                background = BackgroundTask(
                    _reclaim_on_event_loop, processor, OPPORTUNISTIC_RECLAIM_LIMIT
                )
        return JSONResponse(body, status_code=result.status_code, background=background)

    return router
