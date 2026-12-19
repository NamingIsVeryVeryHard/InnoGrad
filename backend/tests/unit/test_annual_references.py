from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from app.submissions import annual, review
from app.submissions.annual_references import (
    merge_order_issues,
    reference_checks,
    reference_context,
)
from app.submissions.review import Check, validate_evidence


def paper(key: str = "a", **fields: object) -> dict[str, Any]:
    return {
        "kind": "paper",
        "submission_id": key,
        "version_id": f"v-{key}",
        "recognition": "archived",
        "form": {
            "title": "Graph Learning",
            "doi": f"https://doi.org/10.1234/{key}",
            "author_order": 2,
            "publication_status": "submitted",
            **fields,
        },
    }


def block(text: str) -> dict[str, Any]:
    return {"file_id": "report", "page_number": 3, "paragraph_id": None, "text": text}


def test_context_only_uses_frozen_archived_fields() -> None:
    ref = paper(authors=["private"], contribution="private")
    other = {**paper("b"), "recognition": "unverified"}
    assert reference_context([ref, other, ref]) == [
        {
            "submission_id": "a",
            "version_id": "v-a",
            "kind": "paper",
            "title": "Graph Learning",
            "doi": "https://doi.org/10.1234/a",
            "publication_status": "submitted",
            "author_order": 2,
        }
    ]
    assert reference_checks([other], [block("Graph Learning 已发表")]) == []
    with pytest.raises(ValueError):
        reference_context([ref, {**ref, "version_id": "changed"}])


def test_doi_resolves_same_title_and_combines_conflicts_once() -> None:
    line = "《Graph Learning》 DOI：10.1234/A，已发表，本人为第一作者。"
    blocks = [block(f"年度报告\n{line}\n{line}")]
    first, second = reference_checks([paper(), paper("b"), paper()], blocks)
    assert first["conclusion"] == "non_compliant"
    assert first["severity"] == "suggestion"
    assert "状态" in first["explanation"] and "顺位" in first["explanation"]
    assert first["evidence"] == [
        {"file_id": "report", "page_number": 3, "paragraph_id": None, "quote": line}
    ]
    assert second["conclusion"] == "not_applicable"
    validate_evidence([Check.model_validate(first)], blocks, exact=True)
    with pytest.raises(ValueError):
        validate_evidence(
            [Check.model_validate(first)],
            [block(line.replace("已发表", "已投稿"))],
            exact=True,
        )


@pytest.mark.parametrize(
    "line",
    [
        "未提及",
        "Graph Learning 已发表",
        "10.1234/abc 已录用",
        "《Graph Learning》 10.1234/unknown 已录用",
        "10.1234/a 和 10.1234/b 已发表",
        "10.1234/a 计划明年已发表",
        "10.1234/a 已投稿，尚未录用",
        "10.1234/a 第一作者为导师",
        "10.1234/a 导师作者顺位：1",
        "10.1234/a。新论文已发表",
        "10.1234/a 《另一论文》已发表",
        "10.1234/a 已发表\n10.1234/a 已录用",
        "10.1234/a\n其他论文已发表",
    ],
)
def test_uncertain_or_unrelated_is_informational(line: str) -> None:
    checks = reference_checks([paper(), paper("b")], [block(line)])
    assert len(checks) == 2
    for check in checks:
        assert check["conclusion"] == "not_applicable"
        assert check["severity"] == "info"
        assert not check["limitations"]


def test_title_and_historical_or_shared_authorship() -> None:
    ref = paper(publication_status="published", author_identity="co_first_author")
    (check,) = reference_checks(
        [ref], [block("《GRAPH LEARNING》已投稿，本人为第一作者")]
    )
    assert check["conclusion"] == "not_applicable"
    (check,) = reference_checks([ref], [block("《GRAPH LEARNING》已发表，作者顺位：3")])
    assert check["conclusion"] == "non_compliant"
    assert check["severity"] == "suggestion"
    assert "顺位" in check["explanation"] and "状态" not in check["explanation"]


def test_matching_title_and_order_have_verifiable_evidence() -> None:
    blocks = [block("Graph  Learning 已投稿，本人为第二作者。")]
    (check,) = reference_checks([paper()], blocks)
    assert check["conclusion"] == "compliant"
    validate_evidence([Check.model_validate(check)], blocks, exact=True)


@pytest.mark.parametrize(
    "line",
    [
        "发表论文《新方法》",
        "论文题目：《新方法》",
        "申请发明专利《节能装置》",
        "已登记软件著作权《分析软件》",
        "本人主持项目《新课题》",
        "参加学术会议《数据研究》",
        "竞赛《计算挑战》获一等奖",
        "本人已发表论文 DOI: 10.1234/new",
    ],
)
def test_unmatched_achievement_with_no_frozen_references(line: str) -> None:
    blocks = [block(f"{line}\n{line}")]
    (check,) = reference_checks([], blocks)
    hint = Check.model_validate(check)
    assert hint.rule_id.startswith("ANNUAL_REF_UNREGISTERED_")
    assert hint.conclusion == "not_applicable" and hint.severity == "suggestion"
    assert hint.evidence[0].quote == line and "登记" in hint.suggestion
    validate_evidence([hint], blocks, exact=True)


@pytest.mark.parametrize(
    "line",
    [
        "计划发表论文《新论文》",
        "阅读了已发表的《他人论文》",
        "尚未申请专利《装置》",
        "参考文献\n论文《新方法》已发表",
        "三、下一年度工作计划\n发表论文《新方法》",
        "《甲》与《乙》已发表",
        "《题目》",
        "其他同学发表了论文《新方法》",
    ],
)
def test_plans_citations_and_ambiguous_text_do_not_trigger_registration(
    line: str,
) -> None:
    assert reference_checks([], [block(line)]) == []


def test_patent_status_and_inventor_order_reuse_archived_facts() -> None:
    form = {
        "title": "滤波器",
        "patent_type": "发明",
        "application_number": "CN20261234.5",
        "application_date": "2026-02-01",
        "applicant": "测试大学",
        "inventors": "张三、李四",
        "inventor_order": 2,
        "patent_status": "published",
        "publication_number": "CN123456A",
    }
    ref = {**paper(), "kind": "patent", "form": form}
    (row,) = reference_context([ref])
    assert form.items() <= row.items()
    (match,) = reference_checks(
        [ref], [block("专利《滤波器》已公开，本人为第二发明人。")]
    )
    assert match["conclusion"] == "compliant"
    (history,) = reference_checks([ref], [block("专利《滤波器》已申请。")])
    assert history["severity"] == "info"
    blocks = [block("专利申请号 CN20261234.5 已授权，本人为第一发明人。")]
    (hint,) = reference_checks([ref], blocks)
    assert "授权" in hint["explanation"] and "发明人顺位" in hint["explanation"]
    assert hint["severity"] == "suggestion" and hint["conclusion"] == "non_compliant"
    validate_evidence([Check.model_validate(hint)], blocks, exact=True)
    (number,) = reference_checks(
        [ref], [block("专利《滤波器》申请号 CN20261234.5，公开号 CN999999A，已公开。")]
    )
    assert "公开号" in number["explanation"] and number["severity"] == "suggestion"


def test_archived_doi_link_prevents_spurious_registration_hint() -> None:
    ref = paper(doi="", article_url="https://doi.org/10.1234/A?source=annual")
    (match,) = reference_checks([ref], [block("论文 DOI: 10.1234/a 已投稿")])
    assert match["conclusion"] == "compliant"
    assert match["rule_id"] == "ANNUAL_REF_a"


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("《Graph Learning》 DOI: 10.1234/new 已发表", "DOI"),
        ("论文《图学习新方法》 DOI: 10.1234/a 已发表", "题名"),
    ],
)
def test_single_identifier_discrepancy_never_counts_as_a_new_item(
    line: str, label: str
) -> None:
    (hint,) = reference_checks([paper()], [block(line)])
    assert hint["rule_id"] == "ANNUAL_REF_a"
    assert hint["severity"] == "suggestion" and label in hint["explanation"]
    assert hint["evidence"][0]["quote"] == line


def test_annual_hints_preserve_original_evidence_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks = [block("《Graph Learning》已投稿。\n申请发明专利《滤波器》。")]
    monkeypatch.setattr(review, "parse_file", Mock(return_value=(blocks, [])))
    check = {
        "rule_id": "progress",
        "conclusion": "compliant",
        "severity": "info",
        "explanation": "总结与原文一致",
        "evidence": [{"source_id": "S1"}],
    }
    monkeypatch.setattr(
        review, "request_submission_review", Mock(return_value={"checks": [check]})
    )
    analyze = cast(Callable[[object, object, None], dict[str, Any]], review.analyze)
    issues = cast(Callable[[object], list[dict[str, Any]]], annual.issues_from_report)
    pack = {
        "kind": "annual",
        "version_id": "v",
        "files": [{"id": "report", "name": "report.pdf", "sha256": "hash"}],
        "snapshot": {
            "form": {"summary": "投稿论文"},
            "requirements": {"kind": "annual"},
            "file_ids": ["report"],
            "review_workflow": "agent",
            "references": [paper()],
        },
    }
    config = {"mode": "pi", "timeout_seconds": 60}
    result = analyze(pack, config, None)
    job = SimpleNamespace(
        input_pack=pack, result=result, config=config, status="succeeded"
    )
    assert len([c for c in result["checks"] if c["severity"] == "suggestion"]) == 1
    assert issues(job) == []
    assert review.assess(job)[0] == "passed"
    result["checks"] = [c for c in result["checks"] if c["rule_id"] != "progress"]
    assert [issue["id"] for issue in issues(job)] == ["REVIEW_EVIDENCE_COVERAGE"]
    assert review.assess(job)[0] == "exception"
    blocks[0]["text"] = "《Graph Learning》已发表，本人为第一作者。"
    job.result = analyze(pack, config, None)
    assert [issue["id"] for issue in issues(job)] == ["ANNUAL_REF_a"]


def test_non_paper_title_cannot_supply_paper_facts() -> None:
    ref = {**paper(), "kind": "competition", "form": {"competition_name": "建模竞赛"}}
    assert reference_context([ref])[0]["title"] == "建模竞赛"
    (check,) = reference_checks([ref], [block("建模竞赛 已发表，本人为第一作者")])
    assert check["conclusion"] == "not_applicable"


@pytest.mark.parametrize(
    ("kind", "fact", "value"),
    [
        ("competition", "award_level", "省级一等奖"),
        ("software_copyright", "registration_status", "registered"),
        ("research_project", "completion_date", "2026-06-12"),
        ("exchange", "participation_mode", "talk"),
    ],
)
def test_archived_context_includes_only_relevant_facts(
    kind: str, fact: str, value: str
) -> None:
    form = {
        "title": "成果",
        fact: value,
        "team_members": ["private"],
        "doi": "unrelated",
    }
    ref = {**paper(), "kind": kind, "form": form}
    (row,) = reference_context([ref])
    assert row[fact] == value
    assert "doi" not in row and "team_members" not in row


@pytest.mark.parametrize(
    ("rule", "page", "note", "count"),
    [
        ("paper_author_order", 3, None, 1),
        ("author_order_conflict", 3, None, 1),
        ("paper_author_order_conflict", 3, None, 1),
        ("author_order_and_affiliation_conflict", 3, None, 2),
        ("PAPER_AUTHOR_ORDER_MISMATCH", 3, None, 1),
        ("author_order", 2, None, 2),
        ("author_order", 3, "已提交说明", 2),
        ("publication_status", 3, None, 2),
    ],
)
def test_single_action_only_for_same_author_claim_and_quote(
    rule: str, page: int, note: str | None, count: int
) -> None:
    refs = [paper(publication_status="published")]
    (local,) = reference_checks(
        refs, [block("《Graph Learning》已发表，本人为第一作者。")]
    )
    evidence = {**local["evidence"][0], "page_number": page, "source_id": "S1"}
    issues = {
        local["rule_id"]: {**local, "state": "needs_evidence"},
        rule: {"state": "needs_evidence", "student_note": note, "evidence": [evidence]},
    }
    merge_order_issues(issues, refs)
    assert len(issues) == count and local["rule_id"] in issues
