"""年度报告按版本保存审核疑点和处理结果。"""

from alembic import op
import sqlalchemy as sa

revision = "eb49a82df306"
down_revision = "a41d9e20c602"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "annual_reviews",
        sa.Column(
            "version_id",
            sa.String(36),
            sa.ForeignKey("submission_versions.id"),
            primary_key=True,
        ),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("ai_jobs.id"), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
        sa.Column("disputed", sa.Boolean(), nullable=False),
    )


def downgrade():
    op.drop_table("annual_reviews")
