"""Check new and migrated modules in full and compare legacy diagnostics to Git."""

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
MIGRATED = {
    "app/teacher_agent/achievements.py",
    "app/teacher_agent/native_ui.py",
    "app/teacher_agent/surface.py",
    "check_python.py",
    "verify_local.py",
    "tests/unit/test_teacher_agent_achievements.py",
    "tests/unit/test_teacher_native_ui.py",
}


class Diagnostic(NamedTuple):
    file: Path
    rule: str
    message: str
    line: int


def diagnostics(root: Path, files: list[str], command: list[str]) -> list[Diagnostic]:
    if not files:
        return []
    result = subprocess.run(
        [*command, *files],
        cwd=root,
        stdout=subprocess.PIPE,
        check=False,
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    report = json.loads(result.stdout)
    if command[0] == "basedpyright":
        items = [
            Diagnostic(
                Path(item["file"]).relative_to(root),
                item.get("rule", item["severity"]),
                item["message"],
                item["range"]["start"]["line"] + 1,
            )
            for item in report["generalDiagnostics"]
        ]
    else:
        items = [
            Diagnostic(
                Path(item["filename"]).relative_to(root),
                item["code"],
                item["message"],
                item["location"]["row"],
            )
            for item in report
        ]
    if not items:
        result.check_returncode()
    return items


def check(base: Path) -> bool:
    paths = subprocess.check_output(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "*.py", "*.pyi"],
        cwd=ROOT,
        text=True,
    )
    files = sorted({name for name in paths.split("\0") if (ROOT / name).is_file()})
    legacy = [
        name for name in files if name not in MIGRATED and (base / name).is_file()
    ]
    failed = False
    for command in (
        ["ruff", "format", "--check", "--output-format=json"],
        ["ruff", "check", "--output-format=json"],
        ["basedpyright", "--outputjson", "--pythonpath", sys.executable],
    ):
        # Count identical findings per file so line shifts don't create failures.
        previous = Counter(
            (item.file, item.rule, item.message)
            for item in diagnostics(base, legacy, command)
        )
        for item in diagnostics(ROOT, files, command):
            key = (item.file, item.rule, item.message)
            if previous[key]:
                previous[key] -= 1
                continue
            print(f"{item.file}:{item.line}: {item.rule} {item.message}")
            failed = True
    return not failed


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        archive = Path(directory) / "base.zip"
        base = Path(directory).resolve() / "backend"
        revision = os.environ.get("PYTHON_CHECK_BASE", "HEAD")
        subprocess.run(
            ["git", "archive", "--format=zip", "-o", archive, revision, "backend"],
            cwd=ROOT.parent,
            check=True,
        )
        with ZipFile(archive) as snapshot:
            snapshot.extractall(directory)
        (base / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
        sys.exit(0 if check(base) else 1)
