"""Persist queued teacher turns and their live controls."""

import sqlalchemy as sa
from alembic import op

revision = "h77runner"
down_revision = "h77grants"


def upgrade() -> None:
    op.add_column("agent_run", sa.Column("queued_session", sa.String(36)))
    op.create_index(
        "ix_agent_run_queued_session", "agent_run", ["queued_session"], unique=True
    )
    for name in ("request", "steering", "preview"):
        op.add_column("agent_run", sa.Column(name, sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_index("ix_agent_run_queued_session", table_name="agent_run")
    for name in ("preview", "steering", "request", "queued_session"):
        op.drop_column("agent_run", name)
