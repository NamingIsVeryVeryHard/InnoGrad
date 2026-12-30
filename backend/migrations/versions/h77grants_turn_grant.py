"""Persist active teacher tool grants across API workers."""

import sqlalchemy as sa
from alembic import op

revision = "h77grants"
down_revision = "e4a05d85b232"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "turn_grant",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("query_conversation.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("run_key", sa.String(100), nullable=False),
        sa.Column("owner", sa.String(36), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("accepting", sa.Boolean(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("turn_grant")
