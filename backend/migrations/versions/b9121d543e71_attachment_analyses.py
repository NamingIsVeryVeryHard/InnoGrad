"""Keep draft extraction separate from the review of a submitted version."""

import sqlalchemy as sa
from alembic import op

revision = "b9121d543e71"
down_revision = "9c4e2a7f1b8d"


def upgrade() -> None:
    op.create_table(
        "attachment_analyses",
        sa.Column(
            "file_id", sa.String(36), sa.ForeignKey("files.id"), primary_key=True
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("lease_until", sa.String(40)),
        sa.Column("use_agent", sa.Boolean(), nullable=False),
        sa.Column("blocks", sa.JSON(), nullable=False),
        sa.Column("candidates", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text()),
    )


def downgrade() -> None:
    op.drop_table("attachment_analyses")
