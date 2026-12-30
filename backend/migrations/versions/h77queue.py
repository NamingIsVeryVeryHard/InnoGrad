"""Bound the wait and automatic recovery of queued teacher turns."""

import sqlalchemy as sa
from alembic import op

revision = "h77queue"
down_revision = "h77runner"


def upgrade() -> None:
    op.add_column("agent_run", sa.Column("queue_deadline", sa.String(40)))
    op.add_column(
        "agent_run",
        sa.Column("recovery_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "ix_agent_run_waiting", "agent_run", ["status", "lease_until", "updated_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_agent_run_waiting", table_name="agent_run")
    op.drop_column("agent_run", "recovery_count")
    op.drop_column("agent_run", "queue_deadline")
