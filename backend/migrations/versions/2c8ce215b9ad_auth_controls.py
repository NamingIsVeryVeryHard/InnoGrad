"""Track login failures, session activity, and authentication audit results."""

from datetime import datetime, timedelta

import sqlalchemy as sa
from alembic import op

revision = "2c8ce215b9ad"
down_revision = "f73c4ad81206"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "login_attempts",
        sa.Column("username_hash", sa.String(64), primary_key=True),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.String(40)),
    )
    op.add_column("login_sessions", sa.Column("last_activity_at", sa.String(40)))
    sessions = sa.table(
        "login_sessions",
        sa.column("token_hash", sa.String(64)),
        sa.column("expires_at", sa.String(40)),
        sa.column("last_activity_at", sa.String(40)),
    )
    connection = op.get_bind()
    for token_hash, expires_at in connection.execute(
        sa.select(sessions.c.token_hash, sessions.c.expires_at)
    ):
        issued_at = datetime.fromisoformat(expires_at) - timedelta(hours=8)
        connection.execute(
            sessions.update()
            .where(sessions.c.token_hash == token_hash)
            .values(last_activity_at=issued_at.isoformat())
        )
    with op.batch_alter_table("login_sessions") as batch:
        batch.alter_column(
            "last_activity_at", existing_type=sa.String(40), nullable=False
        )

    with op.batch_alter_table("audit_logs") as batch:
        batch.alter_column("actor_id", existing_type=sa.String(36), nullable=True)
        batch.alter_column(
            "object_id", existing_type=sa.String(36), type_=sa.String(64)
        )
        batch.add_column(sa.Column("result", sa.String(20)))
    op.execute("UPDATE audit_logs SET result = 'success' WHERE action = 'login'")


def downgrade():
    connection = op.get_bind()
    if connection.scalar(
        sa.text(
            "SELECT 1 FROM audit_logs WHERE actor_id IS NULL OR result = 'failure' LIMIT 1"
        )
    ):
        raise RuntimeError(
            "The previous audit schema cannot preserve authentication failures"
        )

    with op.batch_alter_table("audit_logs") as batch:
        batch.drop_column("result")
        batch.alter_column(
            "object_id", existing_type=sa.String(64), type_=sa.String(36)
        )
        batch.alter_column("actor_id", existing_type=sa.String(36), nullable=False)
    with op.batch_alter_table("login_sessions") as batch:
        batch.drop_column("last_activity_at")
    op.drop_table("login_attempts")
