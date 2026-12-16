"""Enforce account ownership of trading command and broker archive evidence."""
from alembic import op
from sqlalchemy import inspect

revision = "bk69_oms_account_evidence"
down_revision = "bk68_oms_templates"
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    # Fresh SQLite test schemas already inline the constraints. PostgreSQL
    # creates the child constraints here, including on existing bk68 databases.
    if bind.dialect.name == "sqlite":
        return
    for table in ("trading_commands", "trading_archive_orders"):
        if not any(c["column_names"] == ["account_id", "id"] for c in inspect(bind).get_unique_constraints(table)):
            op.create_unique_constraint(f"uq_{table}_account_id", table, ["account_id","id"])
    for table, column, parent in [
        ("rule_runs","command","commands"),
        ("position_orders","command","commands"),
        ("position_orders","archive","archive_orders"),
    ]:
        name = f"fk_{table}_{column}_account"
        if not any(c["name"] == name for c in inspect(bind).get_foreign_keys("trading_"+table)):
            op.create_foreign_key(name, "trading_"+table, "trading_"+parent,
                                  ["account_id", column+"_id"], ["account_id","id"])


def downgrade():
    raise RuntimeError("Keep account-scoped evidence constraints during application rollback.")
