"""Razorpay subscription webhook processor. Notification in; provider GET is truth.

Does not authorize Playground access. Refunds and disputes reuse this endpoint.

Rb-1a (plan R14): handling an event is a claim on its row with a lease. A
handler that dies leaves the row ``processing``; once the lease has run out the
event is abandoned work and ``reclaim_abandoned`` redoes it from the
identifiers the row kept — no further delivery is needed. One compare-and-set
decides which worker takes an abandoned event, and every outcome is written
only while the writer still holds the claim.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from constitution_memorizer.subscriptions.repository import (
    ReconciliationBusy,
    serialize_subscription,
)
from constitution_memorizer.subscriptions.charge_sync import (
    ChargeRecorder,
    payload_entity,
    safe_id,
)
from constitution_memorizer.subscriptions.errors import (
    SubscriptionConfigError,
    SubscriptionProviderError,
    WebhookClaimLost,
    WebhookSignatureError,
)
from constitution_memorizer.subscriptions.models import ACK_WEBHOOK_STATUSES
from constitution_memorizer.subscriptions.webhook_signature import (
    WebhookSecrets,
    verify_webhook_signature,
)

logger = logging.getLogger(__name__)

SUPPORTED_SUBSCRIPTION_EVENTS = frozenset(
    {
        "subscription.authenticated",
        "subscription.activated",
        "subscription.charged",
        "subscription.completed",
        "subscription.updated",
        "subscription.pending",
        "subscription.halted",
        "subscription.paused",
        "subscription.resumed",
        "subscription.cancelled",
    }
)
SUPPORTED_REFUND_EVENTS = frozenset(
    {
        "refund.created",
        "refund.processed",
        "refund.failed",
    }
)
SUPPORTED_DISPUTE_EVENTS = frozenset(
    {
        "payment.dispute.created",
        "payment.dispute.won",
        "payment.dispute.lost",
    }
)
SUPPORTED_PAYMENT_EVENTS = SUPPORTED_REFUND_EVENTS | SUPPORTED_DISPUTE_EVENTS

# R14. How long a claim on an event is valid. A handler's own work is bounded
# well below this: the per-subscription lock waits at most ten seconds and each
# provider request has its own timeout.
EVENT_CLAIM_LEASE = timedelta(minutes=5)
# Claims an event may be given in all (the first delivery included) before a
# reclaim stops retrying it and leaves it as a problem event for support.
EVENT_MAX_ATTEMPTS = 5
RECLAIM_BATCH_LIMIT = 20
# An event's work could not be redone because the row kept no payment or
# dispute identifier (it was reserved before the columns existed).
ERROR_NO_REPLAY_REFERENCE = "replay_no_reference"
ERROR_ABANDONED = "abandoned"
_DONE_STATUSES = frozenset({"processed", "ignored", "unmatched"})


class _RetryOnReplay(Exception):
    """A reclaimed event could not be completed for a reason that may pass
    (the provider could not be reached, a write failed). On the live path the
    same reason marks the event ``failed`` and answers 503, and the provider
    delivers again. A reclaim has no delivery to rely on, so it keeps its claim
    and a later pass tries again, up to ``EVENT_MAX_ATTEMPTS``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class WebhookDeliveryResult:
    status_code: int
    error: str | None = None
    processing_status: str | None = None
    used_secret_slot: str | None = None
    owned: bool = False


@dataclass(frozen=True)
class ReclaimSummary:
    """What one reclaim pass did. Counts only."""

    examined: int = 0
    completed: int = 0  # reached processed / ignored / unmatched
    problem: int = 0  # left as a problem event (failed), visible to support
    deferred: int = 0  # claim kept for a later pass (the subscription was busy)
    lost: int = 0  # another worker held or took the claim


class WebhookProcessor:
    def __init__(
        self,
        *,
        events: Any,
        subscriptions: Any,
        service: Any,
        secrets: WebhookSecrets,
        charges: Any = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._now = clock or _utc_now
        self._events = events
        self._subscriptions = subscriptions
        self._service = service
        self._secrets = secrets
        self._charges = charges
        self._recorder = (
            ChargeRecorder(charges, subscriptions, service)
            if charges is not None
            else None
        )

    def process_delivery(
        self,
        raw_body: bytes,
        signature: str,
        event_id: str,
    ) -> WebhookDeliveryResult:
        try:
            used_slot = verify_webhook_signature(raw_body, signature, self._secrets)
        except SubscriptionConfigError:
            logger.warning("subscription webhook rejected: webhook secret is not configured")
            return WebhookDeliveryResult(503, error="config")
        except WebhookSignatureError:
            logger.warning("subscription webhook rejected: invalid signature")
            return WebhookDeliveryResult(400, error="invalid_signature")

        provider_event_id = str(event_id or "").strip()
        if not provider_event_id:
            logger.warning(
                "subscription webhook rejected: missing event id used_secret_slot=%s",
                used_slot,
            )
            return WebhookDeliveryResult(
                400, error="missing_event_id", used_secret_slot=used_slot
            )

        payload = _parse_json_object(raw_body)
        if payload is None:
            logger.warning(
                "subscription webhook rejected: invalid json provider_event_id=%s used_secret_slot=%s",
                provider_event_id,
                used_slot,
            )
            return WebhookDeliveryResult(
                400, error="invalid_json", used_secret_slot=used_slot
            )

        event_name = str(payload.get("event") or "").strip() or "unknown"
        provider_sub_id = _provider_subscription_id(payload)
        digest = hashlib.sha256(raw_body).hexdigest()
        payment_ref, dispute_ref = _replay_references(event_name, payload)
        event, owned = self._events.reserve_event(
            provider_event_id=provider_event_id,
            event_name=event_name,
            payload_sha256=digest,
            provider_subscription_id=provider_sub_id,
            event_created_at=_event_created_at(payload),
            provider_payment_id=payment_ref,
            provider_dispute_id=dispute_ref,
            # A redelivery takes over a claim whose lease has run out (R14).
            stale_before=self._now() - EVENT_CLAIM_LEASE,
        )
        if not owned:
            if event.processing_status not in ACK_WEBHOOK_STATUSES:
                logger.info(
                    "subscription webhook provider_event_id=%s event_name=%s "
                    "provider_subscription_id=%s result=retry_busy attempt=%s "
                    "used_secret_slot=%s",
                    provider_event_id,
                    event_name,
                    event.provider_subscription_id,
                    event.attempt_count,
                    used_slot,
                )
                return WebhookDeliveryResult(
                    503,
                    error="provider",
                    processing_status=event.processing_status,
                    used_secret_slot=used_slot,
                    owned=False,
                )
            logger.info(
                "subscription webhook provider_event_id=%s event_name=%s "
                "provider_subscription_id=%s result=duplicate status=%s attempt=%s "
                "used_secret_slot=%s",
                provider_event_id,
                event_name,
                event.provider_subscription_id,
                event.processing_status,
                event.attempt_count,
                used_slot,
            )
            return WebhookDeliveryResult(
                200,
                processing_status=event.processing_status,
                used_secret_slot=used_slot,
                owned=False,
            )

        try:
            result = self._process_owned(
                event,
                event_name=event_name,
                provider_sub_id=provider_sub_id,
                payload=payload,
                used_slot=used_slot,
            )
        except WebhookClaimLost:
            return self._claim_lost(event, used_slot)
        except Exception:
            logger.exception(
                "subscription webhook provider_event_id=%s event_name=%s "
                "provider_subscription_id=%s result=failed attempt=%s "
                "used_secret_slot=%s",
                provider_event_id,
                event_name,
                provider_sub_id,
                event.attempt_count,
                used_slot,
            )
            try:
                self._finish(event, "failed", error_code="internal")
            except WebhookClaimLost:
                return self._claim_lost(event, used_slot)
            return WebhookDeliveryResult(
                503,
                error="provider",
                processing_status="failed",
                used_secret_slot=used_slot,
                owned=True,
            )
        return result

    def reclaim_abandoned(self, *, limit: int = RECLAIM_BATCH_LIMIT) -> ReclaimSummary:
        """Redo events a handler began and did not finish (R14).

        Needs no delivery: it works from what each row kept. Safe to run from
        several workers at once and alongside live deliveries — an event goes
        to exactly one claimant, and the per-subscription lock is taken as on
        the live path. Bounded by ``limit``.
        """

        stale_before = self._now() - EVENT_CLAIM_LEASE
        candidates = self._events.list_stale_processing(
            stale_before=stale_before, limit=limit
        )
        counts = {"completed": 0, "problem": 0, "deferred": 0, "lost": 0}
        for candidate in candidates:
            # The claim rechecks the lease against the same instant the list
            # used: a candidate whose lease was restarted since is not taken.
            claimed = self._events.claim_stale(
                candidate.id,
                expected_attempt=candidate.attempt_count,
                stale_before=stale_before,
            )
            if claimed is None:
                counts["lost"] += 1
                continue
            counts[self._replay(claimed)] += 1
        summary = ReclaimSummary(examined=len(candidates), **counts)
        if summary.examined:
            logger.info(
                "subscription webhook reclaim examined=%s completed=%s problem=%s "
                "deferred=%s lost=%s",
                summary.examined,
                summary.completed,
                summary.problem,
                summary.deferred,
                summary.lost,
            )
        return summary

    def _replay(self, event: Any) -> str:
        """Process one reclaimed event without its delivery."""

        try:
            if event.attempt_count > EVENT_MAX_ATTEMPTS:
                stored = self._finish(event, "failed", error_code=ERROR_ABANDONED)
                self._log(stored, "reclaim", "abandoned")
                return "problem"
            result = self._process_owned(
                event,
                event_name=event.event_name,
                provider_sub_id=event.provider_subscription_id,
                payload=None,
                used_slot="reclaim",
            )
        except WebhookClaimLost:
            return "lost"
        except ReconciliationBusy:
            # Someone is reconciling this subscription right now.
            return self._defer(event, "busy")
        except _RetryOnReplay as retry:
            return self._defer(event, retry.code)
        except Exception:
            logger.exception(
                "subscription webhook reclaim provider_event_id=%s event_name=%s "
                "provider_subscription_id=%s result=deferred attempt=%s",
                event.provider_event_id,
                event.event_name,
                event.provider_subscription_id,
                event.attempt_count,
            )
            return self._defer(event, "internal")
        return "completed" if result.processing_status in _DONE_STATUSES else "problem"

    def _defer(self, event: Any, code: str) -> str:
        """Keep the claim on a reclaimed event that could not be completed now.

        The row stays ``processing`` with the reason recorded and its lease
        restarted, so the next attempt comes no sooner than one lease later and
        the attempts stay bounded. It is not marked ``failed``: nothing but a
        later reclaim would ever retry it."""

        try:
            stored = self._finish(event, "processing", error_code=code)
        except WebhookClaimLost:
            return "lost"
        self._log(stored, "reclaim", f"deferred:{code}")
        return "deferred"

    def _finish(
        self,
        event: Any,
        status: str,
        *,
        error_code: str | None = None,
        provider_subscription_id: str | None = None,
    ) -> Any:
        """Write the event's outcome, only while this handler holds the claim."""

        return self._events.mark_event_status(
            event.id,
            status,
            error_code=error_code,
            provider_subscription_id=provider_subscription_id,
            expected_attempt=event.attempt_count,
        )

    def _claim_lost(self, event: Any, used_slot: str) -> WebhookDeliveryResult:
        logger.info(
            "subscription webhook provider_event_id=%s event_name=%s "
            "provider_subscription_id=%s result=claim_lost attempt=%s used_secret_slot=%s",
            event.provider_event_id,
            event.event_name,
            event.provider_subscription_id,
            event.attempt_count,
            used_slot,
        )
        # Not acknowledged: the provider's retry finds the row in whatever
        # state the worker that took it over left it.
        return WebhookDeliveryResult(
            503,
            error="provider",
            processing_status="processing",
            used_secret_slot=used_slot,
            owned=False,
        )

    def _process_owned(
        self,
        event: Any,
        *,
        event_name: str,
        provider_sub_id: str | None,
        payload: Mapping[str, Any] | None,
        used_slot: str,
    ) -> WebhookDeliveryResult:
        """``payload`` is the delivery's body, or ``None`` when an abandoned
        event is redone from the identifiers its row kept (R14)."""

        if event_name in SUPPORTED_PAYMENT_EVENTS:
            return self._process_payment_event(
                event,
                event_name=event_name,
                payload=payload,
                used_slot=used_slot,
            )
        if event_name not in SUPPORTED_SUBSCRIPTION_EVENTS:
            stored = self._finish(event, "ignored")
            self._log(stored, used_slot, "ignored")
            return WebhookDeliveryResult(
                200,
                processing_status="ignored",
                used_secret_slot=used_slot,
                owned=True,
            )
        if not provider_sub_id:
            stored = self._finish(
                event, "ignored", error_code="missing_subscription_id"
            )
            self._log(stored, used_slot, "ignored")
            return WebhookDeliveryResult(
                200,
                processing_status="ignored",
                used_secret_slot=used_slot,
                owned=True,
            )

        # B1-B02: one reconciliation per provider subscription at a time.
        # The local row is (re-)read inside the lock, the provider GET and
        # the persist happen inside it, so two events (or an event and the
        # admin reconcile) cannot land their writes in reverse GET order.
        with serialize_subscription(self._subscriptions, provider_sub_id):
            return self._reconcile_owned(
                event,
                event_name=event_name,
                provider_sub_id=provider_sub_id,
                payload=payload,
                used_slot=used_slot,
            )

    def _reconcile_owned(
        self,
        event: Any,
        *,
        event_name: str,
        provider_sub_id: str,
        payload: Mapping[str, Any] | None,
        used_slot: str,
    ) -> WebhookDeliveryResult:
        local = self._subscriptions.get_subscription_by_provider_id(provider_sub_id)
        if local is None:
            stored = self._finish(
                event,
                "unmatched",
                provider_subscription_id=provider_sub_id,
            )
            self._log(stored, used_slot, "unmatched")
            return WebhookDeliveryResult(
                200,
                processing_status="unmatched",
                used_secret_slot=used_slot,
                owned=True,
            )

        try:
            provider = self._service.fetch_provider_subscription(provider_sub_id)
        except SubscriptionProviderError:
            if payload is None:
                raise _RetryOnReplay("provider") from None
            stored = self._finish(
                event,
                "failed",
                error_code="provider",
                provider_subscription_id=provider_sub_id,
            )
            self._log(stored, used_slot, "failed")
            return WebhookDeliveryResult(
                503,
                error="provider",
                processing_status="failed",
                used_secret_slot=used_slot,
                owned=True,
            )

        if not local.is_current:
            # B1-B03: a late event for a superseded row updates that archived
            # row only (``update_subscription_state`` is keyed by row id and
            # never writes ``is_current``); the current row is untouched.
            logger.info(
                "subscription webhook provider_event_id=%s event_name=%s "
                "provider_subscription_id=%s superseded_row=%s current_row_untouched=true",
                event.provider_event_id,
                event_name,
                provider_sub_id,
                local.id,
            )
        extra: dict[str, Any] = {}
        if event_name == "subscription.charged":
            extra["last_charge_event_id"] = event.provider_event_id
            extra["last_charge_processed_at"] = datetime.now(timezone.utc).replace(
                microsecond=0
            ).isoformat()
        try:
            stored_row = self._service.reconcile_fetched_subscription(
                local, provider, extra_meta=extra or None
            )
            if event_name == "subscription.charged" and self._recorder is not None:
                if payload is not None:
                    self._recorder.record_charged_payload(payload, stored_row)
                elif event.provider_payment_id:
                    self._recorder.record_charged_payment_id(
                        event.provider_payment_id, stored_row
                    )
                else:
                    # The subscription row is reconciled; the payment this
                    # event named is unknown. Never marked done: it stays a
                    # problem event, open to a redelivery.
                    stored = self._finish(
                        event,
                        "failed",
                        error_code=ERROR_NO_REPLAY_REFERENCE,
                        provider_subscription_id=provider_sub_id,
                    )
                    self._log(stored, used_slot, "failed")
                    return WebhookDeliveryResult(
                        503,
                        error="provider",
                        processing_status="failed",
                        used_secret_slot=used_slot,
                        owned=True,
                    )
        except WebhookClaimLost:
            raise
        except SubscriptionProviderError:
            if payload is None:
                raise _RetryOnReplay("provider") from None
            stored = self._finish(
                event,
                "failed",
                error_code="provider",
                provider_subscription_id=provider_sub_id,
            )
            self._log(stored, used_slot, "failed")
            return WebhookDeliveryResult(
                503,
                error="provider",
                processing_status="failed",
                used_secret_slot=used_slot,
                owned=True,
            )
        except Exception:
            logger.exception(
                "subscription webhook provider_event_id=%s event_name=%s "
                "provider_subscription_id=%s result=failed attempt=%s "
                "used_secret_slot=%s",
                event.provider_event_id,
                event_name,
                provider_sub_id,
                event.attempt_count,
                used_slot,
            )
            if payload is None:
                raise _RetryOnReplay("persist") from None
            stored = self._finish(
                event,
                "failed",
                error_code="persist",
                provider_subscription_id=provider_sub_id,
            )
            self._log(stored, used_slot, "failed")
            return WebhookDeliveryResult(
                503,
                error="provider",
                processing_status="failed",
                used_secret_slot=used_slot,
                owned=True,
            )

        stored = self._finish(
            event,
            "processed",
            provider_subscription_id=provider_sub_id,
        )
        self._log(stored, used_slot, "processed")
        return WebhookDeliveryResult(
            200,
            processing_status="processed",
            used_secret_slot=used_slot,
            owned=True,
        )

    def _process_payment_event(
        self,
        event: Any,
        *,
        event_name: str,
        payload: Mapping[str, Any] | None,
        used_slot: str,
    ) -> WebhookDeliveryResult:
        if self._recorder is None:
            stored = self._finish(
                event, "failed", error_code="provider"
            )
            self._log(stored, used_slot, "failed")
            return WebhookDeliveryResult(
                503,
                error="provider",
                processing_status="failed",
                used_secret_slot=used_slot,
                owned=True,
            )
        try:
            if payload is not None:
                if event_name in SUPPORTED_REFUND_EVENTS:
                    status, sub_id = self._recorder.apply_refund(payload)
                else:
                    status, sub_id = self._recorder.apply_dispute(payload)
            elif event_name in SUPPORTED_REFUND_EVENTS and event.provider_payment_id:
                status, sub_id = self._recorder.apply_refund_for_payment(
                    event.provider_payment_id
                )
            elif event_name in SUPPORTED_DISPUTE_EVENTS and event.provider_dispute_id:
                status, sub_id = self._recorder.apply_dispute_by_id(
                    event.provider_dispute_id,
                    fallback_payment_id=event.provider_payment_id,
                )
            else:
                stored = self._finish(
                    event, "failed", error_code=ERROR_NO_REPLAY_REFERENCE
                )
                self._log(stored, used_slot, "failed")
                return WebhookDeliveryResult(
                    503,
                    error="provider",
                    processing_status="failed",
                    used_secret_slot=used_slot,
                    owned=True,
                )
        except SubscriptionProviderError:
            if payload is None:
                raise _RetryOnReplay("provider") from None
            stored = self._finish(
                event, "failed", error_code="provider"
            )
            self._log(stored, used_slot, "failed")
            return WebhookDeliveryResult(
                503,
                error="provider",
                processing_status="failed",
                used_secret_slot=used_slot,
                owned=True,
            )
        stored = self._finish(
            event,
            status,
            provider_subscription_id=sub_id,
        )
        self._log(stored, used_slot, status)
        return WebhookDeliveryResult(
            200,
            processing_status=status,
            used_secret_slot=used_slot,
            owned=True,
        )

    def _log(self, event: Any, used_slot: str, result: str) -> None:
        logger.info(
            "subscription webhook provider_event_id=%s event_name=%s "
            "provider_subscription_id=%s result=%s attempt=%s used_secret_slot=%s",
            event.provider_event_id,
            event.event_name,
            event.provider_subscription_id,
            result,
            event.attempt_count,
            used_slot,
        )


def _parse_json_object(raw_body: bytes) -> dict[str, Any] | None:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _provider_subscription_id(payload: Mapping[str, Any]) -> str | None:
    body = payload.get("payload")
    if not isinstance(body, dict):
        return None
    subscription = body.get("subscription")
    if not isinstance(subscription, dict):
        return None
    entity = subscription.get("entity")
    if not isinstance(entity, dict):
        return None
    sub_id = str(entity.get("id") or "").strip()
    return sub_id or None


def _replay_references(
    event_name: str, payload: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    """The payment and dispute a delivery names — identifiers only, kept on
    the event row so that its work can be redone without the delivery."""

    payment = safe_id(payload_entity(payload, "payment"), "id")
    if event_name == "subscription.charged":
        return payment, None
    if event_name in SUPPORTED_REFUND_EVENTS:
        refund_payment = safe_id(payload_entity(payload, "refund"), "payment_id")
        return refund_payment or payment, None
    if event_name in SUPPORTED_DISPUTE_EVENTS:
        return payment, safe_id(payload_entity(payload, "dispute"), "id")
    return None, None


def _event_created_at(payload: Mapping[str, Any]) -> datetime | None:
    value = payload.get("created_at")
    if value is None or value == "":
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
