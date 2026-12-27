"""MCP intake and approvals"""

import sqlalchemy as sa
from alembic import op

revision = "7aad213b195a"
down_revision = "b84cd91ea220"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "intake_downloads",
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("owner_role", sa.String(length=30), nullable=False),
        sa.Column("file_id", sa.String(length=36), nullable=False),
        sa.Column("expires_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index(
        "ix_intake_downloads_expiry", "intake_downloads", ["expires_at"], unique=False
    )
    op.create_table(
        "intake_uploads",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("owner_role", sa.String(length=30), nullable=False),
        sa.Column("scope_ids", sa.JSON(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("updated_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_intake_uploads_owner", "intake_uploads", ["owner_id"], unique=False
    )
    op.create_table(
        "mcp_confirmations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("client_id", sa.String(length=128), nullable=False),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("scope_digest", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_mcp_confirmations_user_id"),
        "mcp_confirmations",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "mcp_subject_mappings",
        sa.Column("issuer", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("user_role", sa.String(length=30), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("allow_write", sa.Boolean(), nullable=False),
        sa.Column("tokens_valid_after", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("issuer", "subject"),
    )
    op.create_index(
        op.f("ix_mcp_subject_mappings_user_id"),
        "mcp_subject_mappings",
        ["user_id"],
        unique=False,
    )
    op.create_table(
        "paper_intake_pending",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "student_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("student_number", sa.String(length=100), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("year", sa.String(length=30), nullable=True),
        sa.Column("degree", sa.String(length=20), nullable=True),
        sa.Column("major", sa.String(length=100), nullable=True),
        sa.Column("direction", sa.String(length=200), nullable=True),
        sa.Column("stage", sa.String(length=60), nullable=True),
        sa.Column("manually_cleared", sa.String(length=80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("student_number"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index(
        "ix_student_records_name", "student_records", ["name"], unique=False
    )
    op.create_table(
        "intake_files",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("upload_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("media_type", sa.String(length=100), nullable=False),
        sa.Column("storage_key", sa.String(length=36), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("blocks", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("analysis_error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["intake_uploads.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key"),
        sa.UniqueConstraint("upload_id", "name", "sha256"),
    )
    op.create_index(
        "ix_intake_files_upload", "intake_files", ["upload_id"], unique=False
    )
    op.create_table(
        "intake_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("upload_id", sa.String(length=36), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("owner_role", sa.String(length=30), nullable=False),
        sa.Column("scope_ids", sa.JSON(), nullable=False),
        sa.Column("purpose", sa.String(length=20), nullable=False),
        sa.Column("selection_digest", sa.String(length=64), nullable=False),
        sa.Column("file_ids", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("processed_files", sa.Integer(), nullable=False),
        sa.Column("lease_until", sa.String(length=40), nullable=True),
        sa.Column("execution_token", sa.String(length=64), nullable=True),
        sa.Column("retry_keys", sa.JSON(), nullable=False),
        sa.Column("resolution_key", sa.String(length=300), nullable=True),
        sa.Column("resolution_answer", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("updated_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["intake_uploads.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("upload_id", "selection_digest"),
    )
    op.create_index(
        "ix_intake_jobs_claim",
        "intake_jobs",
        ["status", "lease_until", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_intake_jobs_owner_created",
        "intake_jobs",
        ["owner_id", "created_at", "id"],
        unique=False,
    )
    op.create_table(
        "mcp_personal_tokens",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("login_hash", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.String(length=128), nullable=False),
        sa.Column("resource", sa.String(length=512), nullable=False),
        sa.Column("user_role", sa.String(length=30), nullable=False),
        sa.Column("scope", sa.String(length=10), nullable=False),
        sa.Column("expires_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["login_hash"], ["login_sessions.token_hash"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_mcp_personal_tokens_login_hash"),
        "mcp_personal_tokens",
        ["login_hash"],
        unique=False,
    )
    op.create_table(
        "student_intake_issues",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("actor_id", sa.String(length=36), nullable=False),
        sa.Column("student_number", sa.String(length=100), nullable=True),
        sa.Column("reason", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("resolved_id", sa.String(length=36), nullable=True),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["resolved_id"],
            ["student_records.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_student_intake_issues_unmatched",
        "student_intake_issues",
        ["actor_id", "student_number", "reason", "resolved_id"],
        unique=False,
    )
    op.create_table(
        "student_record_sources",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("actor_id", sa.String(length=36), nullable=False),
        sa.Column("file_id", sa.String(length=100), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["student_records.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("student_id", "sha256"),
    )
    op.create_index(
        "ix_student_record_sources_student",
        "student_record_sources",
        ["student_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "student_record_supervisions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("teacher_id", sa.String(length=36), nullable=False),
        sa.Column("valid_from", sa.String(length=40), nullable=False),
        sa.Column("valid_to", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["student_records.id"],
        ),
        sa.ForeignKeyConstraint(
            ["teacher_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("student_id", "teacher_id"),
    )
    op.create_index(
        "ix_student_record_supervisions_teacher",
        "student_record_supervisions",
        ["teacher_id"],
        unique=False,
    )
    op.create_table(
        "intake_items",
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("key", sa.String(length=300), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("source_ids", sa.JSON(), nullable=False),
        sa.Column("receipt_id", sa.String(length=36), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.Column("updated_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["intake_jobs.id"],
        ),
        sa.PrimaryKeyConstraint("job_id", "key"),
    )
    op.create_table(
        "intake_receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("key", sa.String(length=300), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("source_ids", sa.JSON(), nullable=False),
        sa.Column("answer", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["intake_jobs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "version", "key"),
    )
    op.create_table(
        "paper_intake_aliases",
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("alias", sa.String(length=64), nullable=False),
        sa.Column("submission_id", sa.String(length=36), nullable=False),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["submissions.id"],
        ),
        sa.PrimaryKeyConstraint("student_id", "alias", "submission_id"),
    )
    op.create_index(
        "ix_paper_intake_aliases_submission",
        "paper_intake_aliases",
        ["submission_id"],
        unique=False,
    )
    op.create_table(
        "paper_intake_states",
        sa.Column("submission_id", sa.String(length=36), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["submissions.id"],
        ),
        sa.PrimaryKeyConstraint("submission_id"),
    )
    # Preserve existing IDs. Accounts without a verified student profile stay
    # readable through the legacy account view until their number is supplied.
    op.execute("""
        INSERT INTO student_records
        (id, student_number, user_id, name, year, degree, major, direction, stage, manually_cleared, version)
        SELECT u.id, p.number, u.id, u.name, p.year, p.degree, p.major, p.direction, p.stage, '', 1
        FROM users u JOIN student_profiles p ON p.user_id = u.id
        WHERE u.role = 'student' AND TRIM(p.number) <> ''
    """)


def downgrade() -> None:
    op.drop_table("paper_intake_states")
    op.drop_index(
        "ix_paper_intake_aliases_submission", table_name="paper_intake_aliases"
    )
    op.drop_table("paper_intake_aliases")
    op.drop_table("intake_receipts")
    op.drop_table("intake_items")
    op.drop_index(
        "ix_student_record_supervisions_teacher",
        table_name="student_record_supervisions",
    )
    op.drop_table("student_record_supervisions")
    op.drop_index(
        "ix_student_record_sources_student", table_name="student_record_sources"
    )
    op.drop_table("student_record_sources")
    op.drop_index(
        "ix_student_intake_issues_unmatched", table_name="student_intake_issues"
    )
    op.drop_table("student_intake_issues")
    op.drop_index(
        op.f("ix_mcp_personal_tokens_login_hash"), table_name="mcp_personal_tokens"
    )
    op.drop_table("mcp_personal_tokens")
    op.drop_index("ix_intake_jobs_owner_created", table_name="intake_jobs")
    op.drop_index("ix_intake_jobs_claim", table_name="intake_jobs")
    op.drop_table("intake_jobs")
    op.drop_index("ix_intake_files_upload", table_name="intake_files")
    op.drop_table("intake_files")
    op.drop_index("ix_student_records_name", table_name="student_records")
    op.drop_table("student_records")
    op.drop_table("paper_intake_pending")
    op.drop_index(
        op.f("ix_mcp_subject_mappings_user_id"), table_name="mcp_subject_mappings"
    )
    op.drop_table("mcp_subject_mappings")
    op.drop_index(op.f("ix_mcp_confirmations_user_id"), table_name="mcp_confirmations")
    op.drop_table("mcp_confirmations")
    op.drop_index("ix_intake_uploads_owner", table_name="intake_uploads")
    op.drop_table("intake_uploads")
    op.drop_index("ix_intake_downloads_expiry", table_name="intake_downloads")
    op.drop_table("intake_downloads")
