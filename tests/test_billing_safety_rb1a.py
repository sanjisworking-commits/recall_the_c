"""M8-Rb batch Rb-1a — billing safety that needs no provider observation.

Plan: ``docs/design/milestones/M8-Rb-plan.md`` (revision 3), rule R14 and the
races X2–X5, X11, X12; approved by the owner on 2026-12-02 as M-9 and M-13.

* **R14 / M-13** — a provider event that a handler began and did not finish is
  redone without a further delivery; one worker per abandoned event; an
  outcome is written only by the handler that still holds the claim.
* **M-9** — cancel, plan change and checkout completion decide and write under
  the per-subscription lock, on the row as it is once the lock is held.
* Safeguards of R9(e) pinned: no second subscription, by any path.

Every test runs against a mocked provider. Provider behaviour is NOT RUN here.
A "crash" is a ``BaseException`` that no handler in the application catches:
whatever the handler had not yet written stays unwritten, as when a process
dies.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from constitution_memorizer.subscriptions import repository as subscription_repository
from constitution_memorizer.subscriptions.charge_repository import SqliteChargeRepository
from constitution_memorizer.subscriptions.db import ensure_sqlite_schema
from constitution_memorizer.subscriptions.errors import (
    ChangePlanRequiredError,
    CheckoutInProgressError,
    SameTierChangeError,
    SubscriptionNetworkError,
    SubscriptionStateError,
    WebhookClaimLost,
)
from constitution_memorizer.subscriptions.reclaim import (
    OPPORTUNISTIC_RECLAIM_LIMIT,
    STARTUP_RECLAIM_LIMIT,
    reclaim_for_app,
    reclaim_quietly,
)
from constitution_memorizer.subscriptions.repository import (
    ReconciliationBusy,
    SqliteSubscriptionRepository,
    _process_local_reconcile_lock,
)
from constitution_memorizer.subscriptions.service import LIVE_STATUSES, SubscriptionService
from constitution_memorizer.subscriptions.webhook_repository import SqliteWebhookEventRepository
from constitution_memorizer.subscriptions.webhooks import (
    ERROR_ABANDONED,
    ERROR_NO_REPLAY_REFERENCE,
    EVENT_CLAIM_LEASE,
    EVENT_MAX_ATTEMPTS,
    WebhookProcessor,
)
from tests.test_playground_m11 import MEMBER, _admin_client, _csrf, _seed_member
from tests.test_subscription_lifecycle import _sign as _checkout_signature
from tests.test_subscription_webhooks import (
    KEY_ID,
    KEY_SECRET,
    NOV,
    OCT,
    PLAN_IDS,
    SEP,
    USER,
    WHSEC,
    FakeProvider,
    _charged_payload,
    _deliver_payload,
    _dispute,
    _dispute_payload,
    _event_payload,
    _file_sqlite,
    _http_client,
    _invoice,
    _payment,
    _post_webhook,
    _processor,
    _raw,
    _refund_payload,
    _seed_active,
    _secrets,
    _sign_body,
    _sub,
)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0029 = ROOT / "alembic" / "versions" / "20261202_0029_webhook_event_replay_refs.py"


class _Crash(BaseException):
    """The process died here. Nothing in the application catches this."""


class _Provider(FakeProvider):
    """The webhook tests' provider, plus the three calls the billing actions make."""

    def __init__(self) -> None:
        super().__init__()
        self.cancels: list[str] = []
        self.updates: list[tuple[str, str, str]] = []

    def verify_checkout_signature(self, *, payment_id, subscription_id, signature) -> bool:
        return signature == _checkout_signature(payment_id, subscription_id, KEY_SECRET)

    def cancel_subscription(self, subscription_id, *, cancel_at_cycle_end=True):
        self.cancels.append(subscription_id)
        return _sub(subscription_id, self.plan_id, "active")

    def update_subscription_plan(self, subscription_id, *, plan_id, schedule_change_at):
        self.updates.append((subscription_id, plan_id, schedule_change_at))
        return _sub(subscription_id, plan_id, "active")


def _ts(value: int) -> datetime:
    return datetime.fromtimestamp(value, tz=timezone.utc)


def _event(events, event_id: str):
    event = events.get_event_by_provider_event_id(event_id)
    assert event is not None, event_id
    return event


def _age(conn, event_id: str, *, by: timedelta = EVENT_CLAIM_LEASE + timedelta(minutes=5)) -> None:
    """Make the claim on an event as old as if it had been taken ``by`` ago."""

    claimed_at = (datetime.now(timezone.utc) - by).replace(microsecond=0)
    conn.execute(
        "UPDATE subscription_webhook_event SET updated_at = ? WHERE provider_event_id = ?",
        (claimed_at.isoformat(), event_id),
    )
    conn.commit()


def _dump(conn) -> dict[str, list[tuple]]:
    """Every row of every table, for before / after comparison by value."""

    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
    ]
    return {
        table: sorted(
            (tuple(row) for row in conn.execute(f'SELECT * FROM "{table}"')),
            key=repr,
        )
        for table in tables
    }


def _renewed(fake) -> None:
    """The provider's truth: renewed, paid through November, by pay_1 / inv_1."""

    fake.status = "active"
    fake.current_start = OCT
    fake.current_end = NOV
    fake.payments["pay_1"] = _payment()
    fake.invoices["inv_1"] = _invoice(start=OCT, end=NOV)


def _crash_in_delivery(processor, fake, payload: dict, event_id: str, *, at: str) -> None:
    """Deliver ``payload`` and let the process die inside the named provider call."""

    setattr(fake, at, _Crash())
    with pytest.raises(_Crash):
        _deliver_payload(processor, payload, event_id)
    setattr(fake, at, None)


@contextmanager
def _held_lock(monkeypatch, sub_id: str, *, timeout: float = 0.05):
    """Another reconciliation of ``sub_id`` is in progress for the whole block."""

    monkeypatch.setattr(subscription_repository, "RECONCILE_LOCK_TIMEOUT_SECONDS", timeout)
    lock = _process_local_reconcile_lock(sub_id)
    assert lock.acquire(timeout=1)
    try:
        yield
    finally:
        lock.release()


def _on_lock_entry(repo, action) -> None:
    """Run ``action`` once the per-subscription lock is held and before the
    locked code reads anything: the write of a provider event that finished
    just before this request got the lock."""

    real = repo.serialize_subscription

    @contextmanager
    def hooked(sub_id: str):
        with real(sub_id):
            action()
            yield

    repo.serialize_subscription = hooked


# --------------------------------------------------------------------------- #
# R14 — recovery without a further delivery
# --------------------------------------------------------------------------- #
def test_crash_before_any_write_is_recovered_by_the_reclaim_pass_alone():
    """X11. The handler dies after reserving the event and before writing
    anything. No further delivery ever arrives. The reclaim pass completes it."""

    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)  # stored period: September
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_lost", at="fetch_error")
    charges = SqliteChargeRepository(subs.conn)

    abandoned = _event(events, "evt_lost")
    assert abandoned.processing_status == "processing"
    assert abandoned.attempt_count == 1
    assert subs.get_current_subscription(USER).billing_period_end == _ts(OCT)  # stale
    assert charges.get_charge_by_payment_id("pay_1") is None

    # Inside the lease the claim may still be someone's live work: left alone.
    early = processor.reclaim_abandoned()
    assert (early.examined, early.completed) == (0, 0)
    assert _event(events, "evt_lost").attempt_count == 1

    _age(subs.conn, "evt_lost")
    summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.completed, summary.problem) == (1, 1, 0)
    done = _event(events, "evt_lost")
    assert done.processing_status == "processed"
    assert done.attempt_count == 2
    current = subs.get_current_subscription(USER)
    assert current.id == row.id
    assert current.billing_period_start == _ts(OCT)
    assert current.billing_period_end == _ts(NOV)
    assert current.provider_metadata.get("last_charge_event_id") == "evt_lost"
    charge = charges.get_charge_by_payment_id("pay_1")
    assert charge is not None
    assert charge.provider_invoice_id == "inv_1"
    assert charge.user_subscription_id == row.id
    assert (charge.billing_period_start, charge.billing_period_end) == (_ts(OCT), _ts(NOV))
    assert charge.payment_status == "captured"
    # The payment was read from the provider, not from a stored delivery.
    assert fake.payment_fetches == ["pay_1"]
    # Nothing is left to reclaim.
    assert processor.reclaim_abandoned().examined == 0


def test_crash_after_the_payment_record_and_before_the_event_is_marked_done():
    """The charge was written, then the process died. The reclaim finishes the
    event and the payment still has exactly one record."""

    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)
    _renewed(fake)
    real_mark = events.mark_event_status

    def die(*args, **kwargs):
        events.mark_event_status = real_mark
        raise _Crash()

    events.mark_event_status = die
    with pytest.raises(_Crash):
        _deliver_payload(processor, _charged_payload(), "evt_half")
    charges = SqliteChargeRepository(subs.conn)
    assert len(charges.list_charges_for_subscription(row.id)) == 1
    assert _event(events, "evt_half").processing_status == "processing"

    _age(subs.conn, "evt_half")
    summary = processor.reclaim_abandoned()

    assert summary.completed == 1
    assert _event(events, "evt_half").processing_status == "processed"
    assert len(charges.list_charges_for_subscription(row.id)) == 1
    assert subs.get_current_subscription(USER).billing_period_end == _ts(NOV)


def test_the_lease_is_measured_from_the_claim_and_is_fixed():
    """A claim is abandoned exactly when it is older than the lease — by the
    processor's clock, whatever happens in between."""

    conn, _subs, _events = (lambda c: (c, None, None))(sqlite3.connect(":memory:"))
    conn.row_factory = sqlite3.Row
    ensure_sqlite_schema(conn)
    clock = {"now": datetime.now(timezone.utc)}
    fake = FakeProvider()
    subs = SqliteSubscriptionRepository(conn)
    from constitution_memorizer.subscriptions.webhook_repository import (
        SqliteWebhookEventRepository,
    )

    events = SqliteWebhookEventRepository(conn)
    processor = WebhookProcessor(
        events=events,
        subscriptions=subs,
        service=SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID),
        secrets=_secrets(),
        charges=SqliteChargeRepository(conn),
        clock=lambda: clock["now"],
    )
    _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_lease", at="fetch_error")
    claimed_at = _event(events, "evt_lease").updated_at

    clock["now"] = claimed_at + EVENT_CLAIM_LEASE - timedelta(seconds=1)
    assert processor.reclaim_abandoned().examined == 0
    assert processor.reclaim_abandoned().examined == 0  # asking again changes nothing
    clock["now"] = claimed_at + EVENT_CLAIM_LEASE + timedelta(seconds=1)
    assert processor.reclaim_abandoned().completed == 1


def test_a_fresh_claim_is_acknowledged_and_left_to_its_owner():
    """A redelivery that meets a claim still inside its lease does no work and
    is acknowledged — safe now, because a dead owner's event is reclaimed."""

    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_fresh", at="fetch_error")
    fetches = len(fake.fetches)

    again = _deliver_payload(processor, _charged_payload(), "evt_fresh")

    assert again.status_code == 200
    assert again.owned is False
    assert len(fake.fetches) == fetches
    assert _event(events, "evt_fresh").attempt_count == 1


def test_a_redelivery_takes_over_a_claim_whose_lease_has_run_out():
    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_redeliver", at="fetch_error")
    _age(subs.conn, "evt_redeliver")

    again = _deliver_payload(processor, _charged_payload(), "evt_redeliver")

    assert again.status_code == 200
    assert again.owned is True
    assert again.processing_status == "processed"
    assert _event(events, "evt_redeliver").attempt_count == 2
    assert len(SqliteChargeRepository(subs.conn).list_charges_for_subscription(row.id)) == 1
    assert processor.reclaim_abandoned().examined == 0


def test_abandoned_refund_and_dispute_events_are_redone_from_their_identifiers():
    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    fake.invoices["inv_1"] = _invoice()
    _deliver_payload(processor, _charged_payload(), "evt_sep")
    charges = SqliteChargeRepository(subs.conn)

    fake.payments["pay_1"] = _payment(refund_status="full", amount_refunded=19900)
    _crash_in_delivery(
        processor, fake, _refund_payload("refund.processed"), "evt_refund", at="payment_error"
    )
    assert charges.get_charge_by_payment_id("pay_1").access_effect == "none"
    fake.disputes["disp_1"] = _dispute(status="lost")
    _crash_in_delivery(
        processor,
        fake,
        _dispute_payload("payment.dispute.lost"),
        "evt_dispute",
        at="dispute_error",
    )
    assert _event(events, "evt_refund").provider_payment_id == "pay_1"
    assert _event(events, "evt_dispute").provider_dispute_id == "disp_1"

    _age(subs.conn, "evt_refund")
    _age(subs.conn, "evt_dispute")
    summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.completed) == (2, 2)
    assert _event(events, "evt_refund").processing_status == "processed"
    assert _event(events, "evt_dispute").processing_status == "processed"
    charge = charges.get_charge_by_payment_id("pay_1")
    assert charge.refund_status == "full"
    assert charge.dispute_id == "disp_1"
    assert charge.dispute_status == "lost"
    assert charge.access_effect == "period_ended"


def test_an_abandoned_event_without_a_stored_payment_is_never_marked_done():
    """An event reserved before the reference columns existed. Its subscription
    row is reconciled; the event stays a problem event, open to a redelivery."""

    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)
    _renewed(fake)
    events.reserve_event(  # as the earlier code reserved it: no references
        provider_event_id="evt_old_row",
        event_name="subscription.charged",
        payload_sha256="aa",
        provider_subscription_id="sub_1",
    )
    events.reserve_event(
        provider_event_id="evt_old_refund", event_name="refund.processed", payload_sha256="bb"
    )
    _age(subs.conn, "evt_old_row")
    _age(subs.conn, "evt_old_refund")

    summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.completed, summary.problem) == (2, 0, 2)
    for event_id in ("evt_old_row", "evt_old_refund"):
        left = _event(events, event_id)
        assert left.processing_status == "failed"
        assert left.last_error_code == ERROR_NO_REPLAY_REFERENCE
    assert subs.get_current_subscription(USER).billing_period_end == _ts(NOV)  # reconciled
    assert SqliteChargeRepository(subs.conn).list_charges_for_subscription(row.id) == []
    assert fake.payment_fetches == []
    problems = {event.provider_event_id for event in events.list_recent_problem_events()}
    assert {"evt_old_row", "evt_old_refund"} <= problems
    # A redelivery carries the payment and completes it.
    again = _deliver_payload(processor, _charged_payload(), "evt_old_row")
    assert again.processing_status == "processed"
    assert SqliteChargeRepository(subs.conn).get_charge_by_payment_id("pay_1") is not None


def test_the_attempt_limit_leaves_a_problem_event_and_stops_retrying():
    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_stuck", at="fetch_error")
    subs.conn.execute(
        "UPDATE subscription_webhook_event SET attempt_count = ? WHERE provider_event_id = ?",
        (EVENT_MAX_ATTEMPTS, "evt_stuck"),
    )
    subs.conn.commit()
    _age(subs.conn, "evt_stuck")
    fetches = len(fake.fetches)

    summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.problem) == (1, 1)
    stuck = _event(events, "evt_stuck")
    assert stuck.processing_status == "failed"
    assert stuck.last_error_code == ERROR_ABANDONED
    assert len(fake.fetches) == fetches  # not tried again
    assert processor.reclaim_abandoned().examined == 0  # and not retried for ever
    assert "evt_stuck" in {e.provider_event_id for e in events.list_recent_problem_events()}


def test_a_provider_failure_during_reclaim_is_retried_by_a_later_pass():
    """A reclaim has no delivery to fall back on. If the provider cannot be
    reached it keeps its claim — the event is not marked failed — and a later
    pass completes it once the provider is back."""

    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_down", at="fetch_error")
    _age(subs.conn, "evt_down")
    fake.fetch_error = SubscriptionNetworkError("down")

    summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.deferred, summary.problem) == (1, 1, 0)
    kept = _event(events, "evt_down")
    assert (kept.processing_status, kept.attempt_count) == ("processing", 2)
    assert kept.last_error_code == "provider"  # why it was put off, visible on the row
    assert subs.get_current_subscription(USER).billing_period_end == _ts(OCT)  # untouched
    assert "evt_down" not in {e.provider_event_id for e in events.list_recent_problem_events()}
    # Putting it off restarted the lease: the next attempt is not immediate.
    assert processor.reclaim_abandoned().examined == 0

    fake.fetch_error = None
    _age(subs.conn, "evt_down")
    assert processor.reclaim_abandoned().completed == 1
    done = _event(events, "evt_down")
    assert (done.processing_status, done.last_error_code) == ("processed", None)
    assert subs.get_current_subscription(USER).billing_period_end == _ts(NOV)
    assert len(SqliteChargeRepository(subs.conn).list_charges_for_subscription(row.id)) == 1


def test_failed_reclaims_are_bounded_and_end_as_a_problem_event():
    """The provider stays down. The event is tried once per pass, each a lease
    apart, until the fixed number of attempts is used up; then it is left as a
    problem event and no further pass touches it."""

    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_never", at="fetch_error")
    fake.fetch_error = SubscriptionNetworkError("down")
    fetches = len(fake.fetches)
    outcomes = []
    for _ in range(EVENT_MAX_ATTEMPTS + 3):
        _age(subs.conn, "evt_never")
        summary = processor.reclaim_abandoned()
        outcomes.append((summary.examined, summary.deferred, summary.problem))

    retries = EVENT_MAX_ATTEMPTS - 1  # the first delivery used one attempt
    assert outcomes[:retries] == [(1, 1, 0)] * retries
    assert outcomes[retries] == (1, 0, 1)
    assert outcomes[retries + 1 :] == [(0, 0, 0)] * 3  # not retried for ever
    assert len(fake.fetches) == fetches + retries
    final = _event(events, "evt_never")
    assert (final.processing_status, final.last_error_code) == ("failed", ERROR_ABANDONED)
    assert "evt_never" in {e.provider_event_id for e in events.list_recent_problem_events()}
    # Still open to the provider's own redelivery.
    fake.fetch_error = None
    assert _deliver_payload(processor, _charged_payload(), "evt_never").processing_status == "processed"


def test_an_unexpected_error_during_reclaim_is_put_off_not_lost():
    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_bug", at="fetch_error")
    _age(subs.conn, "evt_bug")
    real_fetch_payment = fake.fetch_payment

    def broken(_payment_id):
        raise RuntimeError("connection pool timed out")

    fake.fetch_payment = broken
    summary = processor.reclaim_abandoned()
    assert (summary.deferred, summary.problem) == (1, 0)
    kept = _event(events, "evt_bug")
    assert (kept.processing_status, kept.last_error_code) == ("processing", "persist")

    fake.fetch_payment = real_fetch_payment
    _age(subs.conn, "evt_bug")
    assert processor.reclaim_abandoned().completed == 1
    assert len(SqliteChargeRepository(subs.conn).list_charges_for_subscription(row.id)) == 1


def test_reclaim_defers_while_the_subscription_is_being_reconciled(monkeypatch):
    processor, fake, subs, events, _service = _processor()
    _seed_active(subs, sub_id="sub_busy")
    _renewed(fake)
    fake.invoices["inv_1"] = _invoice(sub_id="sub_busy", start=OCT, end=NOV)
    _crash_in_delivery(
        processor, fake, _charged_payload(sub_id="sub_busy"), "evt_busy", at="fetch_error"
    )
    _age(subs.conn, "evt_busy")

    with _held_lock(monkeypatch, "sub_busy"):
        summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.deferred, summary.problem) == (1, 1, 0)
    kept = _event(events, "evt_busy")
    assert kept.processing_status == "processing"  # not a failure: taken up again later
    assert (kept.attempt_count, kept.last_error_code) == (2, "busy")
    assert processor.reclaim_abandoned().examined == 0  # its new claim is fresh
    _age(subs.conn, "evt_busy")
    assert processor.reclaim_abandoned().completed == 1


def test_abandoned_events_that_need_no_provider_are_closed_without_calling_it():
    processor, fake, subs, events, _service = _processor()
    events.reserve_event(
        provider_event_id="evt_other", event_name="invoice.paid", payload_sha256="aa"
    )
    events.reserve_event(
        provider_event_id="evt_no_sub", event_name="subscription.charged", payload_sha256="bb"
    )
    events.reserve_event(
        provider_event_id="evt_unknown_sub",
        event_name="subscription.activated",
        payload_sha256="cc",
        provider_subscription_id="sub_nobody",
    )
    for event_id in ("evt_other", "evt_no_sub", "evt_unknown_sub"):
        _age(subs.conn, event_id)

    summary = processor.reclaim_abandoned()

    assert (summary.examined, summary.completed) == (3, 3)
    assert _event(events, "evt_other").processing_status == "ignored"
    assert _event(events, "evt_no_sub").processing_status == "ignored"
    assert _event(events, "evt_unknown_sub").processing_status == "unmatched"
    assert fake.fetches == []
    assert subs.get_current_subscription(USER) is None  # no row invented


def test_reclaim_is_bounded_by_its_limit_and_takes_the_oldest_claims_first():
    processor, _fake, subs, events, _service = _processor()
    for index in range(4):
        events.reserve_event(
            provider_event_id=f"evt_n{index}", event_name="invoice.paid", payload_sha256="aa"
        )
        _age(subs.conn, f"evt_n{index}", by=EVENT_CLAIM_LEASE + timedelta(minutes=10 - index))

    first = processor.reclaim_abandoned(limit=2)

    assert (first.examined, first.completed) == (2, 2)
    assert _event(events, "evt_n0").processing_status == "ignored"
    assert _event(events, "evt_n1").processing_status == "ignored"
    assert _event(events, "evt_n2").processing_status == "processing"
    assert processor.reclaim_abandoned(limit=2).completed == 2


# --------------------------------------------------------------------------- #
# R14 / X12 — one worker per abandoned event
# --------------------------------------------------------------------------- #
def test_claiming_an_abandoned_event_is_one_compare_and_set():
    """Three conditions, each shown on its own: the lease has run out, the
    attempt is the one the caller read, the event is still in progress."""

    _processor_, _fake, subs, events, _service = _processor()
    events.reserve_event(
        provider_event_id="evt_cas", event_name="subscription.charged", payload_sha256="aa"
    )
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    seen_by_both = _event(events, "evt_cas")
    # A claim inside its lease is its owner's, whatever the caller read.
    assert events.claim_stale(seen_by_both.id, expected_attempt=1, stale_before=stale_before) is None
    assert _event(events, "evt_cas").attempt_count == 1
    _age(subs.conn, "evt_cas")

    winner = events.claim_stale(
        seen_by_both.id, expected_attempt=seen_by_both.attempt_count, stale_before=stale_before
    )
    # Even with the winner's claim as old as the lease again, the attempt both
    # callers read is no longer the row's.
    _age(subs.conn, "evt_cas")
    loser = events.claim_stale(
        seen_by_both.id, expected_attempt=seen_by_both.attempt_count, stale_before=stale_before
    )

    assert winner is not None and winner.attempt_count == 2
    assert loser is None
    assert _event(events, "evt_cas").attempt_count == 2
    # A finished event cannot be claimed at all, however old its last write.
    events.mark_event_status(winner.id, "processed", expected_attempt=2)
    _age(subs.conn, "evt_cas")
    assert events.claim_stale(winner.id, expected_attempt=2, stale_before=stale_before) is None
    assert _event(events, "evt_cas").processing_status == "processed"


def test_a_claim_renewed_after_the_scan_is_not_taken_over():
    """The same sequence as the two-pass test below, at the store: list, the
    holder puts the event off (same status, same attempt, new lease), claim."""

    _p, _fake, subs, events, _service = _processor()
    events.reserve_event(
        provider_event_id="evt_put_off", event_name="subscription.charged", payload_sha256="aa"
    )
    _age(subs.conn, "evt_put_off")
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    (seen,) = events.list_stale_processing(stale_before=stale_before)  # the scan

    events.mark_event_status(seen.id, "processing", error_code="provider", expected_attempt=1)
    renewed = _event(events, "evt_put_off")
    assert (renewed.processing_status, renewed.attempt_count) == ("processing", seen.attempt_count)
    assert renewed.updated_at > stale_before  # only the lease moved

    taken = events.claim_stale(
        seen.id, expected_attempt=seen.attempt_count, stale_before=stale_before
    )

    assert taken is None
    after = _event(events, "evt_put_off")
    assert (after.processing_status, after.attempt_count, after.last_error_code) == (
        "processing", 1, "provider",
    )
    assert after.updated_at == renewed.updated_at
    # A lease later it is abandoned again, and is taken.
    _age(subs.conn, "evt_put_off")
    again = events.claim_stale(seen.id, expected_attempt=1, stale_before=stale_before)
    assert again is not None and again.attempt_count == 2


def test_the_takeover_and_the_list_agree_on_when_a_lease_has_run_out():
    _p, _fake, subs, events, _service = _processor()
    stale_before = datetime(2026, 12, 4, 10, 35, tzinfo=timezone.utc)
    for event_id, claimed_at in (
        ("evt_at_the_limit", stale_before),
        ("evt_inside_it", stale_before + timedelta(seconds=1)),
    ):
        events.reserve_event(
            provider_event_id=event_id, event_name="invoice.paid", payload_sha256="aa"
        )
        subs.conn.execute(
            "UPDATE subscription_webhook_event SET updated_at = ? WHERE provider_event_id = ?",
            (claimed_at.isoformat(), event_id),
        )
    subs.conn.commit()

    listed = [e.provider_event_id for e in events.list_stale_processing(stale_before=stale_before)]
    taken = [
        event_id
        for event_id in ("evt_at_the_limit", "evt_inside_it")
        if events.claim_stale(
            _event(events, event_id).id, expected_attempt=1, stale_before=stale_before
        )
    ]

    assert listed == ["evt_at_the_limit"]
    assert taken == listed


@pytest.mark.parametrize(
    "claimed_at",
    [
        "2026-12-04T10:30:00+00:00",
        "2026-12-04T10:30:00.250000+00:00",
        "2026-12-04T16:00:00+05:30",
        "2026-12-04T10:30:00Z",
        "2026-12-04T10:30:00",
    ],
)
def test_the_takeover_reads_the_stored_lease_as_a_time_however_it_was_written(claimed_at: str):
    """The stamps are ISO text. One instant, 10:30 UTC, in five spellings: each
    is refused against a limit one second before it and taken against a limit
    five minutes after it.

    The two limits are written in the other offset on purpose. As text,
    "…T15:59:59+05:30" sorts after "…T10:30:00+00:00" although it is the
    earlier instant, and "…T10:35:00+00:00" sorts before "…T16:00:00+05:30"
    although it is the later one: comparing the stamps as strings gets one or
    the other wrong for every spelling here."""

    _p, _fake, subs, events, _service = _processor()
    events.reserve_event(
        provider_event_id="evt_spelt", event_name="invoice.paid", payload_sha256="aa"
    )
    subs.conn.execute(
        "UPDATE subscription_webhook_event SET updated_at = ? WHERE provider_event_id = 'evt_spelt'",
        (claimed_at,),
    )
    subs.conn.commit()
    event_id = _event(events, "evt_spelt").id
    ist = timezone(timedelta(hours=5, minutes=30))

    one_second_before = datetime(2026, 12, 4, 15, 59, 59, tzinfo=ist)  # 10:29:59 UTC
    assert events.claim_stale(event_id, expected_attempt=1, stale_before=one_second_before) is None
    assert _event(events, "evt_spelt").attempt_count == 1
    five_minutes_after = datetime(2026, 12, 4, 10, 35, tzinfo=timezone.utc)
    taken = events.claim_stale(event_id, expected_attempt=1, stale_before=five_minutes_after)
    assert taken is not None and taken.attempt_count == 2


def test_two_reclaim_passes_at_once_process_an_abandoned_event_exactly_once(tmp_path: Path):
    path = tmp_path / "reclaim.db"
    setup = _file_sqlite(path)
    ensure_sqlite_schema(setup)
    row = _seed_active(SqliteSubscriptionRepository(setup))
    fake = FakeProvider()
    _renewed(fake)
    processor, *_ = _processor(setup, fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_race", at="fetch_error")
    _age(setup, "evt_race")
    setup.close()
    fetches_before = len(fake.fetches)
    both_have_listed = threading.Barrier(2, timeout=3)
    summaries: list = []

    def worker():
        conn = _file_sqlite(path)
        processor, _f, _s, events, _svc = _processor(conn, fake)
        real_list = events.list_stale_processing

        def listed(**kwargs):
            rows = real_list(**kwargs)
            both_have_listed.wait()  # both workers hold the same candidate
            return rows

        events.list_stale_processing = listed
        summaries.append(processor.reclaim_abandoned())
        conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=6)
        assert not thread.is_alive()

    assert [s.examined for s in summaries] == [1, 1]
    assert sorted((s.completed, s.lost) for s in summaries) == [(0, 1), (1, 0)]
    assert len(fake.fetches) == fetches_before + 1  # one reconciliation, not two
    assert fake.payment_fetches == ["pay_1"]
    read = _file_sqlite(path)
    stored = read.execute(
        "SELECT processing_status, attempt_count FROM subscription_webhook_event"
    ).fetchall()
    assert [tuple(r) for r in stored] == [("processed", 2)]
    assert len(SqliteChargeRepository(read).list_charges_for_subscription(row.id)) == 1
    read.close()


def test_a_reclaim_pass_leaves_an_event_whose_lease_was_renewed_after_it_listed_it(tmp_path: Path):
    """Found on review, 2026-12-04. The exact sequence, with two real passes:

    1. a reclaim (the holder) takes an abandoned event and is slow — its claim
       runs out while it is still inside a provider call;
    2. a second pass (the scanner) lists that event as abandoned: ``processing``,
       at the holder's attempt, its claim older than the lease;
    3. the holder's call fails and it puts the event off — the row stays
       ``processing`` at the same attempt and its lease is restarted;
    4. the scanner tries to take what it listed.

    Status and attempt are still what the scanner read; only the lease moved.
    The takeover rechecks the lease in the same statement, so the scanner gets
    nothing: one worker per event, and the next attempt no sooner than one
    lease after the put-off."""

    path = tmp_path / "renewed.db"
    setup = _file_sqlite(path)
    ensure_sqlite_schema(setup)
    _seed_active(SqliteSubscriptionRepository(setup))
    fake = FakeProvider()
    _renewed(fake)
    first, *_ = _processor(setup, fake)
    _crash_in_delivery(first, fake, _charged_payload(), "evt_renewed", at="fetch_error")
    _age(setup, "evt_renewed")
    fetches_before = len(fake.fetches)
    scanner_has_listed = threading.Event()
    holder_has_put_it_off = threading.Event()
    scanned: list = []
    errors: list[str] = []

    def scanner():
        try:
            conn = _file_sqlite(path)
            processor, _f, _s, events, _svc = _processor(conn, fake)
            real_list = events.list_stale_processing

            def listed(**kwargs):
                rows = real_list(**kwargs)
                scanner_has_listed.set()  # step 2 is done …
                if not holder_has_put_it_off.wait(timeout=5):  # … and step 4 waits for step 3
                    raise AssertionError("the holder never put the event off")
                return rows

            events.list_stale_processing = listed
            scanned.append(processor.reclaim_abandoned())
            conn.close()
        except BaseException as exc:  # noqa: BLE001 — reported by the test, not lost in a thread
            errors.append(repr(exc))

    thread = threading.Thread(target=scanner)
    holder, _f, subs, events, _svc = _processor(setup, fake)
    calls = {"n": 0}

    def slow_then_down(subscription_id: str):
        fake.fetches.append(subscription_id)
        calls["n"] += 1
        if calls["n"] == 1:
            # Step 1: the holder has been inside this call for longer than the lease.
            _age(setup, "evt_renewed")
            thread.start()
            assert scanner_has_listed.wait(timeout=5)
        raise SubscriptionNetworkError("down")

    fake.fetch_subscription = slow_then_down
    put_off = holder.reclaim_abandoned()  # claims at attempt 2; steps 1 and 3 happen inside
    renewed = _event(events, "evt_renewed")
    holder_has_put_it_off.set()
    thread.join(timeout=8)
    assert not thread.is_alive()

    assert errors == [], errors
    assert (put_off.examined, put_off.deferred) == (1, 1)
    assert (renewed.processing_status, renewed.attempt_count, renewed.last_error_code) == (
        "processing", 2, "provider",
    )
    assert renewed.updated_at > datetime.now(timezone.utc) - EVENT_CLAIM_LEASE  # a fresh lease
    # The scanner saw the event and did not get it.
    assert [(s.examined, s.lost, s.completed, s.deferred, s.problem) for s in scanned] == [
        (1, 1, 0, 0, 0)
    ]
    after = _event(events, "evt_renewed")
    assert (after.processing_status, after.attempt_count, after.last_error_code) == (
        "processing", 2, "provider",
    )
    assert after.updated_at == renewed.updated_at  # the row was not touched again
    assert len(fake.fetches) == fetches_before + 1  # the holder's one call; the scanner made none
    assert fake.payment_fetches == []
    setup.close()


def test_a_redelivery_does_not_take_over_a_claim_renewed_after_it_read_the_row():
    """The other caller of the takeover. A redelivery reads the row — in
    progress, its claim older than the lease — and before it takes the claim
    the reclaim that holds the event puts it off. The redelivery then owns
    nothing: it is acknowledged as a duplicate and does no work."""

    processor, fake, subs, events, _service = _processor()
    row = _seed_active(subs)
    _renewed(fake)
    _crash_in_delivery(processor, fake, _charged_payload(), "evt_redelivered", at="fetch_error")
    _age(subs.conn, "evt_redelivered")
    held = events.claim_stale(  # the reclaim that holds the event, at attempt 2 …
        _event(events, "evt_redelivered").id,
        expected_attempt=1,
        stale_before=datetime.now(timezone.utc) - EVENT_CLAIM_LEASE,
    )
    assert held is not None and held.attempt_count == 2
    _age(subs.conn, "evt_redelivered")  # … and slow: its claim has run out
    real_claim = events.claim_stale
    put_off = []

    def put_off_first(event_id, **kwargs):
        # between the redelivery's read of the row and its takeover
        put_off.append(
            events.mark_event_status(
                event_id, "processing", error_code="provider", expected_attempt=2
            )
        )
        return real_claim(event_id, **kwargs)

    events.claim_stale = put_off_first
    fetches = len(fake.fetches)

    again = _deliver_payload(processor, _charged_payload(), "evt_redelivered")

    assert len(put_off) == 1  # the redelivery did reach the takeover
    assert (again.status_code, again.owned) == (200, False)
    assert len(fake.fetches) == fetches
    kept = _event(events, "evt_redelivered")
    assert (kept.processing_status, kept.attempt_count, kept.last_error_code) == (
        "processing", 2, "provider",
    )
    assert kept.updated_at == put_off[0].updated_at
    assert SqliteChargeRepository(subs.conn).list_charges_for_subscription(row.id) == []
    # Without the put-off the same redelivery does take an expired claim over.
    events.claim_stale = real_claim
    _age(subs.conn, "evt_redelivered")
    taken = _deliver_payload(processor, _charged_payload(), "evt_redelivered")
    assert (taken.status_code, taken.owned, taken.processing_status) == (200, True, "processed")
    assert _event(events, "evt_redelivered").attempt_count == 3


def test_a_handler_that_outlives_its_lease_cannot_overwrite_the_new_owner():
    """The first handler is slow, not dead. Its event is taken over and
    finished while it is still inside a provider call; when it returns it may
    not write the event's outcome, and the provider is not acknowledged."""

    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    fake.invoices["inv_1"] = _invoice()
    _deliver_payload(processor, _charged_payload(), "evt_sep")
    fake.payments["pay_1"] = _payment(refund_status="full", amount_refunded=19900)
    real_fetch_payment = fake.fetch_payment
    state = {"first_call": True, "taken_over": None}

    def slow_fetch(payment_id: str):
        if state["first_call"]:
            state["first_call"] = False
            # While the first handler waits here, its lease runs out and
            # another worker reclaims and completes the event.
            _age(subs.conn, "evt_slow")
            state["taken_over"] = processor.reclaim_abandoned()
        return real_fetch_payment(payment_id)

    fake.fetch_payment = slow_fetch

    late = _deliver_payload(processor, _refund_payload("refund.processed"), "evt_slow")

    assert state["taken_over"].completed == 1
    assert late.status_code == 503  # not acknowledged by the handler that lost the claim
    assert late.owned is False
    final = _event(events, "evt_slow")
    assert final.processing_status == "processed"  # the new owner's outcome stands
    assert final.attempt_count == 2
    charge = SqliteChargeRepository(subs.conn).get_charge_by_payment_id("pay_1")
    assert charge.refund_status == "full"  # applied once; the repeat changed nothing
    # The provider's retry of the unacknowledged delivery is a plain duplicate.
    retry = _deliver_payload(processor, _refund_payload("refund.processed"), "evt_slow")
    assert (retry.status_code, retry.owned) == (200, False)


def test_an_outcome_is_written_only_while_the_claim_is_held():
    _p, _fake, subs, events, _service = _processor()
    events.reserve_event(
        provider_event_id="evt_claim", event_name="subscription.charged", payload_sha256="aa"
    )
    first = _event(events, "evt_claim")
    _age(subs.conn, "evt_claim")
    second = events.claim_stale(
        first.id, expected_attempt=1, stale_before=datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    )

    with pytest.raises(WebhookClaimLost):
        events.mark_event_status(first.id, "failed", error_code="internal", expected_attempt=1)
    unchanged = _event(events, "evt_claim")
    assert (unchanged.processing_status, unchanged.last_error_code) == ("processing", None)

    events.mark_event_status(second.id, "processed", expected_attempt=2)
    with pytest.raises(WebhookClaimLost):  # a finished event is nobody's claim
        events.mark_event_status(second.id, "failed", expected_attempt=2)
    assert _event(events, "evt_claim").processing_status == "processed"


# --------------------------------------------------------------------------- #
# R14 — a claimer holds the attempt its own statement wrote
# --------------------------------------------------------------------------- #
class _HeldUp(sqlite3.Connection):
    """A worker's connection. Once ``meanwhile`` is set, the worker is held up
    as soon as its next write is committed — a stalled process — and
    ``meanwhile`` is what happens to the database before it runs again."""

    meanwhile = None
    held_up = 0

    def commit(self) -> None:
        super().commit()
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile is not None:
            self.held_up += 1
            meanwhile()


def _worker_connection(path: Path) -> _HeldUp:
    """Another process on the same file, with Python's default transaction
    handling — as the application opens its own (``progress.db.connect``)."""

    conn = sqlite3.connect(str(path), timeout=2, check_same_thread=False, factory=_HeldUp)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _taken_by_another_worker(setup, events, event_id: str):
    """A lease passes, and another worker takes the event over as a reclaim
    pass does — it lists the event, then claims it — and is still at work."""

    _age(setup, event_id)
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    (listed,) = events.list_stale_processing(stale_before=stale_before)
    taken = events.claim_stale(
        listed.id, expected_attempt=listed.attempt_count, stale_before=stale_before
    )
    assert taken is not None
    return taken


_WAYS_OF_CLAIMING = [
    "first delivery",
    "redelivery of a failed event",
    "redelivery of an abandoned event",
    "reclaim pass",
]


@pytest.mark.parametrize("claim", _WAYS_OF_CLAIMING)
def test_a_claimer_held_up_after_its_claim_holds_the_attempt_it_wrote(tmp_path: Path, claim: str):
    """Found by an independent read of the takeover code on 2026-12-04.

    A worker claims an event and is then held up for longer than the lease —
    a stalled process — before it does anything else. Meanwhile another worker
    takes the event over. The first worker comes back holding the attempt its
    own statement wrote, which is no longer the row's: it is refused when it
    writes an outcome, and the worker that holds the event is not.

    Each claim used to commit and then read the row back, which told the first
    worker the *other's* attempt — and its outcome was then accepted for an
    event it no longer held. Shown for all four ways of claiming."""

    path = tmp_path / "claims.db"
    setup = _file_sqlite(path)
    ensure_sqlite_schema(setup)
    other = SqliteWebhookEventRepository(_file_sqlite(path))
    conn = _worker_connection(path)
    mine = SqliteWebhookEventRepository(conn)
    delivery = dict(
        provider_event_id="evt_held_up", event_name="subscription.charged", payload_sha256="aa"
    )
    wrote = 1
    if claim != "first delivery":
        first, _owned = other.reserve_event(**delivery)
        if claim == "redelivery of a failed event":
            other.mark_event_status(first.id, "failed", error_code="provider", expected_attempt=1)
        else:
            _age(setup, "evt_held_up")
        wrote = 2
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    theirs: list = []
    conn.meanwhile = lambda: theirs.append(_taken_by_another_worker(setup, other, "evt_held_up"))

    if claim == "reclaim pass":
        held = mine.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)
        owned = held is not None
    else:
        held, owned = mine.reserve_event(**delivery, stale_before=stale_before)

    assert (conn.held_up, len(theirs)) == (1, 1)  # the sequence did happen
    assert owned is True
    assert (held.processing_status, held.attempt_count) == ("processing", wrote)
    assert theirs[0].attempt_count == wrote + 1
    with pytest.raises(WebhookClaimLost):
        mine.mark_event_status(held.id, "processed", expected_attempt=held.attempt_count)
    row = _event(other, "evt_held_up")
    assert (row.processing_status, row.attempt_count) == ("processing", wrote + 1)
    assert row.updated_at == theirs[0].updated_at  # untouched since the other worker's claim
    done = other.mark_event_status(
        theirs[0].id, "processed", expected_attempt=theirs[0].attempt_count
    )
    assert (done.processing_status, done.attempt_count) == ("processed", wrote + 1)
    conn.close()
    setup.close()


@pytest.mark.parametrize("worker", _WAYS_OF_CLAIMING)
def test_a_worker_held_up_after_its_claim_cannot_finish_an_event_another_worker_took(
    tmp_path: Path, worker: str
):
    """The same through the processor: a delivery, or a reclaim pass, is held
    up straight after its claim while another worker takes the event. It goes
    on to do its work — it cannot know yet — and is then refused the outcome:
    a delivery is not acknowledged, a pass counts the event as lost. The row
    is the other worker's throughout, and that worker's outcome is accepted."""

    path = tmp_path / "held-up.db"
    setup = _file_sqlite(path)
    ensure_sqlite_schema(setup)
    _seed_active(SqliteSubscriptionRepository(setup))
    fake = FakeProvider()
    _renewed(fake)
    earlier, _f, _s, other, _svc = _processor(setup, fake)
    if worker == "redelivery of a failed event":
        fake.fetch_error = SubscriptionNetworkError("down")
        assert _deliver_payload(earlier, _charged_payload(), "evt_held_up").status_code == 503
        fake.fetch_error = None
        assert _event(other, "evt_held_up").processing_status == "failed"
    elif worker != "first delivery":
        _crash_in_delivery(earlier, fake, _charged_payload(), "evt_held_up", at="fetch_error")
        _age(setup, "evt_held_up")
    wrote = 1 if worker == "first delivery" else 2
    conn = _worker_connection(path)
    processor, *_ = _processor(conn, fake)
    theirs: list = []
    conn.meanwhile = lambda: theirs.append(_taken_by_another_worker(setup, other, "evt_held_up"))

    if worker == "reclaim pass":
        summary = processor.reclaim_abandoned()
    else:
        late = _deliver_payload(processor, _charged_payload(), "evt_held_up")

    assert (conn.held_up, len(theirs)) == (1, 1)  # the sequence did happen
    assert theirs[0].attempt_count == wrote + 1
    if worker == "reclaim pass":
        assert (summary.examined, summary.lost, summary.completed, summary.deferred, summary.problem) == (
            1, 1, 0, 0, 0,
        )
    else:
        assert (late.status_code, late.owned) == (503, False)  # not acknowledged
    row = _event(other, "evt_held_up")
    assert (row.processing_status, row.attempt_count, row.last_error_code) == (
        "processing", wrote + 1, None,
    )
    assert row.updated_at == theirs[0].updated_at  # untouched since the other worker's claim
    done = other.mark_event_status(
        theirs[0].id, "processed", expected_attempt=theirs[0].attempt_count
    )
    assert (done.processing_status, done.attempt_count) == ("processed", wrote + 1)
    conn.close()
    setup.close()


def test_filling_the_references_keeps_the_callers_own_claim():
    """``fill_references`` gives back the event it was given, with the two
    identifiers as the row now holds them. It used to give back the row as it
    was by then — its status and attempt too, which may be another worker's."""

    _p, _fake, subs, events, _service = _processor()
    first, _owned = events.reserve_event(
        provider_event_id="evt_fill",
        event_name="payment.dispute.created",
        payload_sha256="aa",
        provider_payment_id="pay_first",
    )
    _age(subs.conn, "evt_fill")
    stale_before = datetime.now(timezone.utc) - EVENT_CLAIM_LEASE
    mine = events.claim_stale(first.id, expected_attempt=1, stale_before=stale_before)
    _age(subs.conn, "evt_fill")  # held up for a lease …
    theirs = events.claim_stale(first.id, expected_attempt=2, stale_before=stale_before)
    assert (mine.attempt_count, theirs.attempt_count) == (2, 3)  # … and the event is taken

    filled = events.fill_references(
        mine, provider_payment_id="pay_other", provider_dispute_id="disp_1"
    )

    # The caller's own claim, the dispute it brought, and the payment the row
    # already had: an identifier is never overwritten.
    assert filled == replace(mine, provider_dispute_id="disp_1")
    assert (filled.attempt_count, filled.provider_payment_id) == (2, "pay_first")
    stored = _event(events, "evt_fill")
    assert (stored.provider_payment_id, stored.provider_dispute_id) == ("pay_first", "disp_1")
    assert (stored.processing_status, stored.attempt_count, stored.updated_at) == (
        "processing", 3, theirs.updated_at,
    )  # the claim on the row is not touched
    with pytest.raises(WebhookClaimLost):
        events.mark_event_status(filled.id, "processed", expected_attempt=filled.attempt_count)
    # Nothing to fill: the event comes back as it was given.
    assert events.fill_references(mine) is mine


def test_a_failed_event_retried_by_redelivery_keeps_the_identifiers_it_brought():
    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    events.reserve_event(  # an earlier, reference-less reservation that failed
        provider_event_id="evt_refs",
        event_name="subscription.charged",
        payload_sha256="aa",
        provider_subscription_id="sub_1",
    )
    events.mark_event_status(_event(events, "evt_refs").id, "failed", error_code="provider")
    _renewed(fake)

    _crash_in_delivery(processor, fake, _charged_payload(), "evt_refs", at="fetch_error")

    kept = _event(events, "evt_refs")
    assert (kept.processing_status, kept.attempt_count) == ("processing", 2)
    assert kept.provider_payment_id == "pay_1"
    _age(subs.conn, "evt_refs")
    assert processor.reclaim_abandoned().completed == 1


# --------------------------------------------------------------------------- #
# R14 — what the event row keeps
# --------------------------------------------------------------------------- #
def test_the_event_row_keeps_identifiers_and_no_delivery_content():
    processor, fake, subs, events, _service = _processor()
    _seed_active(subs)
    fake.invoices["inv_1"] = _invoice()
    fake.payments["pay_1"] = _payment()
    fake.disputes["disp_1"] = _dispute()
    _deliver_payload(processor, _charged_payload(), "evt_c")
    _deliver_payload(processor, _refund_payload("refund.created"), "evt_r")
    _deliver_payload(processor, _dispute_payload("payment.dispute.created"), "evt_d")
    _deliver_payload(processor, _event_payload("subscription.activated"), "evt_a")

    assert (_event(events, "evt_c").provider_payment_id, _event(events, "evt_c").provider_dispute_id) == ("pay_1", None)
    assert _event(events, "evt_r").provider_payment_id == "pay_1"
    assert _event(events, "evt_d").provider_dispute_id == "disp_1"
    assert (_event(events, "evt_a").provider_payment_id, _event(events, "evt_a").provider_dispute_id) == (None, None)
    columns = {row[1] for row in subs.conn.execute("PRAGMA table_info(subscription_webhook_event)")}
    assert columns == {
        "id", "provider", "provider_event_id", "event_name", "provider_subscription_id",
        "event_created_at", "received_at", "payload_sha256", "processing_status",
        "attempt_count", "processed_at", "last_error_code", "created_at", "updated_at",
        "provider_payment_id", "provider_dispute_id",
    }  # a digest of the delivery and four identifiers; no column holds its content
    dumped = repr(_dump(subs.conn)["subscription_webhook_event"])
    for secret in ("4111111111111111", "buyer@example.com", "+919999999999", WHSEC):
        assert secret not in dumped


def test_an_existing_sqlite_database_gains_the_reference_columns_and_keeps_its_rows():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE subscription_webhook_event (
            id TEXT NOT NULL PRIMARY KEY, provider TEXT NOT NULL,
            provider_event_id TEXT NOT NULL, event_name TEXT NOT NULL,
            provider_subscription_id TEXT, event_created_at TEXT,
            received_at TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
            processing_status TEXT NOT NULL, attempt_count INTEGER NOT NULL DEFAULT 1,
            processed_at TEXT, last_error_code TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO subscription_webhook_event VALUES "
        "('e1','razorpay','evt_before','subscription.charged','sub_1',NULL,"
        "'2026-09-01T00:00:00+00:00','aa','processing',1,NULL,NULL,"
        "'2026-09-01T00:00:00+00:00','2026-09-01T00:00:00+00:00')"
    )
    conn.commit()

    ensure_sqlite_schema(conn)
    ensure_sqlite_schema(conn)  # and running it again changes nothing

    from constitution_memorizer.subscriptions.webhook_repository import (
        SqliteWebhookEventRepository,
    )

    kept = SqliteWebhookEventRepository(conn).get_event_by_provider_event_id("evt_before")
    assert kept is not None
    assert (kept.processing_status, kept.provider_subscription_id) == ("processing", "sub_1")
    assert (kept.provider_payment_id, kept.provider_dispute_id) == (None, None)


def test_migration_0029_is_additive_nullable_and_reversible():
    source = MIGRATION_0029.read_text(encoding="utf-8")
    assert 'revision = "20261202_0029"' in source
    assert 'down_revision = "20261103_0028"' in source
    upgrade = source.split('SCHEMA = """', 1)[1].split('"""', 1)[0]
    assert upgrade.count("ADD COLUMN IF NOT EXISTS") == 2
    assert "provider_payment_id TEXT;" in upgrade
    assert "provider_dispute_id TEXT;" in upgrade
    for forbidden in ("NOT NULL", "DROP", "DELETE", "UPDATE ", "INSERT", "TRUNCATE", "DEFAULT"):
        assert forbidden not in upgrade, forbidden
    downgrade = source.split('DOWNGRADE = """', 1)[1].split('"""', 1)[0]
    assert downgrade.count("DROP COLUMN IF EXISTS") == 2
    assert "DROP TABLE" not in downgrade


# --------------------------------------------------------------------------- #
# R14 — the triggers, none of which is a redelivery of the event
# --------------------------------------------------------------------------- #
def _plant_abandoned_charge(app, fake, event_id: str = "evt_planted"):
    row = _seed_active(app.state.subscriptions)
    _renewed(fake)
    app.state.webhook_events.reserve_event(
        provider_event_id=event_id,
        event_name="subscription.charged",
        payload_sha256="aa",
        provider_subscription_id="sub_1",
        provider_payment_id="pay_1",
    )
    _age(app.state.subscriptions.conn, event_id)
    return row


def test_any_authentic_delivery_triggers_a_bounded_reclaim_after_its_response(tmp_path: Path):
    client, fake, app = _http_client(tmp_path)
    row = _plant_abandoned_charge(app, fake)
    events = app.state.webhook_events

    # A delivery that fails its signature proves nothing and triggers nothing.
    raw = _raw(_event_payload("subscription.activated", sub_id="sub_elsewhere"))
    assert _post_webhook(client, raw, event_id="evt_forged", signature="00").status_code == 400
    assert _event(events, "evt_planted").processing_status == "processing"

    # An unrelated, authentic delivery — not a redelivery of the abandoned one.
    resp = _post_webhook(client, raw, event_id="evt_unrelated")

    assert resp.status_code == 200
    assert _event(events, "evt_planted").processing_status == "processed"
    assert app.state.subscriptions.get_current_subscription(USER).billing_period_end == _ts(NOV)
    assert app.state.subscription_charges.get_charge_by_payment_id("pay_1").user_subscription_id == row.id
    assert OPPORTUNISTIC_RECLAIM_LIMIT <= 5  # it stays a small pass


class _ThreadRecorder:
    """Stands in for the processor: answers a delivery and records on which
    thread the delivery and the reclaim pass each ran."""

    def __init__(self) -> None:
        self.delivery_thread: int | None = None
        self.reclaim_thread: int | None = None
        self.limits: list[int] = []

    def process_delivery(self, _raw, _signature, _event_id):
        from constitution_memorizer.subscriptions.webhooks import WebhookDeliveryResult

        self.delivery_thread = threading.get_ident()
        return WebhookDeliveryResult(200, processing_status="ignored", owned=True)

    def reclaim_abandoned(self, *, limit):
        self.reclaim_thread = threading.get_ident()
        self.limits.append(limit)


def test_the_after_delivery_pass_never_uses_the_shared_sqlite_connection_from_a_second_thread(
    tmp_path: Path,
):
    """Local SQLite is one connection for the whole process. The pass after a
    delivery runs on the same thread as the handlers, never beside them."""

    client, _fake, app = _http_client(tmp_path)
    assert app.state.db_pool is None  # the local store
    recorder = _ThreadRecorder()
    app.state.webhook_processor = recorder

    assert _post_webhook(client, b"{}", event_id="evt_any").status_code == 200

    assert recorder.limits == [OPPORTUNISTIC_RECLAIM_LIMIT]
    assert recorder.reclaim_thread == recorder.delivery_thread


def test_the_after_delivery_pass_runs_off_the_request_path_when_hosted(tmp_path: Path):
    """With a Postgres pool every repository call takes its own connection, so
    the pass runs on a worker thread and a slow provider cannot hold up other
    requests."""

    client, _fake, app = _http_client(tmp_path)
    recorder = _ThreadRecorder()
    app.state.webhook_processor = recorder
    app.state.db_pool = _FakePool()

    assert _post_webhook(client, b"{}", event_id="evt_any").status_code == 200

    assert recorder.limits == [OPPORTUNISTIC_RECLAIM_LIMIT]
    assert recorder.reclaim_thread is not None
    assert recorder.reclaim_thread != recorder.delivery_thread


def test_the_reclaim_command_uses_the_applications_wiring(tmp_path: Path):
    client, fake, app = _http_client(tmp_path)
    _plant_abandoned_charge(app, fake)

    summary = reclaim_for_app(app, limit=10)

    assert (summary.examined, summary.completed) == (1, 1)
    assert _event(app.state.webhook_events, "evt_planted").processing_status == "processed"
    app.state.webhook_processor = None
    with pytest.raises(RuntimeError):  # a scheduled job must fail visibly, not do nothing
        reclaim_for_app(app)


def test_the_reclaim_command_reports_counts_only(tmp_path: Path, monkeypatch, capsys):
    import importlib.util

    client, fake, app = _http_client(tmp_path)
    _plant_abandoned_charge(app, fake)
    spec = importlib.util.spec_from_file_location(
        "reclaim_webhook_events", ROOT / "scripts" / "reclaim_webhook_events.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import constitution_memorizer.asgi as asgi

    monkeypatch.setattr(asgi, "create_hosted_app", lambda: app)
    capsys.readouterr()  # what building the test application printed

    assert module.main(["--limit", "5"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == "examined=1 completed=1 problem=0 deferred=0 lost=0"
    for private in ("sub_1", "pay_1", "evt_planted", "a@example.com", str(USER)):
        assert private not in out

    app.state.webhook_processor = None
    assert module.main([]) == 2  # billing not configured: visible, non-zero


def test_a_reclaim_pass_that_fails_never_propagates():
    class Broken:
        def reclaim_abandoned(self, *, limit):
            raise RuntimeError("database unavailable")

    assert reclaim_quietly(Broken(), limit=3) is None
    assert reclaim_quietly(object(), limit=3) is None  # nothing to run


class _FakePool:
    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    def open(self, **_kwargs) -> None:
        self.opened = True

    def close(self) -> None:
        self.closed = True


class _RecordingProcessor:
    def __init__(self) -> None:
        self.called = threading.Event()
        self.limits: list[int] = []

    def reclaim_abandoned(self, *, limit):
        self.limits.append(limit)
        self.called.set()


def test_the_hosted_application_runs_one_reclaim_pass_at_start(tmp_path: Path):
    _client, _fake, app = _http_client(tmp_path)
    recorder = _RecordingProcessor()
    app.state.webhook_processor = recorder
    app.state.db_pool = _FakePool()  # hosted: a Postgres pool exists

    with TestClient(app):
        assert recorder.called.wait(timeout=3)

    assert recorder.limits == [STARTUP_RECLAIM_LIMIT]
    assert app.state.db_pool.opened and app.state.db_pool.closed


def test_start_up_is_unaffected_when_there_is_no_pool_or_the_pass_fails(tmp_path: Path):
    _client, _fake, app = _http_client(tmp_path)
    recorder = _RecordingProcessor()
    app.state.webhook_processor = recorder
    with TestClient(app) as local:  # local SQLite: no start-up pass
        assert local.get("/healthz").status_code == 200
    assert not recorder.called.is_set()

    class Broken:
        def reclaim_abandoned(self, *, limit):
            raise RuntimeError("provider down at boot")

    app.state.webhook_processor = Broken()
    app.state.db_pool = _FakePool()
    with TestClient(app) as hosted:
        assert hosted.get("/healthz").status_code == 200


# --------------------------------------------------------------------------- #
# M-9 — cancel, plan change and checkout completion under the lock (X4, X5)
# --------------------------------------------------------------------------- #
def _billing(*, status: str = "active", tier: str = "plus", sub_id: str = "sub_1"):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_sqlite_schema(conn)
    subs = SqliteSubscriptionRepository(conn)
    fake = _Provider()
    service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)
    row = _seed_active(subs, tier=tier, plan_id=f"plan_{tier}", status=status, sub_id=sub_id)
    return service, fake, subs, row


def test_cancel_decides_on_the_row_as_it_is_once_the_lock_is_held():
    """X5. A provider event halted the subscription while the cancel request
    waited for the lock. The cancel sees that and asks nothing of the provider;
    the event's write is intact."""

    service, fake, subs, row = _billing()
    _on_lock_entry(
        subs, lambda: subs.update_subscription_state(USER, row.id, status="halted")
    )

    with pytest.raises(SubscriptionStateError):
        service.cancel_at_cycle_end(USER)

    assert fake.cancels == []
    current = subs.get_current_subscription(USER)
    assert (current.status, current.cancel_at_period_end) == ("halted", False)


def test_cancel_keeps_what_a_concurrent_event_wrote():
    service, fake, subs, row = _billing()
    _on_lock_entry(
        subs,
        lambda: subs.update_subscription_state(
            USER,
            row.id,
            billing_period_start=_ts(OCT),
            billing_period_end=_ts(NOV),
            provider_metadata={"last_charge_event_id": "evt_renewal"},
        ),
    )
    fake.current_start, fake.current_end = OCT, NOV

    stored = service.cancel_at_cycle_end(USER)

    assert fake.cancels == ["sub_1"]
    assert stored.cancel_at_period_end is True
    assert stored.provider_metadata.get("last_charge_event_id") == "evt_renewal"


def test_plan_change_decides_on_the_row_as_it_is_once_the_lock_is_held():
    service, fake, subs, row = _billing()
    _on_lock_entry(
        subs,
        lambda: subs.update_subscription_state(USER, row.id, tier="pro", provider_plan_id="plan_pro"),
    )
    with pytest.raises(SameTierChangeError):  # an event already made it Pro
        service.change_plan(USER, "pro")
    assert fake.updates == []

    service, fake, subs, row = _billing()
    _on_lock_entry(subs, lambda: subs.update_subscription_state(USER, row.id, status="pending"))
    with pytest.raises(SubscriptionStateError):
        service.change_plan(USER, "pro")
    assert fake.updates == []
    current = subs.get_current_subscription(USER)
    assert (current.status, current.tier) == ("pending", "plus")


@pytest.mark.parametrize("action", ["cancel", "change"])
def test_an_action_on_a_subscription_archived_meanwhile_asks_nothing_of_the_provider(action):
    service, fake, subs, row = _billing()

    def archive():
        subs.update_subscription_state(USER, row.id, status="cancelled")
        subs.mark_not_current(USER, row.id)

    _on_lock_entry(subs, archive)

    with pytest.raises(SubscriptionStateError):
        if action == "cancel":
            service.cancel_at_cycle_end(USER)
        else:
            service.change_plan(USER, "pro")

    assert fake.cancels == [] and fake.updates == []
    assert subs.get_current_subscription(USER) is None
    assert subs.get_subscription(USER, row.id).status == "cancelled"


@pytest.mark.parametrize("action", ["cancel", "change", "complete"])
def test_a_billing_action_waits_for_the_lock_and_is_refused_when_it_is_busy(action, monkeypatch):
    status = "created" if action == "complete" else "active"
    service, fake, subs, row = _billing(status=status, sub_id=f"sub_wait_{action}")
    before = _dump(subs.conn)

    with _held_lock(monkeypatch, row.provider_subscription_id):
        with pytest.raises(ReconciliationBusy):
            if action == "cancel":
                service.cancel_at_cycle_end(USER)
            elif action == "change":
                service.change_plan(USER, "pro")
            else:
                service.complete_checkout(
                    USER,
                    razorpay_payment_id="pay_1",
                    razorpay_subscription_id=row.provider_subscription_id,
                    razorpay_signature=_checkout_signature("pay_1", row.provider_subscription_id),
                )

    assert (fake.cancels, fake.updates, fake.fetches) == ([], [], [])
    assert _dump(subs.conn) == before


def test_checkout_completion_and_a_charge_event_keep_each_others_writes():
    """X4. The ``charged`` event for a new subscription lands while the
    browser's completion request waits for the lock. Completion builds on the
    row the event left, so both the verified payment and the event's record
    survive — and the payment has one record."""

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_sqlite_schema(conn)
    fake = _Provider()
    processor, _f, subs, events, service = _processor(conn, fake)
    row = _seed_active(subs, status="created")
    fake.status = "active"
    fake.payments["pay_1"] = _payment()
    fake.invoices["inv_1"] = _invoice()
    delivered = {}

    def event_lands_first():
        # The event's handler would take this same lock; it ran just before.
        real = subs.serialize_subscription
        subs.serialize_subscription = None  # the lock is already held by the request
        try:
            delivered["result"] = _deliver_payload(processor, _charged_payload(), "evt_first_charge")
        finally:
            subs.serialize_subscription = real

    _on_lock_entry(subs, event_lands_first)

    stored = service.complete_checkout(
        USER,
        razorpay_payment_id="pay_1",
        razorpay_subscription_id="sub_1",
        razorpay_signature=_checkout_signature("pay_1", "sub_1"),
    )

    assert delivered["result"].processing_status == "processed"
    assert stored.status == "active"
    assert stored.provider_metadata.get("verified_payment_id") == "pay_1"
    assert stored.provider_metadata.get("last_charge_event_id") == "evt_first_charge"
    assert len(SqliteChargeRepository(conn).list_charges_for_subscription(row.id)) == 1
    assert fake.creates == []


def test_the_charge_event_after_completion_leaves_the_same_rows():
    """X4, the other order: completion first, then the event."""

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_sqlite_schema(conn)
    fake = _Provider()
    processor, _f, subs, events, service = _processor(conn, fake)
    row = _seed_active(subs, status="created")
    fake.status = "active"
    fake.payments["pay_1"] = _payment()
    fake.invoices["inv_1"] = _invoice()

    service.complete_checkout(
        USER,
        razorpay_payment_id="pay_1",
        razorpay_subscription_id="sub_1",
        razorpay_signature=_checkout_signature("pay_1", "sub_1"),
    )
    _deliver_payload(processor, _charged_payload(), "evt_first_charge")

    stored = subs.get_current_subscription(USER)
    assert stored.status == "active"
    assert stored.provider_metadata.get("verified_payment_id") == "pay_1"
    assert stored.provider_metadata.get("last_charge_event_id") == "evt_first_charge"
    assert len(SqliteChargeRepository(conn).list_charges_for_subscription(row.id)) == 1


def test_completion_records_a_verified_payment_on_its_own_row_even_if_archived():
    """The checkout row was archived (the provider reported it ended) while the
    completion waited. The verified payment is still recorded on that row;
    nothing is created and no other row is touched."""

    service, fake, subs, row = _billing(status="created")
    fake.status = "expired"
    _on_lock_entry(subs, lambda: subs.mark_not_current(USER, row.id))

    stored = service.complete_checkout(
        USER,
        razorpay_payment_id="pay_1",
        razorpay_subscription_id="sub_1",
        razorpay_signature=_checkout_signature("pay_1", "sub_1"),
    )

    assert stored.id == row.id
    assert stored.is_current is False
    assert stored.provider_metadata.get("verified_payment_id") == "pay_1"
    assert subs.get_current_subscription(USER) is None
    assert fake.creates == []


# --------------------------------------------------------------------------- #
# M-9 over HTTP — a busy lock is the existing "provider" outcome, never a 500
# --------------------------------------------------------------------------- #
def _signed_in_billing(tmp_path: Path, *, status: str, sub_id: str):
    fake = _Provider()
    client, _fake, app = _http_client(tmp_path, fake=fake, signed_in=True)
    row = _seed_active(app.state.subscriptions, status=status, sub_id=sub_id)
    csrf = client.cookies.get("rtc_csrf") or ""
    return client, fake, app, row, csrf


@pytest.mark.parametrize("action", ["cancel", "change"])
def test_a_busy_lock_refuses_the_action_with_the_existing_message_and_writes_nothing(
    action, tmp_path: Path, monkeypatch
):
    client, fake, app, row, csrf = _signed_in_billing(
        tmp_path, status="active", sub_id=f"sub_http_{action}"
    )
    conn = app.state.subscriptions.conn
    before = _dump(conn)
    data = {"csrf_token": csrf}
    if action == "change":
        data["tier"] = "pro"

    with _held_lock(monkeypatch, row.provider_subscription_id):
        resp = client.post(f"/billing/subscriptions/{action}", data=data, follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"] == "/billing/subscriptions?error=provider"
    assert (fake.cancels, fake.updates) == ([], [])
    assert _dump(conn) == before  # the rejected operation changed no row of any table
    page = client.get("/billing/subscriptions?error=provider")
    assert "Could not complete the payment-provider request. Nothing else changed." in page.text


def test_a_busy_lock_refuses_checkout_completion_as_retryable(tmp_path: Path, monkeypatch):
    client, fake, app, row, csrf = _signed_in_billing(
        tmp_path, status="created", sub_id="sub_http_complete"
    )
    conn = app.state.subscriptions.conn
    before = _dump(conn)
    body = {
        "razorpay_payment_id": "pay_1",
        "razorpay_subscription_id": row.provider_subscription_id,
        "razorpay_signature": _checkout_signature("pay_1", row.provider_subscription_id),
    }

    with _held_lock(monkeypatch, row.provider_subscription_id):
        resp = client.post(
            "/billing/subscriptions/checkout/complete",
            headers={"X-CSRF-Token": csrf},
            json=body,
        )

    assert resp.status_code == 503
    assert resp.json() == {"ok": False, "error": "provider"}
    assert fake.fetches == []
    assert _dump(conn) == before
    # Once the lock is free the same request succeeds.
    fake.status = "active"
    again = client.post(
        "/billing/subscriptions/checkout/complete", headers={"X-CSRF-Token": csrf}, json=body
    )
    assert again.status_code == 200
    assert app.state.subscriptions.get_current_subscription(USER).status == "active"


def test_a_busy_support_reconcile_is_a_message_not_a_500_and_writes_nothing(
    tmp_path: Path, monkeypatch
):
    """Plan F9: the support reconcile met a provider event reconciling the
    same subscription. Before Rb-1a this was an unhandled error."""

    client, repo = _admin_client(tmp_path)
    _seed_member(repo)
    client.app.state.subscriptions.create_subscription_record(
        MEMBER,
        tier="plus",
        status="active",
        provider_subscription_id="sub_support_busy",
        provider_plan_id="plan_plus",
        billing_period_start=_ts(SEP),
        billing_period_end=_ts(OCT),
        is_current=True,
    )
    fake = _Provider()
    fake.status = "halted"
    client.app.state.subscription_service._client = fake
    before = _dump(repo.conn)

    with _held_lock(monkeypatch, "sub_support_busy"):
        resp = client.post(
            f"/admin/users/{MEMBER}/subscription/reconcile",
            data={**_csrf(client), "reason": "dashboard mismatch"},
            follow_redirects=False,
        )

    assert resp.status_code == 303
    notice = unquote(resp.headers.get("location") or "")
    assert "being reconciled right now" in notice
    assert "Local state was not changed" in notice
    assert fake.fetches == []
    assert _dump(repo.conn) == before  # no subscription write and no audit row
    # With the lock free, the same action reconciles and audits as before.
    again = client.post(
        f"/admin/users/{MEMBER}/subscription/reconcile",
        data={**_csrf(client), "reason": "dashboard mismatch"},
        follow_redirects=False,
    )
    assert again.status_code == 303
    assert client.app.state.subscriptions.get_current_subscription(MEMBER).status == "halted"
    assert (
        repo.conn.execute(
            "SELECT count(*) FROM admin_audit_log WHERE action = 'reconcile_subscription'"
        ).fetchone()[0]
        == 1
    )


# --------------------------------------------------------------------------- #
# Safeguards of R9(e), X2 and X3 — no second subscription, by any path
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("status", sorted(LIVE_STATUSES))
@pytest.mark.parametrize("tier", ["plus", "pro"])
def test_subscribe_is_refused_while_a_live_subscription_is_current(status, tier):
    service, fake, subs, row = _billing(status=status)
    before = _dump(subs.conn)

    with pytest.raises(ChangePlanRequiredError):
        service.start_subscription(USER, tier)

    assert fake.creates == []
    assert _dump(subs.conn) == before


def test_subscribe_is_refused_when_the_stored_period_has_elapsed_but_the_row_is_live():
    """H7's shape: the stored period ended long ago, the row still says active.
    An elapsed date never opens a second subscription."""

    service, fake, subs, row = _billing(status="active")
    subs.update_subscription_state(
        USER,
        row.id,
        billing_period_start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        billing_period_end=datetime(2025, 2, 1, tzinfo=timezone.utc),
    )

    with pytest.raises(ChangePlanRequiredError):
        service.start_subscription(USER, "plus")

    assert fake.creates == []


def test_a_second_subscribe_during_an_open_checkout_never_creates_a_second_subscription():
    """X3."""

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_sqlite_schema(conn)
    subs = SqliteSubscriptionRepository(conn)
    fake = _Provider()
    service = SubscriptionService(subs, fake, PLAN_IDS, public_key_id=KEY_ID)

    first = service.start_subscription(USER, "plus")
    second = service.start_subscription(USER, "plus")  # double click, second tab
    assert second.subscription_id == first.subscription_id
    with pytest.raises(SubscriptionStateError):
        service.start_subscription(USER, "pro")  # the other plan, checkout still open
    assert len(fake.creates) == 1
    assert len(subs.list_subscription_history(USER)) == 1

    # A reservation whose provider subscription is still being created.
    conn2 = sqlite3.connect(":memory:")
    conn2.row_factory = sqlite3.Row
    ensure_sqlite_schema(conn2)
    subs2 = SqliteSubscriptionRepository(conn2)
    fake2 = _Provider()
    service2 = SubscriptionService(subs2, fake2, PLAN_IDS, public_key_id=KEY_ID)
    subs2.create_subscription_record(
        USER, tier="plus", status="created", provider_plan_id="plan_plus",
        is_current=True, provider_metadata={"reservation": True},
    )
    with pytest.raises(CheckoutInProgressError):
        service2.start_subscription(USER, "plus")
    assert fake2.creates == []


def test_a_payment_event_for_an_archived_checkout_is_recorded_against_that_row_only():
    """X2. The payment arrives after the checkout row was archived and a newer
    subscription became current. It is recorded against its own row; the
    current row is untouched and nothing is created."""

    processor, fake, subs, events, _service = _processor()
    old = _seed_active(subs, sub_id="sub_old", status="created")
    subs.mark_not_current(USER, old.id)
    current = _seed_active(subs, sub_id="sub_current", tier="pro", plan_id="plan_pro")
    current_before = subs.get_subscription(USER, current.id)
    fake.status = "active"
    fake.invoices["inv_old"] = _invoice("inv_old", sub_id="sub_old", payment_id="pay_old")

    result = _deliver_payload(
        processor,
        _charged_payload(payment_id="pay_old", invoice_id="inv_old", sub_id="sub_old"),
        "evt_late_payment",
    )

    assert result.processing_status == "processed"
    charge = SqliteChargeRepository(subs.conn).get_charge_by_payment_id("pay_old")
    assert charge.user_subscription_id == old.id
    assert charge.provider_subscription_id == "sub_old"
    assert subs.get_subscription(USER, old.id).is_current is False
    assert subs.get_subscription(USER, current.id) == current_before
    assert subs.get_current_subscription(USER).id == current.id
    assert fake.creates == []
    assert len(subs.list_subscription_history(USER)) == 2
