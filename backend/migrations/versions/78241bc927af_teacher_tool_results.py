"""Keep the tool response for each teacher query run."""

from alembic import op
import sqlalchemy as sa

revision = "78241bc927af"
down_revision = "493bafdc76ac"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("query_run", sa.Column("result", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("query_run", "result")
