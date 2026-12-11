"""Preserve broker orders and independent source evidence."""
from alembic import op
from alerts.trading.models import ArchiveEvidence, ArchiveOrder

revision = "bj63_order_archive"
down_revision = "bi62_equity_history"
branch_labels = depends_on = None


def upgrade():
    for table in (ArchiveOrder.__table__, ArchiveEvidence.__table__):
        table.create(op.get_bind(), checkfirst=True)


def downgrade():
    raise RuntimeError("Retain imported broker records during application rollback.")
