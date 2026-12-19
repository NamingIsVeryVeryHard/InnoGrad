from alembic import op
import sqlalchemy as sa

revision = "493bafdc76ac"
down_revision = "2c8ce215b9ad"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_preference",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("role", sa.String(30), primary_key=True),
        sa.Column("preferences", sa.JSON(), nullable=False),
    )
    op.create_table(
        "agent_run",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("query_conversation.id"), primary_key=True),
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("runtime", sa.String(20), nullable=False),
        sa.Column("scope_digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("owner", sa.String(36), nullable=False),
        sa.Column("lease_until", sa.String(40), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )
    op.create_index("ix_agent_run_lease_until", "agent_run", ["lease_until"])
    op.create_index("ix_agent_run_owner_updated", "agent_run", ["user_id", "updated_at"])


def downgrade():
    op.drop_table("agent_run")
    op.drop_table("agent_preference")
