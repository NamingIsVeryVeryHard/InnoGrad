"""Local SQLite+immutable file backup. Restore only to a new isolated directory."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
from .db import now
from .harness.native import _log


def _native_logs(db, root):
    if not any(row[1] == "turns_json" for row in db.execute("PRAGMA table_info(query_conversation)")):
        return {}
    logs = {}
    for (raw,) in db.execute("SELECT turns_json FROM query_conversation"):
        for turn in json.loads(raw):
            marker = (turn.get("planner_trace") or {}).get("native")
            if marker is None:
                continue
            if (not re.fullmatch(r"[0-9a-f]{64}", marker["bucket"])
                    or type(marker["start"]) is not int or type(marker["end"]) is not int):
                raise ValueError("Invalid session checkpoint")
            bucket = root / marker["bucket"]
            if root.is_symlink() or bucket.is_symlink():
                raise ValueError("Invalid session directory")
            logs.setdefault(_log(bucket, marker), []).append(marker)
    return logs


def _native_files(db, root, *, exact):
    for path, markers in _native_logs(db, root).items():
        markers.sort(key=lambda marker: marker["end"])
        length = markers[-1]["end"]
        if not path.is_file():
            raise ValueError("Missing session log")
        with path.open("rb") as stream:
            data = memoryview(stream.read(length))
            if len(data) != length or (exact and stream.read(1)):
                raise ValueError("Session length mismatch")
        digest = hashlib.sha256()
        offset = 0
        for marker in markers:
            start, end = marker["start"], marker["end"]
            digest.update(data[offset:end])
            offset = end
            segment = hashlib.sha256(data[start:end]).hexdigest()
            if digest.hexdigest() != marker["sha256"] or segment != marker["segment"]:
                raise ValueError("Session integrity mismatch")
            if "revision" in marker:
                answer = path.with_name(f"{segment}.answer")
                if answer.is_symlink() or not answer.is_file() or answer.stat().st_size > 4 * 65536:
                    raise ValueError("Invalid session revision")
                revised = answer.read_bytes()
                if hashlib.sha256(revised).hexdigest() != marker["revision"]:
                    raise ValueError("Session revision integrity mismatch")
                yield answer, revised
        yield path, data


def _files(db, root, destination=None):
    if root.is_symlink():
        raise ValueError("Invalid file directory")
    if destination is not None:
        destination.mkdir(mode=0o700)
    files = db.execute("SELECT storage_key, sha256 FROM files").fetchall()
    for key, digest in files:
        if not key or key == ".." or Path(key).name != key:
            raise ValueError("Invalid storage key")
        path = root / key
        if path.is_symlink() or not path.is_file():
            raise ValueError("File missing or invalid")
        if destination is not None:
            shutil.copy2(path, destination / key)
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("File integrity mismatch")
    try:
        for path, data in _native_files(db, root / ".agent-sessions", exact=destination is None):
            if destination is not None:
                target = destination / path.relative_to(root)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                target.write_bytes(data)
                target.chmod(0o600)
    except (OSError, KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid native session history") from exc
    return len(files)


def verify_bundle(bundle):
    bundle = Path(bundle)
    database = bundle / "database.sqlite"
    if database.is_symlink() or not database.is_file():
        raise ValueError("Invalid backup database")
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Database integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("Foreign key check failed")
        files = _files(db, bundle / "files")
        archives = db.execute("SELECT COUNT(*) FROM archives").fetchone()[0]
    return {"files": files, "archives": archives}


def _snapshot(database, file_root, destination):
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as source:
        with sqlite3.connect(destination / "database.sqlite") as target:
            source.backup(target)
            _files(target, file_root, destination / "files")
    return verify_bundle(destination)


def backup(database, file_root, destination):
    database = Path(database)
    destination = Path(destination)
    if not database.is_file():
        raise ValueError("Source database does not exist")
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    try:
        report = _snapshot(database, Path(file_root), destination)
        (destination / "manifest.json").write_text(
            json.dumps({"created_at": now(), **report}), encoding="utf-8"
        )
        return report
    except Exception:
        # An incomplete bundle remains clearly marked and cannot be restored as valid.
        (destination / "INCOMPLETE").write_text(
            "Backup failed; do not use", encoding="utf-8"
        )
        raise


def restore(bundle, destination):
    bundle = Path(bundle)
    destination = Path(destination)
    manifest = bundle / "manifest.json"
    if (bundle / "INCOMPLETE").exists() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Incomplete backup")
    report = verify_bundle(bundle)
    if bundle.resolve() in destination.resolve().parents:
        raise ValueError("Restore destination cannot be inside backup")
    if destination.exists():
        raise ValueError("Refusing to overwrite an existing directory")
    destination.mkdir(parents=True, mode=0o700)
    _snapshot(bundle / "database.sqlite", bundle / "files", destination)
    shutil.copy2(manifest, destination / "manifest.json")
    return report


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    save = sub.add_parser("create")
    save.add_argument("--database", default="runtime/development.db")
    save.add_argument("--files", default="runtime/files")
    save.add_argument("--destination", required=True)
    load = sub.add_parser("restore")
    load.add_argument("--bundle", required=True)
    load.add_argument("--destination", required=True)
    args = parser.parse_args()
    print(
        backup(args.database, args.files, args.destination)
        if args.action == "create"
        else restore(args.bundle, args.destination)
    )


if __name__ == "__main__":
    main()
