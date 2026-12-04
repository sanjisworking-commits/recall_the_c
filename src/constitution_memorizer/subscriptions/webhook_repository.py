"""SQLite webhook event reservations. Not a user-owned entitlement table.

Rb-1a (R14): a claim on an event — the first reservation, the retry of a
failed event, the takeover of an abandoned one — is one statement, and the
claimer is given the row as that statement wrote it (``RETURNING``, which
needs SQLite 3.35 or later). The row is never read back afterwards to learn
what was claimed: by the time of a second read the event may be another
worker's, and its attempt is not this claimer's to write an outcome with.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime
from typing import Any, Mapping
from uuid import uuid4

from constitution_memorizer.subscriptions.errors import (
    DuplicateWebhookEventError,
    InvalidSubscriptionValue,
    WebhookClaimLost,
)
from constitution_memorizer.subscriptions.models import (
    PROVIDER_RAZORPAY,
    WebhookEvent,
    require_provider,
    require_webhook_status,
)
from constitution_memorizer.subscriptions.repository import _dt_iso, _parse_dt, _utc_now

_COLUMNS = """
    id, provider, provider_event_id, event_name, provider_subscription_id,
    event_created_at, received_at, payload_sha256, processing_status,
    attempt_count, processed_at, last_error_code, created_at, updated_at,
    provider_payment_id, provider_dispute_id
"""
_SELECT = "SELECT" + _COLUMNS + "FROM subscription_webhook_event"
# What a claiming statement hands its caller: the row as it has just written it.
_RETURNING = "RETURNING" + _COLUMNS


def _optional(row: Mapping[str, Any], key: str) -> Any:
    """A column that a row from before Rb-1a's migration does not carry."""

    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def webhook_event_from_mapping(row: Mapping[str, Any]) -> WebhookEvent:
    return WebhookEvent(
        id=str(row["id"]),
        provider=str(row["provider"]),
        provider_event_id=str(row["provider_event_id"]),
        event_name=str(row["event_name"]),
        provider_subscription_id=row["provider_subscription_id"],
        event_created_at=_parse_dt(row["event_created_at"]),
        received_at=_parse_dt(row["received_at"]) or _utc_now(),
        payload_sha256=str(row["payload_sha256"]),
        processing_status=str(row["processing_status"]),
        attempt_count=int(row["attempt_count"] or 1),
        processed_at=_parse_dt(row["processed_at"]),
        last_error_code=row["last_error_code"],
        created_at=_parse_dt(row["created_at"]) or _utc_now(),
        updated_at=_parse_dt(row["updated_at"]) or _utc_now(),
        provider_payment_id=_optional(row, "provider_payment_id"),
        provider_dispute_id=_optional(row, "provider_dispute_id"),
    )


class SqliteWebhookEventRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get_event_by_provider_event_id(
        self,
        provider_event_id: str,
        *,
        provider: str = PROVIDER_RAZORPAY,
    ) -> WebhookEvent | None:
        row = self.conn.execute(
            _SELECT + " WHERE provider = ? AND provider_event_id = ?",
            (require_provider(provider), provider_event_id),
        ).fetchone()
        if row is None:
            return None
        return webhook_event_from_mapping(row)

    def list_recent_problem_events(self, *, limit: int = 50) -> list[WebhookEvent]:
        capped = max(1, min(int(limit), 200))
        rows = self.conn.execute(
            _SELECT
            + """
            WHERE processing_status IN ('failed', 'unmatched')
            ORDER BY received_at DESC
            LIMIT ?
            """,
            (capped,),
        ).fetchall()
        return [webhook_event_from_mapping(row) for row in rows]

    def list_events_for_provider_subscription(
        self,
        provider_subscription_id: str,
        *,
        limit: int = 50,
    ) -> list[WebhookEvent]:
        cleaned = str(provider_subscription_id or "").strip()
        if not cleaned:
            return []
        capped = max(1, min(int(limit), 200))
        rows = self.conn.execute(
            _SELECT
            + """
            WHERE provider_subscription_id = ?
            ORDER BY received_at DESC
            LIMIT ?
            """,
            (cleaned, capped),
        ).fetchall()
        return [webhook_event_from_mapping(row) for row in rows]

    def reserve_event(
        self,
        *,
        provider_event_id: str,
        event_name: str,
        payload_sha256: str,
        provider_subscription_id: str | None = None,
        event_created_at: datetime | None = None,
        provider: str = PROVIDER_RAZORPAY,
        provider_payment_id: str | None = None,
        provider_dispute_id: str | None = None,
        stale_before: datetime | None = None,
    ) -> tuple[WebhookEvent, bool]:
        """Insert processing, or inspect/claim an existing event-id row.

        Returns (event, owned). owned=True means this delivery must process.
        A redelivery that finds the row ``failed``, or still ``processing``
        with a claim older than ``stale_before`` (abandoned work, R14), takes
        the claim over; a fresh ``processing`` row is someone else's.
        """
        now = _utc_now()
        row_id = str(uuid4())
        try:
            inserted = self.conn.execute(
                """
                INSERT INTO subscription_webhook_event (
                    id, provider, provider_event_id, event_name,
                    provider_subscription_id, event_created_at, received_at,
                    payload_sha256, processing_status, attempt_count,
                    processed_at, last_error_code, created_at, updated_at,
                    provider_payment_id, provider_dispute_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'processing', 1, NULL, NULL, ?, ?, ?, ?)
                """
                + _RETURNING,
                (
                    row_id,
                    require_provider(provider),
                    provider_event_id,
                    event_name,
                    provider_subscription_id,
                    _dt_iso(event_created_at),
                    now.isoformat(),
                    payload_sha256,
                    now.isoformat(),
                    now.isoformat(),
                    provider_payment_id,
                    provider_dispute_id,
                ),
            ).fetchall()
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            existing = self.get_event_by_provider_event_id(
                provider_event_id, provider=provider
            )
            if existing is None:
                raise DuplicateWebhookEventError(
                    "provider event id is already stored"
                ) from exc
            if existing.processing_status == "failed":
                claimed = self.claim_failed_for_retry(
                    provider_event_id, provider=provider
                )
                if claimed is not None:
                    return (
                        self.fill_references(
                            claimed,
                            provider_payment_id=provider_payment_id,
                            provider_dispute_id=provider_dispute_id,
                        ),
                        True,
                    )
                existing = self.get_event_by_provider_event_id(
                    provider_event_id, provider=provider
                ) or existing
            elif (
                existing.processing_status == "processing"
                and stale_before is not None
                and existing.updated_at <= stale_before
            ):
                claimed = self.claim_stale(
                    existing.id,
                    expected_attempt=existing.attempt_count,
                    stale_before=stale_before,
                    provider_payment_id=provider_payment_id,
                    provider_dispute_id=provider_dispute_id,
                )
                if claimed is not None:
                    return claimed, True
                existing = self.get_event_by_provider_event_id(
                    provider_event_id, provider=provider
                ) or existing
            return existing, False
        # The row as the insert wrote it, not as it is by now.
        return webhook_event_from_mapping(inserted[0]), True

    def claim_failed_for_retry(
        self,
        provider_event_id: str,
        *,
        provider: str = PROVIDER_RAZORPAY,
    ) -> WebhookEvent | None:
        """Claim a ``failed`` event for another attempt: one statement, which
        returns the claim it wrote. ``None`` if the event is not ``failed``."""

        now = _utc_now()
        claimed = self.conn.execute(
            """
            UPDATE subscription_webhook_event
            SET processing_status = 'processing',
                attempt_count = attempt_count + 1,
                last_error_code = NULL,
                processed_at = NULL,
                updated_at = ?
            WHERE provider = ? AND provider_event_id = ?
              AND processing_status = 'failed'
            """
            + _RETURNING,
            (now.isoformat(), require_provider(provider), provider_event_id),
        ).fetchall()
        self.conn.commit()
        if len(claimed) != 1:
            return None
        return webhook_event_from_mapping(claimed[0])

    def mark_event_status(
        self,
        event_id: str,
        status: str,
        *,
        error_code: str | None = None,
        provider_subscription_id: str | None = None,
        expected_attempt: int | None = None,
    ) -> WebhookEvent:
        """Write an event's outcome.

        With ``expected_attempt`` the write is conditional on still holding
        the claim — the row is ``processing`` at that attempt — and raises
        ``WebhookClaimLost`` otherwise, without changing the row (R14).
        """

        next_status = require_webhook_status(status)
        now = _utc_now()
        terminal = next_status in {"processed", "ignored", "unmatched"}
        processed_at = now.isoformat() if terminal else None
        existing = self.conn.execute(
            _SELECT + " WHERE id = ?",
            (event_id,),
        ).fetchone()
        if existing is None:
            raise InvalidSubscriptionValue("webhook event not found")
        claim_sql = ""
        claim_params: tuple[Any, ...] = ()
        if expected_attempt is not None:
            claim_sql = " AND processing_status = 'processing' AND attempt_count = ?"
            claim_params = (int(expected_attempt),)
        sub_id = (
            existing["provider_subscription_id"]
            if provider_subscription_id is None
            else provider_subscription_id
        )
        cursor = self.conn.execute(
            """
            UPDATE subscription_webhook_event
            SET processing_status = ?,
                last_error_code = ?,
                processed_at = ?,
                provider_subscription_id = ?,
                updated_at = ?
            WHERE id = ?
            """
            + claim_sql,
            (
                next_status,
                error_code,
                processed_at,
                sub_id,
                now.isoformat(),
                event_id,
            )
            + claim_params,
        )
        self.conn.commit()
        if expected_attempt is not None and cursor.rowcount != 1:
            raise WebhookClaimLost(event_id)
        row = self.conn.execute(_SELECT + " WHERE id = ?", (event_id,)).fetchone()
        assert row is not None
        return webhook_event_from_mapping(row)

    def fill_references(
        self,
        event: WebhookEvent,
        *,
        provider_payment_id: str | None = None,
        provider_dispute_id: str | None = None,
    ) -> WebhookEvent:
        """Keep the identifiers a delivery named, where the row has none yet.

        Returns the event it was given with the two identifiers as the row now
        holds them, and nothing else of the row: its status and attempt may by
        now be another worker's, and the caller's claim is the one it made."""

        if not provider_payment_id and not provider_dispute_id:
            return event
        kept = self.conn.execute(
            """
            UPDATE subscription_webhook_event
            SET provider_payment_id = COALESCE(provider_payment_id, ?),
                provider_dispute_id = COALESCE(provider_dispute_id, ?)
            WHERE id = ?
            RETURNING provider_payment_id, provider_dispute_id
            """,
            (provider_payment_id, provider_dispute_id, event.id),
        ).fetchall()
        self.conn.commit()
        if not kept:
            return event
        return replace(
            event,
            provider_payment_id=kept[0]["provider_payment_id"],
            provider_dispute_id=kept[0]["provider_dispute_id"],
        )

    def list_stale_processing(
        self,
        *,
        stale_before: datetime,
        limit: int = 20,
    ) -> list[WebhookEvent]:
        """Events still ``processing`` whose claim is older than ``stale_before``:
        work a handler began and did not finish. Oldest claim first."""

        capped = max(1, min(int(limit), 200))
        rows = self.conn.execute(
            _SELECT
            + """
            WHERE processing_status = 'processing'
            ORDER BY updated_at ASC
            """
        ).fetchall()
        # Timestamps are ISO text here; compare them as times, not as strings.
        stale = [
            event
            for event in (webhook_event_from_mapping(row) for row in rows)
            if event.updated_at <= stale_before
        ]
        return stale[:capped]

    def claim_stale(
        self,
        event_id: str,
        *,
        expected_attempt: int,
        stale_before: datetime,
        provider_payment_id: str | None = None,
        provider_dispute_id: str | None = None,
    ) -> WebhookEvent | None:
        """Take over an abandoned event: one compare-and-set on the row.

        Succeeds only if the row is still ``processing`` at the attempt the
        caller read **and its claim is still older than** ``stale_before``; of
        two callers exactly one gets the event, the other ``None``. A new claim
        restarts the lease (``updated_at``). References a redelivery carries
        fill the row's empty ones; they never overwrite.

        The lease is rechecked in the same statement as the takeover. Status
        and attempt alone do not say the claim is still abandoned: a reclaim
        that puts an event off keeps both and restarts the lease, and a caller
        that listed the event before that would otherwise take it straight
        after — a retry with no lease in between.

        The caller is given the row as this statement wrote it, so the attempt
        it holds is the one it claimed.
        """

        now = _utc_now()
        claimed = self.conn.execute(
            """
            UPDATE subscription_webhook_event
            SET attempt_count = attempt_count + 1,
                last_error_code = NULL,
                processed_at = NULL,
                provider_payment_id = COALESCE(provider_payment_id, ?),
                provider_dispute_id = COALESCE(provider_dispute_id, ?),
                updated_at = ?
            WHERE id = ?
              AND processing_status = 'processing'
              AND attempt_count = ?
              AND julianday(updated_at) <= julianday(?)
            """
            + _RETURNING,
            # julianday(): the stamps are ISO text, compared as times (to the
            # millisecond), whatever offset or precision each was written with.
            (
                provider_payment_id,
                provider_dispute_id,
                now.isoformat(),
                event_id,
                int(expected_attempt),
                _dt_iso(stale_before),
            ),
        ).fetchall()
        self.conn.commit()
        if len(claimed) != 1:
            return None
        return webhook_event_from_mapping(claimed[0])
