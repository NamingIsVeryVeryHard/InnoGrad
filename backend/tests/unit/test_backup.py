import json
import sqlite3
from dataclasses import replace

import pytest

from app.backup import backup, restore, verify_bundle
from app.harness.native import NativeSession, read_turn
from test_native_sessions import PI, SID, append


KEY = ("teacher", "teacher-id", "chat", "scope")


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "test.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE files(storage_key TEXT, sha256 TEXT)")
        db.execute("CREATE TABLE archives(id TEXT)")
    return path


def save_turns(database, *markers):
    turns = [{"planner_trace": {"native": marker}} for marker in markers]
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE query_conversation(turns_json TEXT)")
        db.execute("INSERT INTO query_conversation VALUES (?)", (json.dumps([{}, *turns]),))


def publish(files, runtime, text, prior=None, revision=None):
    with NativeSession(files / ".agent-sessions", *KEY, prior) as session:
        append(session.prepare(runtime), text, runtime.mode)
        marker = session.capture(text)
        if revision:
            session.save_revision(revision)
        session.publish()
        return marker


def test_backup_without_conversation_table(database, tmp_path):
    bundle = tmp_path / "bundle"
    report = backup(database, tmp_path / "files", bundle)
    assert restore(bundle, tmp_path / "restored") == report == {"files": 0, "archives": 0}


@pytest.mark.parametrize("mode", ["pi", "dsh"])
def test_restore_only_committed_native_history(database, tmp_path, mode):
    files, bundle, target = tmp_path / "files", tmp_path / "bundle", tmp_path / "target"
    runtime = replace(PI, mode=mode)
    first = publish(files, runtime, "first")
    last = publish(files, runtime, "last", first, revision="修订")
    save_turns(database, first, last)
    source = files / ".agent-sessions" / first["bucket"]
    with (source / f"{SID}.jsonl").open("ab") as log:
        log.write(b"uncommitted")
    (source / "work" / "auth.json").write_text("private")
    (source / f'{first["segment"]}.answer').write_text("stale")
    report = backup(database, files, bundle)
    saved = bundle / "files" / ".agent-sessions" / first["bucket"]
    assert {p.name for p in saved.iterdir()} == {f"{SID}.jsonl", f'{last["segment"]}.answer'}
    assert (saved / f"{SID}.jsonl").stat().st_size == last["end"]
    (saved / "auth.json").write_text("private")
    assert restore(bundle, target) == report
    root = target / "files" / ".agent-sessions"
    assert not (root / first["bucket"] / "auth.json").exists()
    assert read_turn(root, *KEY, first) == (None, "first")
    assert read_turn(root, *KEY, last) == (None, "修订")
    assert (root / first["bucket"]).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("part", ["root", "bucket", "answer"])
def test_backup_rejects_linked_session_paths(database, tmp_path, part):
    files, bundle = tmp_path / "files", tmp_path / "bundle"
    marker = publish(files, PI, "first", revision="corrected")
    save_turns(database, marker)
    root = files / ".agent-sessions"
    bucket = root / marker["bucket"]
    path = {"root": root, "bucket": bucket, "answer": bucket / f'{marker["segment"]}.answer'}[part]
    outside = path.rename(tmp_path / "outside")
    path.symlink_to(outside, target_is_directory=outside.is_dir())
    with pytest.raises(ValueError):
        backup(database, files, bundle)
    assert not list(bundle.rglob("*.answer"))


@pytest.mark.parametrize("damage", ["trailing", "missing", "revision", "symlink"])
def test_restore_rejects_damaged_native_bundle(database, tmp_path, damage):
    files, bundle = tmp_path / "files", tmp_path / "bundle"
    marker = publish(files, PI, "first", revision="corrected")
    save_turns(database, marker)
    backup(database, files, bundle)
    bucket = bundle / "files" / ".agent-sessions" / marker["bucket"]
    log = bucket / f"{SID}.jsonl"
    if damage == "trailing":
        log.write_bytes(log.read_bytes() + b"uncommitted")
    elif damage == "missing":
        log.unlink()
    elif damage == "revision":
        (bucket / f'{marker["segment"]}.answer').write_text("wrong")
    else:
        log.unlink()
        log.symlink_to(files / ".agent-sessions" / marker["bucket"] / log.name)
    with pytest.raises(ValueError):
        verify_bundle(bundle)
    with pytest.raises(ValueError):
        restore(bundle, tmp_path / "target")
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("key, value", [
    ("bucket", "../other"), ("id", "../auth"), ("segment", "../secret"),
    ("start", -1), ("end", 2**60), ("sha256", "0" * 64),
    ("segment", "0" * 64), ("revision", "0" * 64),
])
def test_backup_rejects_bad_earlier_checkpoint(database, tmp_path, key, value):
    files, bundle = tmp_path / "files", tmp_path / "bundle"
    first = publish(files, PI, "first")
    last = publish(files, PI, "last", first)
    save_turns(database, {**first, key: value}, last)
    with pytest.raises(ValueError):
        backup(database, files, bundle)
    assert (bundle / "INCOMPLETE").exists()
