"""B1-B02 / B1-B03 on real Postgres (PR #230).

Runs only against a disposable local Postgres named by ``PLAYGROUND_PG_TEST_URL``
(the fixture refuses non-localhost hosts and applies ``alembic upgrade head``).

    PLAYGROUND_PG_TEST_URL=postgresql://postgres@127.0.0.1:54329/pgb1 \\
        pytest -m integration tests/test_subscription_billing_postgres.py
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID

import pytest

from constitution_memorizer.subscriptions.config import SubscriptionPlanIds
from constitution_memorizer.subscriptions.postgres import PostgresSubscriptionRepository
from constitution_memorizer.subscriptions.service import SubscriptionService
from constitution_memorizer.subscriptions.webhook_postgres import PostgresWebhookEventRepository
from constitution_memorizer.subscriptions.webhook_signature import WebhookSecrets
from constitution_memorizer.subscriptions.webhooks import WebhookProcessor
from tests.test_subscription_webhooks import (
    NOV,
    OCT,
    SEP,
    FakeProvider,
    _event_payload,
    _raw,
    _sign_body,
    _sub,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
PG_URL = os.environ.get("PLAYGROUND_PG_TEST_URL", "").strip()
USER = UUID("b3b3b3b3-b3b3-4b3b-8b3b-b3b3b3b3b3b3")
KEY_ID = "rzp_test_pub"
WHSEC = "whsec_current_for_tests"
PLAN_IDS = SubscriptionPlanIds(plus="plan_plus", pro="plan_pro", max="plan_max")


@pytest.fixture(scope="module")
def pool():
    if not PG_URL:
        pytest.skip("PLAYGROUND_PG_TEST_URL not set")
    host = (urlparse(PG_URL).hostname or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.skip("PLAYGROUND_PG_TEST_URL must point at a disposable local Postgres")
    from psycopg_pool import ConnectionPool

    from alembic import command
    from alembic.config import Config

    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = PG_URL
    try:
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
    pool = ConnectionPool(conninfo=PG_URL, min_size=1, max_size=8, open=True)
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture()
def clean(pool):
    with pool.connection() as conn:
        conn.execute("DELETE FROM user_subscription WHERE user_id = %s", (str(USER),))
        conn.execute("DELETE FROM subscription_webhook_event WHERE provider_event_id LIKE 'pgb_%%'")
        conn.commit()
    return PostgresSubscriptionRepository(pool)


def _processor(pool, fake):
    subs = PostgresSubscriptionRepository(pool)
    events = PostgresWebhookEventRepository(pool)
    service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)
    return WebhookProcessor(
        events=events,
        subscriptions=subs,
        service=service,
        secrets=WebhookSecrets(current=WHSEC, previous=None),
        charges=None,
    )


def _ts(value: int) -> datetime:
    return datetime.fromtimestamp(value, tz=timezone.utc)


class _TruthProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.hold_for: str | None = None
        self.release = threading.Event()
        self.entered = threading.Event()
        self.order: list[str] = []

    def fetch_subscription(self, subscription_id: str):
        with self._lock:
            held = self.hold_for
            self.hold_for = None
            status, end = self.status, self.current_end  # answer fixed when asked
            self.order.append(status)
        if held is not None:
            self.entered.set()
            self.release.wait(timeout=1.5)  # response delayed; B may overtake
        return _sub(subscription_id, self.plan_id, status, current_start=self.current_start, current_end=end)


def test_b02_advisory_lock_serialises_interleaved_reconciliations(pool, clean):
    subs = clean
    subs.create_subscription_record(
        USER, tier="plus", status="active", provider_subscription_id="sub_pg_1",
        provider_plan_id="plan_plus", provider_customer_id="cust_1",
        billing_period_start=_ts(SEP), billing_period_end=_ts(OCT),
    )
    fake = _TruthProvider()
    fake.status = "pending"
    fake.current_end = OCT
    fake.hold_for = "A"
    done: dict[str, object] = {}

    def run(label: str, event_name: str):
        processor = _processor(pool, fake)
        raw = _raw(_event_payload(event_name, sub_id="sub_pg_1"))
        done[label] = processor.process_delivery(raw, _sign_body(raw, WHSEC), f"pgb_{label}")

    a = threading.Thread(target=run, args=("A", "subscription.pending"))
    a.start()
    assert fake.entered.wait(timeout=3)
    with fake._lock:
        fake.status = "active"
        fake.current_end = NOV
    b = threading.Thread(target=run, args=("B", "subscription.charged"))
    b.start()
    b.join(timeout=0.5)
    assert b.is_alive()  # B waits on pg_advisory_xact_lock for sub_pg_1
    fake.release.set()
    a.join(timeout=10)
    b.join(timeout=10)
    assert not a.is_alive() and not b.is_alive()
    assert done["A"].status_code == 200 and done["B"].status_code == 200  # type: ignore[union-attr]
    assert fake.order == ["pending", "active"]
    current = subs.get_current_subscription(USER)
    assert current.status == "active"
    assert current.billing_period_end == _ts(NOV)
    assert current.provider_metadata.get("last_charge_event_id") == "pgb_B"
    # The lock is transaction-scoped: nothing is left held afterwards.
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 872013"
        ).fetchone()
    assert int(row[0]) == 0


def test_b03_late_event_for_superseded_row_leaves_the_current_row_untouched(pool, clean):
    subs = clean
    old = subs.create_subscription_record(
        USER, tier="plus", status="cancelled", provider_subscription_id="sub_pg_old",
        provider_plan_id="plan_plus", provider_customer_id="cust_1",
        billing_period_start=_ts(SEP), billing_period_end=_ts(OCT), is_current=False,
    )
    new = subs.create_subscription_record(
        USER, tier="pro", status="active", provider_subscription_id="sub_pg_new",
        provider_plan_id="plan_pro", provider_customer_id="cust_1",
        billing_period_start=_ts(OCT), billing_period_end=_ts(NOV), is_current=True,
    )
    fake = FakeProvider()
    fake.status = "active"
    fake.plan_id = "plan_plus"
    processor = _processor(pool, fake)
    for event_name, event_id in (("subscription.activated", "pgb_old_1"), ("subscription.charged", "pgb_old_2")):
        raw = _raw(_event_payload(event_name, sub_id="sub_pg_old"))
        result = processor.process_delivery(raw, _sign_body(raw, WHSEC), event_id)
        assert result.status_code == 200 and result.processing_status == "processed"

    current = subs.get_current_subscription(USER)
    assert current.id == new.id
    assert (current.tier, current.status, current.is_current) == ("pro", "active", True)
    assert current.provider_subscription_id == "sub_pg_new"
    assert current.billing_period_end == _ts(NOV)
    assert "last_charge_event_id" not in current.provider_metadata
    archived = subs.get_subscription_by_provider_id("sub_pg_old")
    assert archived.id == old.id and archived.is_current is False
    assert archived.status == "active" and archived.provider_metadata.get("last_charge_event_id") == "pgb_old_2"
    assert sum(1 for row in subs.list_subscription_history(USER) if row.is_current) == 1


def test_b02_webhook_and_admin_reconcile_finish_with_a_two_connection_pool(pool, clean):
    """B1-B02 (reviewer): a webhook delivery and an admin reconciliation compete
    for the same subscription on a pool of exactly two connections. Neither may
    hold a pooled connection while waiting for the per-subscription lock — the
    other party needs that connection for its own reads and writes — so both
    must finish within the timeout and the row must end at the latest provider
    state. A nested checkout (lock connection + working connection per party)
    would exhaust the pool and deadlock here."""

    from psycopg_pool import ConnectionPool

    subs_seed = clean
    subs_seed.create_subscription_record(
        USER, tier="plus", status="active", provider_subscription_id="sub_pg_2",
        provider_plan_id="plan_plus", provider_customer_id="cust_1",
        billing_period_start=_ts(SEP), billing_period_end=_ts(OCT),
    )
    small = ConnectionPool(conninfo=PG_URL, min_size=1, max_size=2, open=True, timeout=5.0)
    try:
        fake = _TruthProvider()
        fake.status = "pending"      # older truth, answered to the webhook (A)
        fake.current_end = OCT
        fake.hold_for = "A"
        subs = PostgresSubscriptionRepository(small)
        events = PostgresWebhookEventRepository(small)
        service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)
        processor = WebhookProcessor(
            events=events, subscriptions=subs, service=service,
            secrets=WebhookSecrets(current=WHSEC, previous=None), charges=None,
        )
        done: dict[str, object] = {}
        errors: list[str] = []

        def webhook():
            try:
                raw = _raw(_event_payload("subscription.pending", sub_id="sub_pg_2"))
                done["webhook"] = processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_two_A")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"webhook: {exc!r}")

        def admin():
            try:
                done["admin"] = service.reconcile_current(USER)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"admin: {exc!r}")

        a = threading.Thread(target=webhook)
        a.start()
        assert fake.entered.wait(timeout=5)       # A holds the lock, inside its GET
        with fake._lock:
            fake.status = "active"                # provider moves on
            fake.current_end = NOV
        b = threading.Thread(target=admin)
        b.start()
        b.join(timeout=0.5)
        assert b.is_alive()                       # B waits for the lock, not overtaking
        fake.release.set()
        a.join(timeout=15)
        b.join(timeout=15)
        assert not a.is_alive() and not b.is_alive(), "a party did not finish: pool deadlock"
        assert errors == [], errors
        assert done["webhook"].status_code == 200  # type: ignore[union-attr]
        assert fake.order == ["pending", "active"]
        current = subs.get_current_subscription(USER)
        assert current.status == "active"
        assert current.billing_period_end == _ts(NOV)
        assert done["admin"].status == "active"  # type: ignore[union-attr]
        with small.connection() as conn:
            row = conn.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 872013"
            ).fetchone()
        assert int(row[0]) == 0
    finally:
        small.close()


# --------------------------------------------------------------------------- #
# M8-Rb batch Rb-1a (plan R14, M-9) on real Postgres
# --------------------------------------------------------------------------- #
from datetime import timedelta  # noqa: E402

from constitution_memorizer.subscriptions import repository as _subscription_repository  # noqa: E402
from constitution_memorizer.subscriptions.charge_postgres import PostgresChargeRepository  # noqa: E402
from constitution_memorizer.subscriptions.errors import (  # noqa: E402
    SubscriptionNetworkError,
    WebhookClaimLost,
)
from constitution_memorizer.subscriptions.repository import ReconciliationBusy  # noqa: E402
from constitution_memorizer.subscriptions.webhooks import (  # noqa: E402
    ERROR_NO_REPLAY_REFERENCE,
    EVENT_CLAIM_LEASE,
)
from tests.test_subscription_webhooks import (  # noqa: E402
    _charged_payload,
    _invoice,
    _payment,
)


class _Crash(BaseException):
    """The process died here. Nothing in the application catches this."""


class _BillingProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.cancels: list[str] = []
        self.updates: list[str] = []

    def verify_checkout_signature(self, *, payment_id, subscription_id, signature) -> bool:
        return signature == "sig-ok"

    def cancel_subscription(self, subscription_id, *, cancel_at_cycle_end=True):
        self.cancels.append(subscription_id)
        return _sub(subscription_id, self.plan_id, "active")

    def update_subscription_plan(self, subscription_id, *, plan_id, schedule_change_at):
        self.updates.append(plan_id)
        return _sub(subscription_id, plan_id, "active")


@pytest.fixture()
def clean_rb1a(pool, clean):
    with pool.connection() as conn:
        conn.execute("DELETE FROM subscription_charge WHERE provider_payment_id LIKE 'pgb_%%'")
        conn.commit()
    return clean


def _full_processor(pool, fake):
    subs = PostgresSubscriptionRepository(pool)
    events = PostgresWebhookEventRepository(pool)
    charges = PostgresChargeRepository(pool)
    service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)
    processor = WebhookProcessor(
        events=events,
        subscriptions=subs,
        service=service,
        secrets=WebhookSecrets(current=WHSEC, previous=None),
        charges=charges,
    )
    return processor, events, charges


def _age_pg(pool, event_id: str) -> None:
    with pool.connection() as conn:
        conn.execute(
            "UPDATE subscription_webhook_event SET updated_at = now() - %s "
            "WHERE provider_event_id = %s",
            (EVENT_CLAIM_LEASE + timedelta(minutes=5), event_id),
        )
        conn.commit()


def _seed_pg(subs, sub_id: str, *, status: str = "active"):
    return subs.create_subscription_record(
        USER, tier="plus", status=status, provider_subscription_id=sub_id,
        provider_plan_id="plan_plus", provider_customer_id="cust_1",
        billing_period_start=_ts(SEP), billing_period_end=_ts(OCT),
    )


def _abandon_charge(pool, fake, sub_id: str, event_id: str, payment_id: str):
    """A ``charged`` delivery whose handler dies inside its first provider call."""

    processor, events, charges = _full_processor(pool, fake)
    fake.status = "active"
    fake.current_start, fake.current_end = OCT, NOV
    fake.payments[payment_id] = _payment(payment_id, invoice_id=f"inv_{payment_id}")
    fake.invoices[f"inv_{payment_id}"] = _invoice(
        f"inv_{payment_id}", sub_id=sub_id, payment_id=payment_id, start=OCT, end=NOV
    )
    raw = _raw(_charged_payload(payment_id=payment_id, invoice_id=f"inv_{payment_id}", sub_id=sub_id))
    fake.fetch_error = _Crash()
    with pytest.raises(_Crash):
        processor.process_delivery(raw, _sign_body(raw, WHSEC), event_id)
    fake.fetch_error = None
    return processor, events, charges, raw


def test_rb1a_migration_0029_columns_exist_and_keep_the_identifiers(pool, clean_rb1a):
    events = PostgresWebhookEventRepository(pool)
    assert events.has_reference_columns() is True
    event, owned = events.reserve_event(
        provider_event_id="pgb_refs",
        event_name="subscription.charged",
        payload_sha256="aa",
        provider_subscription_id="sub_pg_refs",
        provider_payment_id="pgb_pay_refs",
    )
    assert owned is True
    assert (event.provider_payment_id, event.provider_dispute_id) == ("pgb_pay_refs", None)
    with pool.connection() as conn:
        nullable = conn.execute(
            "SELECT column_name, is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'subscription_webhook_event' "
            "AND column_name IN ('provider_payment_id', 'provider_dispute_id') ORDER BY 1"
        ).fetchall()
    assert [tuple(row) for row in nullable] == [
        ("provider_dispute_id", "YES", "text"),
        ("provider_payment_id", "YES", "text"),
    ]


def test_rb1a_claim_is_one_compare_and_set_and_outcomes_need_the_claim(pool, clean_rb1a):
    events = PostgresWebhookEventRepository(pool)
    first, _ = events.reserve_event(
        provider_event_id="pgb_cas", event_name="subscription.charged", payload_sha256="aa"
    )
    assert events.list_stale_processing(stale_before=first.updated_at - timedelta(seconds=1)) == []
    _age_pg(pool, "pgb_cas")
    listed = events.list_stale_processing(
        stale_before=datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    )
    assert [e.provider_event_id for e in listed if e.provider_event_id == "pgb_cas"] == ["pgb_cas"]

    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    winner = events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)
    # Even with the winner's claim as old as the lease again, the attempt both
    # callers read is no longer the row's.
    _age_pg(pool, "pgb_cas")
    loser = events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)
    assert winner is not None and winner.attempt_count == 2
    assert loser is None

    with pytest.raises(WebhookClaimLost):
        events.mark_event_status(first.id, "failed", error_code="internal", expected_attempt=1)
    assert events.get_event_by_provider_event_id("pgb_cas").processing_status == "processing"
    events.mark_event_status(first.id, "processed", expected_attempt=2)
    with pytest.raises(WebhookClaimLost):
        events.mark_event_status(first.id, "failed", expected_attempt=2)
    assert events.get_event_by_provider_event_id("pgb_cas").processing_status == "processed"
    # A finished event cannot be claimed at all, however old its last write.
    _age_pg(pool, "pgb_cas")
    assert events.claim_stale(first.id, expected_attempt=2, stale_before=stale_before) is None


def test_rb1a_a_claim_renewed_after_the_scan_is_not_taken_over(pool, clean_rb1a):
    """Found on review, 2026-12-04. At the store: a scanner lists an abandoned
    event; the worker that holds it at that attempt puts it off — same status,
    same attempt, lease restarted; the scanner's takeover must then fail,
    because the lease is part of the compare-and-set."""

    events = PostgresWebhookEventRepository(pool)
    first, _ = events.reserve_event(
        provider_event_id="pgb_put_off", event_name="subscription.charged", payload_sha256="aa"
    )
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    # A claim inside its lease is its owner's, whatever the caller read.
    assert events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before) is None
    _age_pg(pool, "pgb_put_off")
    seen = [
        e
        for e in events.list_stale_processing(stale_before=stale_before)
        if e.provider_event_id == "pgb_put_off"
    ]
    assert [(e.processing_status, e.attempt_count) for e in seen] == [("processing", 1)]  # the scan

    events.mark_event_status(first.id, "processing", error_code="provider", expected_attempt=1)
    renewed = events.get_event_by_provider_event_id("pgb_put_off")
    assert (renewed.processing_status, renewed.attempt_count) == ("processing", 1)
    assert renewed.updated_at > stale_before  # only the lease moved

    taken = events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)

    assert taken is None
    after = events.get_event_by_provider_event_id("pgb_put_off")
    assert (after.processing_status, after.attempt_count, after.last_error_code) == (
        "processing", 1, "provider",
    )
    assert after.updated_at == renewed.updated_at
    # A lease later it is abandoned again, and is taken.
    _age_pg(pool, "pgb_put_off")
    again = events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)
    assert again is not None and again.attempt_count == 2


def test_rb1a_a_reclaim_pass_leaves_an_event_whose_lease_was_renewed_after_it_listed_it(
    pool, clean_rb1a
):
    """The same sequence with two real passes on two connections: the holder is
    slow, its claim runs out, the scanner lists the event, the holder puts it
    off, the scanner tries to take what it listed — and gets nothing."""

    subs = clean_rb1a
    _seed_pg(subs, "sub_pg_r3")
    fake = FakeProvider()
    holder, events, _charges, _raw_body = _abandon_charge(
        pool, fake, "sub_pg_r3", "pgb_renewed", "pgb_pay_3"
    )
    _age_pg(pool, "pgb_renewed")
    fetches_before = len(fake.fetches)
    scanner_has_listed = threading.Event()
    holder_has_put_it_off = threading.Event()
    scanned: list = []
    errors: list[str] = []

    def scanner():
        try:
            processor, scanner_events, _c = _full_processor(pool, fake)
            real_list = scanner_events.list_stale_processing

            def listed(**kwargs):
                rows = [e for e in real_list(**kwargs) if e.provider_event_id == "pgb_renewed"]
                scanner_has_listed.set()
                if not holder_has_put_it_off.wait(timeout=10):
                    raise AssertionError("the holder never put the event off")
                return rows

            scanner_events.list_stale_processing = listed
            scanned.append(processor.reclaim_abandoned())
        except BaseException as exc:  # noqa: BLE001
            errors.append(repr(exc))

    thread = threading.Thread(target=scanner)
    calls = {"n": 0}

    def slow_then_down(subscription_id: str):
        fake.fetches.append(subscription_id)
        calls["n"] += 1
        if calls["n"] == 1:
            _age_pg(pool, "pgb_renewed")  # the holder has been in this call longer than the lease
            thread.start()
            assert scanner_has_listed.wait(timeout=10)
        raise SubscriptionNetworkError("down")

    fake.fetch_subscription = slow_then_down
    put_off = holder.reclaim_abandoned()
    renewed = events.get_event_by_provider_event_id("pgb_renewed")
    holder_has_put_it_off.set()
    thread.join(timeout=20)
    assert not thread.is_alive()

    assert errors == [], errors
    assert (put_off.deferred, put_off.problem) == (1, 0)
    assert (renewed.processing_status, renewed.attempt_count, renewed.last_error_code) == (
        "processing", 2, "provider",
    )
    assert [(s.examined, s.lost, s.completed, s.deferred, s.problem) for s in scanned] == [
        (1, 1, 0, 0, 0)
    ]
    after = events.get_event_by_provider_event_id("pgb_renewed")
    assert (after.processing_status, after.attempt_count, after.last_error_code) == (
        "processing", 2, "provider",
    )
    assert after.updated_at == renewed.updated_at  # the row was not touched again
    assert len(fake.fetches) == fetches_before + 1  # the holder's one call; the scanner made none
    assert fake.payment_fetches == []
    with pool.connection() as conn:
        held = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 872013"
        ).fetchone()
    assert int(held[0]) == 0


def test_rb1a_a_redelivery_takes_an_expired_claim_and_not_one_renewed_after_it_read_the_row(
    pool, clean_rb1a
):
    """The other caller of the takeover, on Postgres: a redelivery that meets a
    claim whose lease has run out. If the reclaim holding the event puts it off
    between the redelivery's read and its takeover, the redelivery owns nothing;
    otherwise it takes the event and completes it."""

    subs = clean_rb1a
    row = _seed_pg(subs, "sub_pg_r4")
    fake = FakeProvider()
    processor, events, charges, raw = _abandon_charge(
        pool, fake, "sub_pg_r4", "pgb_redelivered", "pgb_pay_4"
    )
    _age_pg(pool, "pgb_redelivered")
    first = events.get_event_by_provider_event_id("pgb_redelivered")
    held = events.claim_stale(
        first.id, expected_attempt=1, stale_before=datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    )
    assert held is not None and held.attempt_count == 2
    _age_pg(pool, "pgb_redelivered")  # the reclaim holding it is slow: its claim has run out
    real_claim = events.claim_stale
    put_off = []

    def put_off_first(event_id, **kwargs):
        put_off.append(
            events.mark_event_status(
                event_id, "processing", error_code="provider", expected_attempt=2
            )
        )
        return real_claim(event_id, **kwargs)

    events.claim_stale = put_off_first
    fetches = len(fake.fetches)

    again = processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_redelivered")

    assert len(put_off) == 1  # the redelivery did reach the takeover
    assert (again.status_code, again.owned) == (200, False)
    assert len(fake.fetches) == fetches
    kept = events.get_event_by_provider_event_id("pgb_redelivered")
    assert (kept.processing_status, kept.attempt_count, kept.last_error_code) == (
        "processing", 2, "provider",
    )
    assert kept.updated_at == put_off[0].updated_at
    assert charges.get_charge_by_payment_id("pgb_pay_4") is None

    events.claim_stale = real_claim
    _age_pg(pool, "pgb_redelivered")
    taken = processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_redelivered")
    assert (taken.status_code, taken.owned, taken.processing_status) == (200, True, "processed")
    assert events.get_event_by_provider_event_id("pgb_redelivered").attempt_count == 3
    charge = charges.get_charge_by_payment_id("pgb_pay_4")
    assert charge is not None and charge.user_subscription_id == row.id


def _taken_by_another_worker_pg(pool, event_id: str):
    """A lease passes, and another worker takes the event over as a reclaim
    pass does — it lists the event, then claims it — and is still at work."""

    _age_pg(pool, event_id)
    events = PostgresWebhookEventRepository(pool)
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    (listed,) = [
        e
        for e in events.list_stale_processing(stale_before=stale_before)
        if e.provider_event_id == event_id
    ]
    taken = events.claim_stale(
        listed.id, expected_attempt=listed.attempt_count, stale_before=stale_before
    )
    assert taken is not None
    return taken


def _stored_claim(pool, event_id: str) -> tuple:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT processing_status, attempt_count, updated_at, provider_payment_id, "
            "provider_dispute_id FROM subscription_webhook_event WHERE provider_event_id = %s",
            (event_id,),
        ).fetchone()
    return tuple(row)


class _HeldUpPool:
    """A worker's pool. Once ``meanwhile`` is set, the worker is held up as soon
    as the connection it is using is given back — its statement committed — and
    ``meanwhile`` is what happens to the database before it runs again."""

    def __init__(self, pool) -> None:
        self._pool = pool
        self.meanwhile = None
        self.held_up = 0

    @contextmanager
    def connection(self, *args, **kwargs):
        with self._pool.connection(*args, **kwargs) as conn:
            yield conn
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile is not None:
            self.held_up += 1
            meanwhile()

    def __getattr__(self, name):
        return getattr(self._pool, name)


@pytest.mark.parametrize("claim", ["first delivery", "retry of a failed event", "takeover"])
def test_rb1a_a_claimer_held_up_after_its_claim_holds_the_attempt_it_wrote(
    pool, clean_rb1a, claim
):
    """On Postgres each claim is one statement that returns what it wrote.
    Pinned here, so that it stays so: a worker held up for longer than the
    lease straight after its claim is committed, while another worker takes
    the event, comes back holding its own attempt — and is refused the outcome,
    which the worker that holds the event is not."""

    other = PostgresWebhookEventRepository(pool)
    held_up = _HeldUpPool(pool)
    mine = PostgresWebhookEventRepository(held_up)
    # Asked once per process, before any claim: not the statement under test.
    assert mine.has_reference_columns() is True
    delivery = dict(
        provider_event_id="pgb_held_up", event_name="subscription.charged", payload_sha256="aa"
    )
    wrote = 1
    if claim != "first delivery":
        first, _owned = other.reserve_event(**delivery)
        if claim == "retry of a failed event":
            other.mark_event_status(first.id, "failed", error_code="provider", expected_attempt=1)
        else:
            _age_pg(pool, "pgb_held_up")
        wrote = 2
    theirs: list = []
    held_up.meanwhile = lambda: theirs.append(_taken_by_another_worker_pg(pool, "pgb_held_up"))

    if claim == "first delivery":
        held, owned = mine.reserve_event(**delivery)
    elif claim == "retry of a failed event":
        held = mine.claim_failed_for_retry("pgb_held_up")
        owned = held is not None
    else:
        held = mine.claim_stale(
            first.id,
            expected_attempt=1,
            stale_before=datetime.now(timezone.utc) - EVENT_CLAIM_LEASE,
        )
        owned = held is not None

    assert (held_up.held_up, len(theirs)) == (1, 1)  # the sequence did happen
    assert owned is True
    assert (held.processing_status, held.attempt_count) == ("processing", wrote)
    assert theirs[0].attempt_count == wrote + 1
    with pytest.raises(WebhookClaimLost):
        mine.mark_event_status(held.id, "processed", expected_attempt=held.attempt_count)
    assert _stored_claim(pool, "pgb_held_up")[:3] == (
        "processing", wrote + 1, theirs[0].updated_at,
    )  # untouched since the other worker's claim
    done = other.mark_event_status(
        theirs[0].id, "processed", expected_attempt=theirs[0].attempt_count
    )
    assert (done.processing_status, done.attempt_count) == ("processed", wrote + 1)


def test_rb1a_filling_the_references_keeps_the_callers_own_claim(pool, clean_rb1a):
    """Found by an independent read of the takeover code on 2026-12-04. The
    claims return what they wrote, but ``fill_references`` — the statement
    after a redelivery's claim — gave back the row as it was by then: another
    worker's attempt, if the caller had been held up for a lease in between.
    It gives back the event it was given, with the two identifiers as the row
    now holds them."""

    events = PostgresWebhookEventRepository(pool)
    first, _owned = events.reserve_event(
        provider_event_id="pgb_fill",
        event_name="payment.dispute.created",
        payload_sha256="aa",
        provider_payment_id="pgb_pay_first",
    )
    _age_pg(pool, "pgb_fill")
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    mine = events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)
    _age_pg(pool, "pgb_fill")  # held up for a lease …
    theirs = events.claim_stale(first.id, expected_attempt=2, stale_before=stale_before)
    assert (mine.attempt_count, theirs.attempt_count) == (2, 3)  # … and the event is taken

    filled = events.fill_references(
        mine, provider_payment_id="pgb_pay_other", provider_dispute_id="pgb_disp_1"
    )

    # The caller's own claim, the dispute it brought, and the payment the row
    # already had: an identifier is never overwritten.
    assert filled == replace(mine, provider_dispute_id="pgb_disp_1")
    assert (filled.attempt_count, filled.provider_payment_id) == (2, "pgb_pay_first")
    assert _stored_claim(pool, "pgb_fill") == (
        "processing", 3, theirs.updated_at, "pgb_pay_first", "pgb_disp_1",
    )  # the claim on the row is not touched
    with pytest.raises(WebhookClaimLost):
        events.mark_event_status(filled.id, "processed", expected_attempt=filled.attempt_count)
    # Nothing to fill: the event comes back as it was given.
    assert events.fill_references(mine) is mine


@pytest.mark.parametrize("found", ["failed", "abandoned"])
def test_rb1a_a_redelivery_held_up_before_its_references_cannot_finish_an_event_another_took(
    pool, clean_rb1a, found
):
    """The same through the processor, for the two ways a redelivery claims.
    It is held up for a lease between its claim and the statement that keeps
    the identifiers it brought, and another worker takes the event. It goes on
    to do its work — it cannot know yet — and is refused the outcome: not
    acknowledged. The row is the other worker's, whose outcome is accepted."""

    subs = clean_rb1a
    _seed_pg(subs, "sub_pg_c1")
    fake = FakeProvider()
    processor, events, _charges, raw = _abandon_charge(
        pool, fake, "sub_pg_c1", "pgb_held", "pgb_pay_c1"
    )
    first = events.get_event_by_provider_event_id("pgb_held")
    if found == "failed":
        events.mark_event_status(first.id, "failed", error_code="provider", expected_attempt=1)
    else:
        _age_pg(pool, "pgb_held")
    real_fill = events.fill_references
    theirs: list = []

    def held_up_before_the_references(event, **references):
        theirs.append(_taken_by_another_worker_pg(pool, "pgb_held"))
        return real_fill(event, **references)

    events.fill_references = held_up_before_the_references

    late = processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_held")

    assert len(theirs) == 1  # the redelivery did claim, and was then held up
    assert theirs[0].attempt_count == 3
    assert (late.status_code, late.owned) == (503, False)  # not acknowledged
    assert _stored_claim(pool, "pgb_held") == (
        "processing", 3, theirs[0].updated_at, "pgb_pay_c1", None,
    )  # untouched since the other worker's claim
    done = events.mark_event_status(theirs[0].id, "processed", expected_attempt=3)
    assert (done.processing_status, done.attempt_count) == ("processed", 3)
    with pool.connection() as conn:
        locks = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 872013"
        ).fetchone()
    assert int(locks[0]) == 0


def test_rb1a_crash_is_recovered_by_the_reclaim_pass_alone(pool, clean_rb1a):
    subs = clean_rb1a
    row = _seed_pg(subs, "sub_pg_r1")
    fake = FakeProvider()
    processor, events, charges, _raw_body = _abandon_charge(
        pool, fake, "sub_pg_r1", "pgb_lost", "pgb_pay_1"
    )
    assert events.get_event_by_provider_event_id("pgb_lost").processing_status == "processing"
    assert subs.get_current_subscription(USER).billing_period_end == _ts(OCT)
    assert processor.reclaim_abandoned().completed == 0  # inside the lease

    # The provider is unreachable at the first reclaim: the claim is kept, the
    # event is not marked failed, and the next pass comes a lease later.
    _age_pg(pool, "pgb_lost")
    fake.fetch_error = SubscriptionNetworkError("down")
    put_off = processor.reclaim_abandoned()
    assert (put_off.deferred, put_off.problem) == (1, 0)
    kept = events.get_event_by_provider_event_id("pgb_lost")
    assert (kept.processing_status, kept.attempt_count, kept.last_error_code) == (
        "processing", 2, "provider",
    )
    assert processor.reclaim_abandoned().examined == 0
    fake.fetch_error = None

    _age_pg(pool, "pgb_lost")
    summary = processor.reclaim_abandoned()

    assert summary.completed >= 1
    done = events.get_event_by_provider_event_id("pgb_lost")
    assert (done.processing_status, done.attempt_count, done.last_error_code) == (
        "processed", 3, None,
    )
    assert subs.get_current_subscription(USER).billing_period_end == _ts(NOV)
    charge = charges.get_charge_by_payment_id("pgb_pay_1")
    assert charge is not None and charge.user_subscription_id == row.id
    assert (charge.billing_period_start, charge.billing_period_end) == (_ts(OCT), _ts(NOV))
    with pool.connection() as conn:
        held = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 872013"
        ).fetchone()
    assert int(held[0]) == 0


def test_rb1a_two_reclaim_passes_at_once_process_the_event_exactly_once(pool, clean_rb1a):
    subs = clean_rb1a
    row = _seed_pg(subs, "sub_pg_r2")
    fake = FakeProvider()
    _abandon_charge(pool, fake, "sub_pg_r2", "pgb_race", "pgb_pay_2")
    _age_pg(pool, "pgb_race")
    fetches_before = len(fake.fetches)
    both_have_listed = threading.Barrier(2, timeout=5)
    outcomes: list = []
    errors: list[str] = []

    def worker():
        try:
            processor, events, _charges = _full_processor(pool, fake)
            real_list = events.list_stale_processing

            def listed(**kwargs):
                rows = [e for e in real_list(**kwargs) if e.provider_event_id == "pgb_race"]
                both_have_listed.wait()
                return rows

            events.list_stale_processing = listed
            outcomes.append(processor.reclaim_abandoned())
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()

    assert errors == [], errors
    assert sorted((o.completed, o.lost) for o in outcomes) == [(0, 1), (1, 0)]
    assert len(fake.fetches) == fetches_before + 1
    assert fake.payment_fetches == ["pgb_pay_2"]
    events = PostgresWebhookEventRepository(pool)
    done = events.get_event_by_provider_event_id("pgb_race")
    assert (done.processing_status, done.attempt_count) == ("processed", 2)
    with pool.connection() as conn:
        count = conn.execute(
            "SELECT count(*) FROM subscription_charge WHERE user_subscription_id = %s", (row.id,)
        ).fetchone()
    assert int(count[0]) == 1


def test_rb1a_a_database_before_0029_keeps_working_without_the_references(pool, clean_rb1a):
    """Nothing applies migrations on deploy. With the two columns absent the
    application must run as before: events are reserved and processed, and an
    abandoned ``charged`` event is left as a problem event, never marked done."""

    subs = clean_rb1a
    _seed_pg(subs, "sub_pg_old_schema")
    with pool.connection() as conn:
        conn.execute("ALTER TABLE subscription_webhook_event DROP COLUMN provider_payment_id")
        conn.execute("ALTER TABLE subscription_webhook_event DROP COLUMN provider_dispute_id")
        conn.commit()
    try:
        fake = FakeProvider()
        processor, events, charges, raw = _abandon_charge(
            pool, fake, "sub_pg_old_schema", "pgb_old_schema", "pgb_pay_3"
        )
        assert events.has_reference_columns() is False
        stored = events.get_event_by_provider_event_id("pgb_old_schema")
        assert (stored.processing_status, stored.provider_payment_id) == ("processing", None)

        _age_pg(pool, "pgb_old_schema")
        summary = processor.reclaim_abandoned()

        assert summary.problem >= 1
        left = events.get_event_by_provider_event_id("pgb_old_schema")
        assert (left.processing_status, left.last_error_code) == ("failed", ERROR_NO_REPLAY_REFERENCE)
        assert subs.get_current_subscription(USER).billing_period_end == _ts(NOV)  # reconciled
        assert charges.get_charge_by_payment_id("pgb_pay_3") is None
        # The provider's redelivery carries the payment and completes it.
        again = processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_old_schema")
        assert (again.status_code, again.processing_status) == (200, "processed")
        assert charges.get_charge_by_payment_id("pgb_pay_3") is not None
    finally:
        with pool.connection() as conn:
            conn.execute(
                "ALTER TABLE subscription_webhook_event "
                "ADD COLUMN IF NOT EXISTS provider_payment_id TEXT"
            )
            conn.execute(
                "ALTER TABLE subscription_webhook_event "
                "ADD COLUMN IF NOT EXISTS provider_dispute_id TEXT"
            )
            conn.commit()


def test_rb1a_billing_actions_run_under_the_lock_on_a_one_connection_pool(pool, clean_rb1a):
    """M-9. Cancel, plan change and checkout completion hold the advisory lock
    and do all their reads and writes on the lock's own connection: with a
    pool of exactly one connection a second checkout would never return."""

    from psycopg_pool import ConnectionPool

    seed = clean_rb1a
    row = _seed_pg(seed, "sub_pg_one")
    single = ConnectionPool(conninfo=PG_URL, min_size=1, max_size=1, open=True, timeout=3.0)
    try:
        subs = PostgresSubscriptionRepository(single)
        fake = _BillingProvider()
        fake.status = "active"
        service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)

        upgraded = service.change_plan(USER, "pro")
        assert (upgraded.tier, fake.updates) == ("pro", ["plan_pro"])
        cancelled = service.cancel_at_cycle_end(USER)
        assert cancelled.cancel_at_period_end is True and fake.cancels == ["sub_pg_one"]
        completed = service.complete_checkout(
            USER,
            razorpay_payment_id="pgb_pay_one",
            razorpay_subscription_id="sub_pg_one",
            razorpay_signature="sig-ok",
        )
        assert completed.id == row.id
        assert completed.provider_metadata.get("verified_payment_id") == "pgb_pay_one"
        with single.connection() as conn:
            held = conn.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = 872013"
            ).fetchone()
        assert int(held[0]) == 0
    finally:
        single.close()


def test_rb1a_a_billing_action_is_refused_while_the_subscription_is_being_reconciled(
    pool, clean_rb1a, monkeypatch
):
    subs = clean_rb1a
    _seed_pg(subs, "sub_pg_busy")
    fake = _BillingProvider()
    service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)
    holder = PostgresSubscriptionRepository(pool)
    entered, release = threading.Event(), threading.Event()

    def hold():
        with holder.serialize_subscription("sub_pg_busy"):
            entered.set()
            release.wait(timeout=10)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert entered.wait(timeout=5)
        monkeypatch.setattr(_subscription_repository, "RECONCILE_LOCK_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(
            "constitution_memorizer.subscriptions.postgres.RECONCILE_LOCK_TIMEOUT_SECONDS", 0.2
        )
        before = subs.get_current_subscription(USER)
        for action in (
            lambda: service.cancel_at_cycle_end(USER),
            lambda: service.change_plan(USER, "pro"),
        ):
            with pytest.raises(ReconciliationBusy):
                action()
        assert (fake.cancels, fake.updates) == ([], [])
        assert subs.get_current_subscription(USER) == before
    finally:
        release.set()
        thread.join(timeout=10)
    assert service.cancel_at_cycle_end(USER).cancel_at_period_end is True


def test_rb1a_delivery_and_reclaim_never_nest_a_checkout_on_a_two_connection_pool(
    pool, clean_rb1a
):
    """The schema check of the event repository is made before a connection is
    taken, never while one is held. A fresh repository on a pool of two — one
    connection for the per-subscription lock, one for the event row — must
    serve a delivery that names a payment and then a reclaim pass. (Found on
    2026-12-02 by ``test_b02_webhook_and_admin_reconcile_finish_with_a_two_connection_pool``.)"""

    from psycopg_pool import ConnectionPool

    subs_seed = clean_rb1a
    _seed_pg(subs_seed, "sub_pg_two")
    small = ConnectionPool(conninfo=PG_URL, min_size=1, max_size=2, open=True, timeout=3.0)
    try:
        fake = FakeProvider()
        fake.status = "active"
        fake.current_start, fake.current_end = OCT, NOV
        fake.payments["pgb_pay_two"] = _payment("pgb_pay_two", invoice_id="inv_pgb_two")
        fake.invoices["inv_pgb_two"] = _invoice(
            "inv_pgb_two", sub_id="sub_pg_two", payment_id="pgb_pay_two", start=OCT, end=NOV
        )
        raw = _raw(
            _charged_payload(payment_id="pgb_pay_two", invoice_id="inv_pgb_two", sub_id="sub_pg_two")
        )
        processor, events, charges = _full_processor(small, fake)  # schema not yet asked
        delivered = processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_two_live")
        assert (delivered.status_code, delivered.processing_status) == (200, "processed")
        assert events.get_event_by_provider_event_id("pgb_two_live").attempt_count == 1

        # A second, abandoned event, reclaimed by a repository that has not
        # asked about the schema either.
        fake.fetch_error = _Crash()
        with pytest.raises(_Crash):
            processor.process_delivery(raw, _sign_body(raw, WHSEC), "pgb_two_lost")
        fake.fetch_error = None
        _age_pg(small, "pgb_two_lost")
        fresh, fresh_events, _charges = _full_processor(small, fake)
        summary = fresh.reclaim_abandoned()
        assert summary.completed >= 1
        assert fresh_events.get_event_by_provider_event_id("pgb_two_lost").processing_status == "processed"
        assert charges.get_charge_by_payment_id("pgb_pay_two") is not None
    finally:
        small.close()
