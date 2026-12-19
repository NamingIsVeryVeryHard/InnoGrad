"""Add persistent review notifications for ordinary submission outcomes."""

import sqlalchemy as sa
from alembic import op

revision: str = "9c4e2a7f1b8d"
down_revision: str = "78241bc927af"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "review_notifications",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "user_id", sa.String(length=36), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column(
            "submission_id",
            sa.String(length=36),
            sa.ForeignKey("submissions.id"),
            nullable=False,
        ),
        sa.Column(
            "version_id",
            sa.String(length=36),
            sa.ForeignKey("submission_versions.id"),
            nullable=False,
        ),
        sa.Column("outcome", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("read_at", sa.String(length=40), nullable=True),
        sa.UniqueConstraint(
            "version_id",
            "outcome",
            name="uq_review_notifications_version_outcome",
        ),
    )
    op.create_index(
        "ix_review_notifications_user_created",
        "review_notifications",
        ["user_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_review_notifications_user_created",
        table_name="review_notifications",
    )
    op.drop_table("review_notifications")
