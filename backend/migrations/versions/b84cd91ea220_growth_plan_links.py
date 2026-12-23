"""Link feedback and reflections to a specific research plan."""

from alembic import op

revision = "b84cd91ea220"
down_revision = "b7d91ae3f024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Inline references work without rebuilding growth_entries on SQLite.
    op.execute(
        "ALTER TABLE growth_entries ADD COLUMN plan_id VARCHAR(36) "
        "REFERENCES growth_entries(id)"
    )


def downgrade() -> None:
    op.drop_column("growth_entries", "plan_id")
