"""Join the OMS order-link and briefing-retirement migration branches."""

revision = "bk66_oms_plan_history_merge"
down_revision = ("bk64_retire_market_briefings", "bk65_trading_order_links")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    raise RuntimeError("Retain imported broker records and both independent migration branches during rollback.")
