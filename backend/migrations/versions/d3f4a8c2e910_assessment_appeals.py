"""Add assessment_appeals table for scholarship and midterm grade appeals."""

import sqlalchemy as sa
from alembic import op

revision: str = "d3f4a8c2e910"
down_revision: str = "b9121d543e71"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "assessment_appeals",
        sa.Column("id", sa.String(length=36), primary_key=True),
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
        sa.Column(
            "student_id",
            sa.String(length=36),
            sa.ForeignKey("users.id"),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("response", sa.Text(), nullable=True),
        sa.Column(
            "resolved_by",
            sa.String(length=36),
            sa.ForeignKey("users.id"),
            nullable=True,
        ),
        sa.Column("original_result", sa.JSON(), nullable=False),
        sa.Column("updated_result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("resolved_at", sa.String(length=40), nullable=True),
    )
    op.create_index(
        "ix_assessment_appeals_version_created",
        "assessment_appeals",
        ["version_id", "created_at"],
    )
    op.create_index(
        "ix_assessment_appeals_submission_created",
        "assessment_appeals",
        ["submission_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_assessment_appeals_submission_created",
        table_name="assessment_appeals",
    )
    op.drop_index(
        "ix_assessment_appeals_version_created",
        table_name="assessment_appeals",
    )
    op.drop_table("assessment_appeals")
