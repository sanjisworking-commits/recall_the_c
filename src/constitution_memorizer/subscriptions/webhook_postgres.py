"""Postgres webhook event reservations. Isolation is application-level.

Rb-1a (R14): the claim on an event is a lease on its row (``updated_at`` while
``processing``), taken over by one compare-and-set on ``attempt_count`` and on
the lease itself. Every claiming statement returns the row it wrote
(``RETURNING``), and that is the claim its caller holds: the row is never read
back to learn it, because by a second read the event may be another worker's.

The two reference columns of migration 20261202_0029 are optional at run time:
nothing applies migrations on deploy, so a database still at the earlier
schema keeps working, without the references, until the migration is applied.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any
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
from constitution_memorizer.subscriptions.repository import _utc_now
from constitution_memorizer.subscriptions.webhook_repository import (
    webhook_event_from_mapping,
)

try:
    from psycopg.errors import CheckViolation, UniqueViolation
except ImportError:  # pragma: no cover
    class UniqueViolation(Exception):
        pass

    class CheckViolation(Exception):
        pass

_SELECT = """
    SELECT id, provider, provider_event_id, event_name, provider_subscription_id,
           event_created_at, received_at, payload_sha256, processing_status,
           attempt_count, processed_at, last_error_code, created_at, updated_at
    FROM subscription_webhook_event
"""


_COLUMNS = (
    "id, provider, provider_event_id, event_name, provider_subscription_id, "
    "event_created_at, received_at, payload_sha256, processing_status, "
    "attempt_count, processed_at, last_error_code, created_at, updated_at"
)
_REFERENCE_COLUMNS = ("provider_payment_id", "provider_dispute_id")


class PostgresWebhookEventRepository:
    def __init__(self, pool: Any) -> None:
        from psycopg.rows import dict_row

        self._pool = pool
        self._dict_row = dict_row
        self._references: bool | None = None

    def has_reference_columns(self) -> bool:
        """Whether migration 0029's columns exist. Asked once per process: a
        migration applied while the application runs takes effect at restart.

        ``to_regclass`` resolves the table name through the connection's
        search path, exactly as the statements below do, so the answer is
        about the table they will actually write to."""

        if self._references is None:
            with self._pool.connection() as conn:
                with conn.cursor(row_factory=self._dict_row) as cur:
                    cur.execute(
                        """
                        SELECT count(*) AS present
                        FROM pg_attribute
                        WHERE attrelid = to_regclass(%s)
                          AND attname = ANY(%s)
                          AND NOT attisdropped
                        """,
                        ("subscription_webhook_event", list(_REFERENCE_COLUMNS)),
                    )
                    row = cur.fetchone()
            present = int((row or {}).get("present") or 0)
            self._references = present == len(_REFERENCE_COLUMNS)
        return self._references

    def _columns(self) -> str:
        """The column list for this database. Always call it *before* checking a
        connection out: its first use asks the database, and asking while a
        pooled connection is held would be a nested checkout."""

        if self.has_reference_columns():
            return _COLUMNS + ", " + ", ".join(_REFERENCE_COLUMNS)
        return _COLUMNS

    def _one(self, sql: str, params: tuple[Any, ...]) -> WebhookEvent | None:
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(sql, params)
                row = cur.fetchone()
        if row is None:
            return None
        return webhook_event_from_mapping(row)

    def get_event_by_provider_event_id(
        self,
        provider_event_id: str,
        *,
        provider: str = PROVIDER_RAZORPAY,
    ) -> WebhookEvent | None:
        return self._one(
            _SELECT + " WHERE provider = %s AND provider_event_id = %s",
            (require_provider(provider), provider_event_id),
        )

    def list_recent_problem_events(self, *, limit: int = 50) -> list[WebhookEvent]:
        capped = max(1, min(int(limit), 200))
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(
                    _SELECT
                    + """
                    WHERE processing_status IN ('failed', 'unmatched')
                    ORDER BY received_at DESC
                    LIMIT %s
                    """,
                    (capped,),
                )
                rows = cur.fetchall()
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
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(
                    _SELECT
                    + """
                    WHERE provider_subscription_id = %s
                    ORDER BY received_at DESC
                    LIMIT %s
                    """,
                    (cleaned, capped),
                )
                rows = cur.fetchall()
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
        now = _utc_now()
        row_id = str(uuid4())
        keep_refs = bool(provider_payment_id or provider_dispute_id) and (
            self.has_reference_columns()
        )
        columns = self._columns() if keep_refs else _COLUMNS
        try:
            with self._pool.connection() as conn:
                with conn.cursor(row_factory=self._dict_row) as cur:
                    cur.execute(
                        """
                        INSERT INTO subscription_webhook_event (
                            id, provider, provider_event_id, event_name,
                            provider_subscription_id, event_created_at, received_at,
                            payload_sha256, processing_status, attempt_count,
                            processed_at, last_error_code, created_at, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, 'processing', 1,
                            NULL, NULL, %s, %s
                        )
                        RETURNING id, provider, provider_event_id, event_name,
                                  provider_subscription_id, event_created_at,
                                  received_at, payload_sha256, processing_status,
                                  attempt_count, processed_at, last_error_code,
                                  created_at, updated_at
                        """,
                        (
                            row_id,
                            require_provider(provider),
                            provider_event_id,
                            event_name,
                            provider_subscription_id,
                            event_created_at,
                            now,
                            payload_sha256,
                            now,
                            now,
                        ),
                    )
                    row = cur.fetchone()
                    if keep_refs:
                        # Same transaction as the insert: the references are
                        # committed with the claim or not at all.
                        cur.execute(
                            "UPDATE subscription_webhook_event "
                            "SET provider_payment_id = %s, provider_dispute_id = %s "
                            "WHERE id = %s RETURNING " + columns,
                            (provider_payment_id, provider_dispute_id, row_id),
                        )
                        row = cur.fetchone()
                    conn.commit()
        except UniqueViolation:
            existing = self.get_event_by_provider_event_id(
                provider_event_id, provider=provider
            )
            if existing is None:
                raise DuplicateWebhookEventError(
                    "provider event id is already stored"
                )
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
        except CheckViolation as exc:
            raise InvalidSubscriptionValue(
                "webhook event row failed a database check"
            ) from exc
        assert row is not None
        return webhook_event_from_mapping(row), True

    def claim_failed_for_retry(
        self,
        provider_event_id: str,
        *,
        provider: str = PROVIDER_RAZORPAY,
    ) -> WebhookEvent | None:
        now = _utc_now()
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(
                    """
                    UPDATE subscription_webhook_event
                    SET processing_status = 'processing',
                        attempt_count = attempt_count + 1,
                        last_error_code = NULL,
                        processed_at = NULL,
                        updated_at = %s
                    WHERE provider = %s AND provider_event_id = %s
                      AND processing_status = 'failed'
                    RETURNING id, provider, provider_event_id, event_name,
                              provider_subscription_id, event_created_at,
                              received_at, payload_sha256, processing_status,
                              attempt_count, processed_at, last_error_code,
                              created_at, updated_at
                    """,
                    (now, require_provider(provider), provider_event_id),
                )
                row = cur.fetchone()
                conn.commit()
        if row is None:
            return None
        return webhook_event_from_mapping(row)

    def mark_event_status(
        self,
        event_id: str,
        status: str,
        *,
        error_code: str | None = None,
        provider_subscription_id: str | None = None,
        expected_attempt: int | None = None,
    ) -> WebhookEvent:
        """Write an event's outcome; with ``expected_attempt`` only while this
        handler still holds the claim, else ``WebhookClaimLost`` (R14)."""

        next_status = require_webhook_status(status)
        now = _utc_now()
        terminal = next_status in {"processed", "ignored", "unmatched"}
        processed_at = now if terminal else None
        if expected_attempt is not None:
            return self._mark_claimed(
                event_id,
                next_status,
                error_code=error_code,
                provider_subscription_id=provider_subscription_id,
                expected_attempt=int(expected_attempt),
                processed_at=processed_at,
                now=now,
            )
        try:
            with self._pool.connection() as conn:
                with conn.cursor(row_factory=self._dict_row) as cur:
                    cur.execute(
                        """
                        UPDATE subscription_webhook_event
                        SET processing_status = %s,
                            last_error_code = %s,
                            processed_at = %s,
                            provider_subscription_id = COALESCE(%s, provider_subscription_id),
                            updated_at = %s
                        WHERE id = %s
                        RETURNING id, provider, provider_event_id, event_name,
                                  provider_subscription_id, event_created_at,
                                  received_at, payload_sha256, processing_status,
                                  attempt_count, processed_at, last_error_code,
                                  created_at, updated_at
                        """,
                        (
                            next_status,
                            error_code,
                            processed_at,
                            provider_subscription_id,
                            now,
                            event_id,
                        ),
                    )
                    row = cur.fetchone()
                    conn.commit()
        except CheckViolation as exc:
            raise InvalidSubscriptionValue(
                "webhook event row failed a database check"
            ) from exc
        if row is None:
            raise InvalidSubscriptionValue("webhook event not found")
        return webhook_event_from_mapping(row)

    def _mark_claimed(
        self,
        event_id: str,
        next_status: str,
        *,
        error_code: str | None,
        provider_subscription_id: str | None,
        expected_attempt: int,
        processed_at: datetime | None,
        now: datetime,
    ) -> WebhookEvent:
        columns = self._columns()
        try:
            with self._pool.connection() as conn:
                with conn.cursor(row_factory=self._dict_row) as cur:
                    cur.execute(
                        """
                        UPDATE subscription_webhook_event
                        SET processing_status = %s,
                            last_error_code = %s,
                            processed_at = %s,
                            provider_subscription_id = COALESCE(%s, provider_subscription_id),
                            updated_at = %s
                        WHERE id = %s
                          AND processing_status = 'processing'
                          AND attempt_count = %s
                        RETURNING """
                        + columns,
                        (
                            next_status,
                            error_code,
                            processed_at,
                            provider_subscription_id,
                            now,
                            event_id,
                            expected_attempt,
                        ),
                    )
                    row = cur.fetchone()
                    conn.commit()
        except CheckViolation as exc:
            raise InvalidSubscriptionValue(
                "webhook event row failed a database check"
            ) from exc
        if row is None:
            raise WebhookClaimLost(event_id)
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
        holds them, and nothing else of the row. This is a second statement
        after the caller's claim: by now the row's status and attempt may be
        another worker's, and the caller's claim is the one it made."""

        if not (provider_payment_id or provider_dispute_id):
            return event
        if not self.has_reference_columns():
            return event
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(
                    "UPDATE subscription_webhook_event "
                    "SET provider_payment_id = COALESCE(provider_payment_id, %s), "
                    "provider_dispute_id = COALESCE(provider_dispute_id, %s) "
                    "WHERE id = %s RETURNING provider_payment_id, provider_dispute_id",
                    (provider_payment_id, provider_dispute_id, event.id),
                )
                row = cur.fetchone()
                conn.commit()
        if row is None:
            return event
        return replace(
            event,
            provider_payment_id=row["provider_payment_id"],
            provider_dispute_id=row["provider_dispute_id"],
        )

    def list_stale_processing(
        self,
        *,
        stale_before: datetime,
        limit: int = 20,
    ) -> list[WebhookEvent]:
        """Events still ``processing`` whose claim is older than ``stale_before``."""

        capped = max(1, min(int(limit), 200))
        columns = self._columns()
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(
                    "SELECT " + columns + " FROM subscription_webhook_event "
                    "WHERE processing_status = 'processing' AND updated_at <= %s "
                    "ORDER BY updated_at ASC LIMIT %s",
                    (stale_before, capped),
                )
                rows = cur.fetchall()
        return [webhook_event_from_mapping(row) for row in rows]

    def claim_stale(
        self,
        event_id: str,
        *,
        expected_attempt: int,
        stale_before: datetime,
        provider_payment_id: str | None = None,
        provider_dispute_id: str | None = None,
    ) -> WebhookEvent | None:
        """Take over an abandoned event: one compare-and-set on the row. Of two
        callers that read the same attempt, exactly one gets the event.

        The lease is part of the condition: the row must still be
        ``processing`` at ``expected_attempt`` **and** its claim still older
        than ``stale_before``. A reclaim that puts an event off keeps status
        and attempt and restarts the lease; without the recheck a caller that
        listed the event before that would take it straight after."""

        now = _utc_now()
        columns = self._columns()
        with self._pool.connection() as conn:
            with conn.cursor(row_factory=self._dict_row) as cur:
                cur.execute(
                    "UPDATE subscription_webhook_event "
                    "SET attempt_count = attempt_count + 1, last_error_code = NULL, "
                    "processed_at = NULL, updated_at = %s "
                    "WHERE id = %s AND processing_status = 'processing' "
                    "AND attempt_count = %s AND updated_at <= %s RETURNING " + columns,
                    (now, event_id, int(expected_attempt), stale_before),
                )
                row = cur.fetchone()
                conn.commit()
        if row is None:
            return None
        return self.fill_references(
            webhook_event_from_mapping(row),
            provider_payment_id=provider_payment_id,
            provider_dispute_id=provider_dispute_id,
        )
