import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from app.seed_portrait_review import build


def test_review_seed_isolated_and_linked(tmp_path: Path) -> None:
    target = tmp_path / "review"
    build(target)
    credentials = target / "accounts.json"
    original = credentials.read_bytes()
    assert "teacher" in json.loads(original)
    with pytest.raises(FileExistsError):
        build(target)
    assert credentials.read_bytes() == original
    db = sqlite3.connect(target / "review.db")
    try:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert (
            db.execute("SELECT count(*) FROM users WHERE role='student'").fetchone()[0]
            == 22
        )
        assert db.execute("SELECT count(*) FROM login_sessions").fetchone()[0] == 0
        assert (
            db.execute("SELECT count(*) FROM portrait_snapshots").fetchone()[0] == 123
        )
        assert db.execute("SELECT count(*) FROM growth_entries").fetchone()[0] == 307
        assert (
            db.execute(
                """SELECT count(*) FROM growth_entries e JOIN growth_entries p ON p.id=e.plan_id
               WHERE e.student_id=p.student_id AND e.period=p.period
               AND p.kind IN ('goal','milestone')"""
            ).fetchone()[0]
            == 66
        )
        assert not db.execute(
            """SELECT e.id FROM growth_entries e JOIN submission_versions v ON v.id=e.source_version_id
            JOIN submissions s ON s.id=v.submission_id WHERE e.student_id!=s.student_id"""
        ).fetchall()
        assert (
            db.execute(
                """SELECT count(*) FROM submissions WHERE effective_archive_id IS NOT NULL
               AND kind IN ('paper','competition','exchange','patent','software_copyright','research_project')"""
            ).fetchone()[0]
            == 96
        )
        groups = db.execute(
            """SELECT count(DISTINCT s.student_id) FROM submissions s
            JOIN archives a ON s.effective_archive_id=a.id JOIN submission_versions v ON v.id=a.version_id
            WHERE s.kind='research_project'
            GROUP BY json_extract(v.snapshot,'$.form.approving_institution'),
            coalesce(json_extract(v.snapshot,'$.form.project_number'),s.id)"""
        ).fetchall()
        assert sorted(r[0] for r in groups) == [1] * 3 + [2] * 10
        files = db.execute("SELECT storage_key,sha256 FROM files").fetchall()
        assert len(files) == 152
        for key, expected in files:
            assert (
                hashlib.sha256((target / "files" / key).read_bytes()).hexdigest()
                == expected
            )
    finally:
        db.close()
