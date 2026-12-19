"""Add stable position, management generation and rule occurrence identities."""
from alembic import op
from alerts.trading import models as m

revision = "bk67_oms_positions"
down_revision = "bk66_oms_plan_history_merge"
branch_labels = depends_on = None


def upgrade():
    for model in (m.TradingGroup, m.Position, m.Assignment, m.RuleRun, m.PositionOrder):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    raise RuntimeError("Retain imported broker records, positions and execution evidence on application rollback.")
