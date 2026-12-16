"""Account-scoped trading template revisions."""
from alembic import op
from alerts.trading.models import TemplateRevision

revision = "bk68_oms_templates"
down_revision = "bk67_oms_positions"
branch_labels = depends_on = None


def upgrade():
    TemplateRevision.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    raise RuntimeError("Retain imported broker records, templates and execution evidence on application rollback.")
