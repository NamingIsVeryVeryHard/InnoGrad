"""Portfolio imports"""

import sqlalchemy as sa
from alembic import op

revision = "e4a05d85b232"
down_revision = "52ed0da88b43"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "portfolio_works",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "portfolio_aliases",
        sa.Column("alias", sa.String(length=64), nullable=False),
        sa.Column("work_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(["work_id"], ["portfolio_works.id"]),
        sa.PrimaryKeyConstraint("alias"),
    )
    op.create_index("ix_portfolio_aliases_work", "portfolio_aliases", ["work_id"])
    op.create_table(
        "portfolio_contributions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("work_id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=True),
        sa.Column("student_number", sa.String(length=100), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("item_key", sa.String(length=300), nullable=False),
        sa.Column("actor_id", sa.String(length=36), nullable=False),
        sa.Column("file_id", sa.String(length=100), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("author_order", sa.Integer(), nullable=True),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("aliases", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("revoked_at", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["job_id"], ["intake_jobs.id"]),
        sa.ForeignKeyConstraint(["student_id"], ["student_records.id"]),
        sa.ForeignKeyConstraint(["work_id"], ["portfolio_works.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "item_key", "student_number"),
    )
    op.create_index(
        "ix_portfolio_contributions_student",
        "portfolio_contributions",
        ["student_id", "revoked_at"],
    )
    op.create_index(
        "ix_portfolio_contributions_work",
        "portfolio_contributions",
        ["work_id", "revoked_at"],
    )
    op.create_table(
        "portfolio_profile_effects",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("student_number", sa.String(length=100), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("item_key", sa.String(length=300), nullable=False),
        sa.Column("actor_id", sa.String(length=36), nullable=False),
        sa.Column("file_id", sa.String(length=100), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created", sa.Boolean(), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("reverted_at", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["job_id"], ["intake_jobs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "item_key"),
    )
    op.create_index(
        "ix_portfolio_profile_effects_student",
        "portfolio_profile_effects",
        ["student_id", "reverted_at"],
    )


def downgrade() -> None:
    op.drop_table("portfolio_profile_effects")
    op.drop_table("portfolio_contributions")
    op.drop_table("portfolio_aliases")
    op.drop_table("portfolio_works")
