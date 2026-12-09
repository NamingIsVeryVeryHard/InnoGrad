import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from app.submissions import review
from benchmarks.annual_innoagent_acceptance import notice_pdf


ROOT = Path(__file__).resolve().parent
ORIGINAL = ROOT.parent / "uat-annual-20261206-cc95c7c"
JOBS = {
    "qwen": ("4325e3d1-cfad-47d7-adbb-6d8669ef9603", "562580a5-a935-425d-b3c7-a65b4d29774f"),
    "deepseek": ("a5c29148-0449-4a21-9f7c-394a589e7cd4", "543509de-182d-4854-899b-ab0222ac3eaa"),
}
NEW_JOBS = {
    "qwen": ("c2bf6496-f8d1-408a-92be-0f1597e8c657", "f557b279-2a0b-41ad-9fad-7faa8e22115a"),
    "deepseek": ("cc5e3636-6cfa-4aab-8830-f0e4cdd0ca50", "6c8b6000-3d46-42d9-bac4-2448e156233e"),
}
FOCUS = (
    "复审时，clarifications 是学生对相应 rule_id 选择或更新的申报对象及原件位置。"
    "selected_source_ids 是系统按所选附件、页码或段落绑定的当前批原文行；先核验这些原文。"
    "若原文中的名称和归属与申报一致，且原件与补证指认相符，按这条记录核验事实。"
    "冻结表单中原先未指定记录、未填编号或列出多个候选，不表示补证后仍未选择；"
    "无需把已指出的页码或原件编号重复填入表单，也不得把此事写成 limitations。"
    "其他记录即使同名同作者，也不可借来补足所选记录的事实或用其缺失否定该事实。"
    "仍须对照可能属于同一记录的其他原件；同一记录的真实冲突应保留两处原文。"
    "位置、名称、归属或编号存在实质不符，原件事实缺失，或材料确实无法核验时，保留疑点或限制。"
    "补证文字本身不证明事实；把选中位置支持的原文（含相关名称、归属、编号和事实）作为引文。"
)
FOLLOW_UP = (
    "unresolved_checks 是初审仍待核验的其他检查项，之前的说明仅提供问题背景。"
    "逐一按原 rule_id 重新输出，不能并入其他规则或略过。明确的选定记录可作为相关检查共同的定位线索。"
    "每项仍须由原件独立支持。对其他事实不得因本次选定记录而消除疑点。"
)


def original_jobs(model, *, fresh=False):
    site = (
        ROOT.parent / "annual-red-20261207/baseline" / model if fresh
        else ORIGINAL if model == "qwen" else ORIGINAL / "deepseek"
    )
    with sqlite3.connect((site / "acceptance.db").as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        jobs = []
        for job_id in (NEW_JOBS if fresh else JOBS)[model]:
            row = dict(db.execute(
                """SELECT id, version_id, submission_id, input_pack, config, status,
                          attempts, result, error FROM ai_jobs WHERE id = ?""", (job_id,)
            ).fetchone())
            for key in ("input_pack", "config", "result"):
                row[key] = json.loads(row[key])
            data = (site / "files" / row["input_pack"]["files"][0]["storage_key"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == row["input_pack"]["files"][0]["sha256"]
            jobs.append(row)
    return jobs, data


def pdf_meta(base, filename, data, ident=None):
    (ROOT / filename).write_bytes(data)
    return {
        **base,
        "id": ident or base["id"],
        "name": base["name"] if ident is None else filename,
        "storage_key": filename,
        "sha256": hashlib.sha256(data).hexdigest(),
        **({"size": len(data)} if "size" in base else {}),
    }


def record(path, value):
    with path.open("a") as stream:
        print(json.dumps(value, ensure_ascii=False), file=stream, flush=True)


def main(model, run_name, *case_filter):
    qwen, positive = original_jobs("qwen")
    deepseek, other = original_jobs("deepseek")
    new_qwen, new_qwen_pdf = original_jobs("qwen", fresh=True)
    new_deepseek, new_deepseek_pdf = original_jobs("deepseek", fresh=True)
    assert positive == other == (ORIGINAL / "annual-originals/campus-annual-v1-original.pdf").read_bytes()
    assert positive == new_qwen_pdf == new_deepseek_pdf
    assert qwen[1]["input_pack"]["snapshot"]["form"] == deepseek[1]["input_pack"]["snapshot"]["form"]
    assert {
        key: value for key, value in qwen[1]["input_pack"]["clarifications"][0].items() if key != "file_id"
    } == {
        key: value for key, value in deepseek[1]["input_pack"]["clarifications"][0].items() if key != "file_id"
    }
    if model == "qwen":
        (ROOT / "original-jobs.json").write_text(json.dumps(
            {"qwen": qwen, "deepseek": deepseek}, ensure_ascii=False, indent=2
        ) + "\n")
        (ROOT / "red-baseline-jobs.json").write_text(json.dumps(
            {"qwen": new_qwen, "deepseek": new_deepseek}, ensure_ascii=False, indent=2
        ) + "\n")
    original = new_deepseek[1] if run_name == "other-checks" else qwen[1]
    config = {
        **(qwen if model == "qwen" else deepseek)[1]["config"],
        "base_url": "http://127.0.0.1:" + ("19507" if model == "qwen" else "19607"),
    }
    pack = original["input_pack"]
    primary_file = pack["files"][0]
    positive_file = pdf_meta(primary_file, "positive.pdf", positive)
    negative_file = pdf_meta(
        primary_file, "acceptance-only.pdf",
        (ORIGINAL / "annual-originals/UAT-ANNUAL 只有录用日期.pdf").read_bytes(),
    )
    conflicting_file = pdf_meta(
        primary_file, "same-manuscript-conflict.pdf", notice_pdf("Submission date: 2026-10-05."),
        "11111111-2222-4333-8444-555555555555",
    )
    other_positive_file = {
        **positive_file, "id": conflicting_file["id"], "name": "另一份凭证.pdf",
    }
    selection = pack["clarifications"][0]
    probes = [
        ("initial", [], [positive_file]),
        ("positive", [selection], [positive_file]),
        ("acceptance-only", [selection], [negative_file]),
        ("wrong-page", [{**selection, "page_number": 1}], [positive_file]),
        ("same-manuscript-conflict", [selection], [positive_file, conflicting_file]),
    ]
    modes = ("baseline", "focused") if run_name == "prototype" else ("production",)
    unresolved = [
        {"rule_id": item["rule_id"], "explanation": item["explanation"]}
        for item in new_deepseek[0]["result"]["checks"]
        if item["conclusion"] == "unable_to_determine" and item["rule_id"] != selection["rule_id"]
    ]
    if run_name == "other-checks":
        modes = ("focused",)
        probes = [probes[1], (
            "positive-with-independent-issue", [selection], [positive_file],
        )]
    elif run_name.startswith("production"):
        probes += [
            ("positive-with-independent-issue", [selection], [positive_file]),
            ("wrong-file", [selection], [negative_file, other_positive_file]),
        ]
    request = review.request_submission_review
    log = ROOT / f"{run_name}-{model}.jsonl"
    for variant in modes:
        for name, clarifications, files in probes:
            if case_filter and name not in case_filter:
                continue
            probe_pack = {
                **copy.deepcopy(pack),
                "files": files,
                "snapshot": {**pack["snapshot"], "file_ids": [meta["id"] for meta in files]},
                "clarifications": clarifications,
            }
            if run_name == "other-checks" or run_name.startswith("production"):
                prior_issues = unresolved
                if name == "positive-with-independent-issue":
                    prior_issues = [*unresolved, {
                        "rule_id": "independent_contribution",
                        "explanation": "冻结表单未说明学生在论文中的具体研究贡献，原件只列出作者。",
                    }]
                probe_pack["unresolved_checks"] = prior_issues if clarifications else []
            test = {"model": config["model"], "variant": variant, "case": name,
                    "base_job": original["id"], "base_version": original["version_id"]}

            def observed(cfg, instruction, payload):
                if variant == "focused" and payload.get("clarifications"):
                    instruction = instruction + FOCUS
                    payload = {
                        **payload,
                        "clarifications": [
                            {**item, "selected_source_ids": [
                                line["source_id"] for line in payload["blocks"]
                                if item.get("file_id") and review._at_location(line, item)
                            ]}
                            for item in payload["clarifications"]
                        ],
                    }
                    if run_name == "other-checks":
                        instruction = instruction + FOLLOW_UP
                        payload["unresolved_checks"] = probe_pack["unresolved_checks"]
                record(log, {**test, "stage": "request", "instruction": instruction, "payload": payload})
                result = request(cfg, instruction, payload)
                record(log, {**test, "stage": "native_result", "result": result})
                return result

            review.request_submission_review = observed
            try:
                result = review.analyze(probe_pack, config, ROOT)
            except Exception as exc:
                record(log, {**test, "stage": "error", "class": type(exc).__name__, "detail": str(exc)})
                print(model, variant, name, type(exc).__name__, flush=True)
                continue
            record(log, {**test, "stage": "backend_result", "result": result})
            check = next((item for item in result["checks"] if item["rule_id"] == selection["rule_id"]), {})
            print(model, variant, name, check.get("conclusion"), check.get("issue_kind"),
                  check.get("limitations"), [ev.get("source_id") for ev in check.get("evidence", [])], flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
