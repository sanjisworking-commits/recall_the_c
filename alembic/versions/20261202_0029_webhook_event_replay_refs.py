"""Webhook event replay references (M8-Rb plan R14, batch Rb-1a).

Revision ID: 20261202_0029
Revises: 20261103_0028

Two nullable columns on ``subscription_webhook_event``: the payment and the
dispute a delivery named. They let an event that a handler began and did not
finish be redone without waiting for the provider to deliver it again.

Identifiers only. The delivery's content is still not stored (0019), and no
card, contact or e-mail field is added.

Additive and re-runnable (``IF NOT EXISTS``). No existing row is changed: an
event reserved before this migration keeps NULL in both columns and, if it is
ever found abandoned, is left as a problem event rather than marked done.

The application tolerates the columns' absence
(``PostgresWebhookEventRepository.has_reference_columns``): nothing applies
migrations on deploy, so this is applied by hand, and until it is the
application runs as before without the references.
"""

from __future__ import annotations

from alembic import op

revision = "20261202_0029"
down_revision = "20261103_0028"
branch_labels = None
depends_on = None

SCHEMA = """
ALTER TABLE IF EXISTS subscription_webhook_event
    ADD COLUMN IF NOT EXISTS provider_payment_id TEXT;

ALTER TABLE IF EXISTS subscription_webhook_event
    ADD COLUMN IF NOT EXISTS provider_dispute_id TEXT;
"""

DOWNGRADE = """
ALTER TABLE IF EXISTS subscription_webhook_event
    DROP COLUMN IF EXISTS provider_dispute_id;

ALTER TABLE IF EXISTS subscription_webhook_event
    DROP COLUMN IF EXISTS provider_payment_id;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute(DOWNGRADE)
