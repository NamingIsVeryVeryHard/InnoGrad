"""Join Chromium, SQLite, native SSE and downloaded files for both ECNU runs."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys


def native_response(path):
    text = ""
    for line in path.read_text().splitlines():
        if line.startswith("data:") and line[5:].strip().startswith("{"):
            event = json.loads(line[5:])["event"]
            if event["type"] == "text_start":
                text = ""
            if event["type"] == "text_delta":
                text += event["delta"]
            if event["type"] == "done" and event["persisted"]:
                return json.loads(text.strip().removeprefix("```json").removesuffix("```"))
    raise ValueError(f"No completed review in {path}")


def inspect(directory, db):
    events = {row["event"]: row["value"] for row in
              map(json.loads, (directory / "events.jsonl").read_text().splitlines())}
    document = events["submission"]
    version = document["version"]["version_id"]
    root = directory.parents[2]
    sample = directory.name
    supplement = events["supplement"]["request"]
    jobs = []
    for step in ("initial", "reviewed"):
        job_id = events[step]["id"]
        job = db.execute("select * from ai_jobs where id=?", (job_id,)).fetchone()
        pack = json.loads(job["input_pack"])
        assert job["version_id"] == pack["version_id"] == version
        assert job["submission_id"] == document["id"]
        wire = sorted((root / "native-wire" / job_id).glob("*/review-input.json"),
                      key=lambda path: int(path.parent.name.split("-", 1)[0]))
        assert wire and len(wire) == job["attempts"]
        payload = json.loads(wire[-1].read_text())
        assert payload["version_id"] == version and payload["form"] == pack["snapshot"]["form"]
        if step == "reviewed":
            assert job_id == events["supplement"]["job"]
            choice = next(item for item in payload["clarifications"] if item["rule_id"] == supplement["issue_id"])
            assert supplement["version_id"] == version
            assert choice["statement"] == supplement["note"]
            assert choice["file_id"] == supplement["file_id"] and choice["page_number"] == supplement["page_number"] == 2
            expected = [line["source_id"] for line in payload["blocks"]
                        if line["file_id"] == choice["file_id"] and line["page_number"] == 2]
            assert choice["selected_source_ids"] == expected == ["S5", "S6", "S7", "S8"]
        else:
            assert job_id == document["version"]["ai_job_id"] and not payload["clarifications"]
        raw = native_response(wire[-1].with_name("response.sse"))
        jobs.append({"id": job_id, "model": json.loads(job["config"])["model"],
                     "attempts": job["attempts"], "status": job["status"],
                     "native": raw, "wire": str(wire[-1].parent.relative_to(root))})
    outcome = events["outcome"]
    archives = db.execute("select id from archives where version_id=?", (version,)).fetchall()
    assert len(archives) == len(outcome["decisions"]) == (1 if sample == "positive" else 0)
    issues = outcome["annual_review"]["issues"]
    assert outcome["annual_review"]["state"] == ("archived" if sample == "positive" else "needs_evidence")
    assert "0 份材料待我审核" in (directory / "teacher-home.txt").read_text()
    assert "暂无审核任务" in (directory / "teacher-queue.txt").read_text()
    hashes = []
    for meta in pack["files"]:
        original = (root / "files" / meta["storage_key"]).read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        assert digest == meta["sha256"]
        hashes.append(digest)
        if sample == "positive":
            assert original == (directory / "download.pdf").read_bytes()
            record, = json.loads((directory / "manifest.json").read_text())["records"]
            assert record["archive_id"] == archives[0]["id"] and record["version_id"] == version
            assert record["files"] == [{"file_id": meta["id"], "name": meta["name"], "size": len(original), "sha256": digest}]
    return {"model": root.name, "round": directory.parent.name, "case": sample,
            "submission": document["id"], "version": version, "jobs": jobs, "archives": len(archives),
            "state": outcome["annual_review"]["state"], "issues": issues, "files": hashes,
            "form": payload["form"], "note": supplement["note"]}


def main(root):
    results = []
    for model in ("qwen", "deepseek"):
        with sqlite3.connect((root / model / "acceptance.db").as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            for trial in ("1", "2"):
                for case in ("positive", "negative", "conflict"):
                    results.append(inspect(root / model / "browser-runs" / trial / case, db))
            assert db.execute("select count(*) from ai_jobs").fetchone()[0] == 12
    assert len({json.dumps(item["form"]) for item in results}) == len({item["note"] for item in results}) == 1
    for case in {"positive", "negative", "conflict"}:
        assert len({tuple(item["files"]) for item in results if item["case"] == case}) == 1
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
