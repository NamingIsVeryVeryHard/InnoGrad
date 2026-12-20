"""Track the assessment review window and freeze ranks on publication."""

import sqlalchemy as sa
from alembic import op

revision = "b7d91ae3f024"
down_revision = "d3f4a8c2e910"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cultivation_tasks",
        sa.Column(
            "publication_status", sa.String(24), nullable=False, server_default="draft"
        ),
    )
    op.add_column("cultivation_tasks", sa.Column("review_deadline", sa.String(40)))
    op.add_column("cultivation_tasks", sa.Column("published_at", sa.String(40)))
    op.add_column("cultivation_tasks", sa.Column("publish_note", sa.Text()))
    op.add_column("assessment_reviews", sa.Column("published_rank", sa.Integer()))
    op.execute(
        """UPDATE cultivation_tasks SET publication_status = 'reviewing'
           WHERE id IN (SELECT task_id FROM submissions
                        WHERE current_version_id IS NOT NULL
                          AND kind IN ('scholarship', 'midterm'))"""
    )


def downgrade() -> None:
    op.drop_column("assessment_reviews", "published_rank")
    for column in (
        "publish_note",
        "published_at",
        "review_deadline",
        "publication_status",
    ):
        op.drop_column("cultivation_tasks", column)
