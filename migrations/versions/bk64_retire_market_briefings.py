"""Disable daily briefings and cancel undelivered briefing notifications.

Historical reports remain stored for links sent before retirement.
"""
import sqlalchemy as sa
from alembic import op

revision = "bk64_retire_market_briefings"
down_revision = "bj63_order_archive"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(sa.text("""
        UPDATE briefing_plans
        SET enabled = false, next_run_at = NULL,
            revision = revision + 1,
            updated_at = CAST(EXTRACT(EPOCH FROM clock_timestamp()) * 1000 AS BIGINT)
        WHERE id = 'daily-morning' AND enabled = true
    """))
    op.execute(sa.text("""
        UPDATE outbox
        SET status = 'cancelled', error = '市场简报功能已退役', lease_until = NULL
        FROM notifications
        WHERE outbox.notification_id = notifications.id
          AND notifications.kind = 'briefing'
          AND outbox.status IN ('pending', 'sending')
    """))
    op.execute(sa.text("""
        UPDATE notifications
        SET status = 'recorded'
        WHERE kind = 'briefing' AND status IN ('pending', 'quiet')
    """))


def downgrade():
    raise RuntimeError("Keep briefing plans disabled and preserve historical reports after retirement.")
