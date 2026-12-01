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
            background = BackgroundTask(
                reclaim_quietly, processor, limit=OPPORTUNISTIC_RECLAIM_LIMIT
            )
        return JSONResponse(body, status_code=result.status_code, background=background)

    return router
