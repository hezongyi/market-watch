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
    # Keep the retirement migration runnable against SQLite, which is used for
    # the upgrade-path tests, while preserving millisecond timestamps in
    # PostgreSQL deployments.
    dialect = op.get_bind().dialect.name
    updated_at = (
        "CAST(strftime('%s', 'now') AS INTEGER) * 1000"
        if dialect == "sqlite"
        else "CAST(EXTRACT(EPOCH FROM clock_timestamp()) * 1000 AS BIGINT)"
    )
    op.execute(sa.text(f"""
        UPDATE briefing_plans
        SET enabled = false, next_run_at = NULL,
            revision = revision + 1,
            updated_at = {updated_at}
        WHERE id = 'daily-morning' AND enabled = true
    """))
    op.execute(sa.text("""
        UPDATE outbox
        SET status = 'cancelled', error = '市场简报功能已退役', lease_until = NULL
        WHERE notification_id IN (
            SELECT id FROM notifications WHERE kind = 'briefing'
        )
          AND status IN ('pending', 'sending')
    """))
    op.execute(sa.text("""
        UPDATE notifications
        SET status = 'recorded'
        WHERE kind = 'briefing' AND status IN ('pending', 'quiet')
    """))


def downgrade():
    raise RuntimeError("Keep briefing plans disabled and preserve historical reports after retirement.")
