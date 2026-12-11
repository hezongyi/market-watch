"""Account-scoped hourly stop equity and observed annual high-water marks."""

from alembic import op

from alerts.trading.models import EquityHour, EquityYear

revision = "bi62_equity_history"
down_revision = "bh61_alert_reviews"
branch_labels = None
depends_on = None


def upgrade():
    for table in (EquityYear.__table__, EquityHour.__table__):
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    raise RuntimeError("Retain equity history when rolling back the application.")
