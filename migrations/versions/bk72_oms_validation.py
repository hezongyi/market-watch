"""Validation jobs outside the execution worker."""

from alembic import op
from sqlalchemy import JSON, BigInteger, Column, String, UniqueConstraint, inspect, text

revision = "bk72_oms_validation"
down_revision = "bk71_oms_simulation"
branch_labels = depends_on = None


def upgrade():
    if "oms_validations" not in inspect(op.get_bind()).get_table_names():
        op.create_table(
            "oms_validations",
            Column("id", String(36), primary_key=True),
            Column("owner", String(100), nullable=False),
            Column("account_id", String(36), nullable=False, index=True),
            Column("request_key", String(100), nullable=False),
            Column("intent", String(64), nullable=False),
            Column("plan_id", String(36)),
            Column("mode", String(24), nullable=False),
            Column("status", String(16), nullable=False),
            Column("created_at", BigInteger(), nullable=False),
            Column("updated_at", BigInteger(), nullable=False),
            Column("frozen", JSON(), nullable=False),
            Column("report", JSON(), nullable=False),
            UniqueConstraint("owner", "account_id", "request_key"),
        )

        active = text("status IN ('queued','running')")
        op.create_index(
            "uq_validation_active_account",
            "oms_validations",
            ["account_id"],
            unique=True,
            postgresql_where=active,
            sqlite_where=active,
        )


def downgrade():
    raise RuntimeError("Use application rollback to preserve validation evidence")
