"""Store optional assistant review next to independent phone delivery."""
import sqlalchemy as sa
from alembic import op

revision = "bh61_alert_reviews"
down_revision = "bg60_trading"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("notifications", sa.Column("review_status", sa.String(16)))
    op.add_column("notifications", sa.Column("review_session_id", sa.String(36)))
    op.add_column("notifications", sa.Column("review_summary", sa.Text()))
    op.create_index("ix_notifications_review_queue", "notifications", ["review_status", "created_at"],
                    postgresql_where=sa.text("review_status IS NOT NULL"),
                    sqlite_where=sa.text("review_status IS NOT NULL"))


def downgrade():
    raise RuntimeError("Retain observation evidence when rolling back the application.")
