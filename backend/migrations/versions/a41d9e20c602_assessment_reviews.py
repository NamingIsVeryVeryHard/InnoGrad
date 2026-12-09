"""Version-bound scholarship and midterm teacher assessment results."""
from alembic import op
import sqlalchemy as sa

revision = "a41d9e20c602"
down_revision = "5f2e71c609bd"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("assessment_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("version_id", sa.String(36), sa.ForeignKey("submission_versions.id"), nullable=False, unique=True),
        sa.Column("reviewer_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conclusion", sa.String(30), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False))


def downgrade():
    op.drop_table("assessment_reviews")
