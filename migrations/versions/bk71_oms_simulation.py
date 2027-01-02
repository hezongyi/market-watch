"""Isolated OMS simulation sessions. Existing trading tables are untouched."""
from alembic import op
from sqlalchemy import JSON, BigInteger, Column, String, inspect

revision = "bk71_oms_simulation"
down_revision = "bk70_oms_workflow"
branch_labels = depends_on = None


def upgrade():
    if "oms_simulations" not in inspect(op.get_bind()).get_table_names():
        op.create_table(
            "oms_simulations",
            Column("id", String(36), primary_key=True),
            Column("owner", String(100), nullable=False),
            Column("version", BigInteger, nullable=False),
            Column("updated_at", BigInteger, nullable=False),
            Column("status", String(20), nullable=False),
            Column("checkpoint", JSON, nullable=False),
            Column("view", JSON, nullable=False),
            Column("receipts", JSON, nullable=False),
        )


def downgrade():
    raise RuntimeError("Keep simulation evidence on rollback")
