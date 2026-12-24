"""Add account-scoped control and request facts without changing existing approvals."""

from alembic import op
from sqlalchemy import JSON, BigInteger, Column, ForeignKeyConstraint, String, inspect

revision = "bk70_oms_workflow"
down_revision = "bk69_oms_account_evidence"
branch_labels = depends_on = None


def upgrade():
    tables = inspect(op.get_bind()).get_table_names()
    if "trading_plan_controls" not in tables:
        op.create_table(
            "trading_plan_controls",
            Column("plan_id", String(36), primary_key=True),
            Column("account_id", String(36), nullable=False, index=True),
            Column("sequence", BigInteger, nullable=False),
            Column("facts", JSON, nullable=False),
            ForeignKeyConstraint(
                ["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]
            ),
        )
    if "trading_workflow_receipts" not in tables:
        op.create_table(
            "trading_workflow_receipts",
            Column("account_id", String(36), primary_key=True),
            Column("key", String(100), primary_key=True),
            Column("subject", String(80), nullable=False),
            Column("operation", String(50), nullable=False),
            ForeignKeyConstraint(
                ["account_id", "key"], ["trading_requests.account_id", "trading_requests.key"]
            ),
        )


def downgrade():
    raise RuntimeError("Keep control and receipt evidence during application rollback")
