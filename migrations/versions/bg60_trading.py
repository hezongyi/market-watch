"""Add isolated demo trading tables; existing market/notification data is untouched."""

from alembic import op

from alerts.trading.models import Account, Command, ConditionState, Event, Grant, Plan, Request, Revision

revision = "bg60_trading"
down_revision = "bf59_history_block_sharing"
branch_labels = None
depends_on = None

TABLES = (Account, Grant, Plan, Revision, Command, Event, Request, ConditionState)


def upgrade():
    for model in TABLES:
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    # Retain the evidence ledger. Rolling back the application is additive-safe.
    raise RuntimeError("Trading evidence must be retained; roll back application code without dropping tables")
