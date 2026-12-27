"""Delegated draft grants"""

import sqlalchemy as sa
from alembic import op

revision = "52ed0da88b43"
down_revision = "7aad213b195a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_submission_grants",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("submission_id", sa.String(length=36), nullable=False),
        sa.Column("delegate_id", sa.String(length=36), nullable=False),
        sa.Column("delegate_role", sa.String(length=30), nullable=False),
        sa.Column("supervision_id", sa.String(length=36), nullable=False),
        sa.Column("supervision_from", sa.String(length=40), nullable=False),
        sa.Column("draft_version_id", sa.String(length=36), nullable=True),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.String(length=40), nullable=False),
        sa.Column("expires_at", sa.String(length=40), nullable=False),
        sa.Column("revoked_at", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(
            ["delegate_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["submissions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("student_id", "submission_id", "delegate_id"),
    )
    op.create_index(
        "ix_mcp_submission_grants_delegate",
        "mcp_submission_grants",
        ["delegate_id", "id"],
        unique=False,
    )
    op.create_table(
        "mcp_grant_events",
        sa.Column("audit_id", sa.String(length=36), nullable=False),
        sa.Column("grant_id", sa.String(length=36), nullable=False),
        sa.Column("grant_version", sa.Integer(), nullable=False),
        sa.Column("lock_version", sa.Integer(), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["audit_id"],
            ["audit_logs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["grant_id"],
            ["mcp_submission_grants.id"],
        ),
        sa.PrimaryKeyConstraint("audit_id"),
    )
    op.create_index(
        op.f("ix_mcp_grant_events_grant_id"),
        "mcp_grant_events",
        ["grant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_mcp_grant_events_grant_id"), table_name="mcp_grant_events")
    op.drop_table("mcp_grant_events")
    op.drop_index(
        "ix_mcp_submission_grants_delegate", table_name="mcp_submission_grants"
    )
    op.drop_table("mcp_submission_grants")
