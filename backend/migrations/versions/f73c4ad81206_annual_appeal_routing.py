"""将未申诉的年度报告自动冲突退回学生核对。"""

import hashlib
import json

from alembic import op
import sqlalchemy as sa

revision = "f73c4ad81206"
down_revision = "eb49a82df306"
branch_labels = None
depends_on = None


def _appealed_issues(connection, row):
    receipts = connection.execute(
        sa.text("""
            SELECT request_hash, response FROM idempotency
            WHERE user_id = :student AND operation = :operation
        """).columns(response=sa.JSON()),
        {
            "student": row.student_id,
            "operation": f"/api/v1/submissions/{row.id}/annual-review/appeal",
        },
    )
    matched = set()
    for digest, response in receipts:
        lock = response.get("lock_version")
        if response.get("state") != "disputed" or type(lock) is not int or lock < 1:
            continue
        for issue in row.issues:
            if not issue.get("student_note"):
                continue
            # 与旧版 replay() 对 Appeal.model_dump() 使用的散列格式一致。
            body = {
                "version_id": row.version_id,
                "issue_id": issue["id"],
                "note": issue["student_note"],
                "expected_lock_version": lock - 1,
            }
            payload = json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
            if hashlib.sha256(payload).hexdigest() == digest:
                matched.add(issue["id"])
                break
    return matched


def upgrade():
    connection = op.get_bind()
    rows = connection.execute(
        sa.text("""
            SELECT s.id, s.student_id, r.version_id, r.issues,
                   COALESCE(a.appeals, 0) AS appeals
            FROM submissions s JOIN annual_reviews r ON r.version_id = s.current_version_id
            LEFT JOIN (
                SELECT object_id, count(*) AS appeals FROM audit_logs
                WHERE action = 'annual_review.appealed' GROUP BY object_id
            ) a ON a.object_id = r.version_id
            WHERE s.kind = 'annual' AND s.status = 'pending_review' AND r.disputed
        """).columns(issues=sa.JSON())
    )
    reviews = sa.table(
        "annual_reviews",
        sa.column("version_id"),
        sa.column("issues", sa.JSON()),
        sa.column("disputed", sa.Boolean()),
    )
    for row in rows:
        appealed = _appealed_issues(connection, row)
        # 旧版审计仅记录版本。一旦有申诉无法定位，保留该版本的原有待办。
        if len(appealed) < row.appeals:
            continue
        issues = [
            {**issue, "state": "needs_evidence", "issue_kind": "conflicting_evidence"}
            if issue["state"] == "disputed" and issue["id"] not in appealed
            else issue
            for issue in row.issues
        ]
        disputed = any(issue["state"] == "disputed" for issue in issues)
        if issues != row.issues or not disputed:
            connection.execute(
                reviews.update()
                .where(reviews.c.version_id == row.version_id)
                .values(issues=issues, disputed=disputed)
            )


def downgrade():
    # 退回后学生可能已经补证，不能安全地恢复旧教师待办。
    pass
