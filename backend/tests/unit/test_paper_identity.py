from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from app.submissions import review
from app.submissions.paper_identity import (
    paper_checks,
    patent_checks,
    verified_first_author,
)
from app.submissions.review import Check, validate_evidence


def _block(text: str, file_id: str = "f1", page: int = 1) -> dict[str, Any]:
    return {"file_id": file_id, "page_number": page, "paragraph_id": None, "text": text}


def _results(
    form: dict[str, Any], blocks: list[dict[str, Any]], roles: dict[str, str]
) -> dict[str, Check]:
    checks = [Check.model_validate(item) for item in paper_checks(form, blocks, roles)]
    validate_evidence(checks, blocks, exact=True)
    return {item.rule_id: item for item in checks}


@pytest.mark.parametrize(
    ("value", "result"), [("form", "compliant"), ("other", "non_compliant")]
)
def test_legacy_paper(value: str, result: str) -> None:
    form = {
        "doi": "10.1234/form",
        "authors": [{"name": "Example Author", "order": 1}],
        "author_order": 1,
        "author_identity": "first_author",
    }
    checks = _results(
        form, [_block(f"Synthetic Paper\nExample Author\nDOI: 10.1234/{value}")], {}
    )
    assert checks["PAPER_LOCAL_DOI"].conclusion == result
    assert checks["PAPER_LOCAL_DOI"].evidence[0].quote == f"DOI: 10.1234/{value}"
    assert checks["PAPER_LOCAL_AUTHOR_ORDER"].conclusion == "compliant"


def test_doi_distinguishes_article_from_references_and_proofs() -> None:
    blocks = [
        _block(
            "DOI： https://doi.org/10.1234/AbC.\ndoi:10.1234/abc\nReferences\nDOI: 10.1234/ref"
        ),
        _block("DOI: 10.1234/other", "f2"),
        _block("DOI: 10.1234/ref", page=3),
    ]
    roles = {"f1": "paper_fulltext", "f2": "submission_proof"}
    check = _results({"doi": "HTTP://DOI.ORG/10.1234/ABC"}, blocks, roles)[
        "PAPER_LOCAL_DOI"
    ]
    assert check.conclusion == "compliant"
    assert [item.file_id for item in check.evidence] == ["f1"]


def test_publication_prefix_retains_the_entire_doi_line() -> None:
    line = "Published online. DOI: 10.1234/other"
    check = _results({"doi": "10.1234/form"}, [_block(line)], {})["PAPER_LOCAL_DOI"]
    assert check.conclusion == "non_compliant"
    assert check.evidence[0].quote == line


def test_uncertain_doi() -> None:
    text = "DOI: 10.1234/other\nDOI: 10.1234/form"
    check = _results({"doi": "10.1234/form"}, [_block(text)], {})["PAPER_LOCAL_DOI"]
    assert check.conclusion == "unable_to_determine"
    assert [e.quote for e in check.evidence] == text.splitlines()
    inline = _results({"doi": "10.1234/form"}, [_block(text.replace("\n", " "))], {})
    assert inline["PAPER_LOCAL_DOI"].conclusion == "unable_to_determine"


@pytest.mark.parametrize(
    "text",
    [
        "Title\nExample Author",
        "参考文献\nDOI: 10.1234/other",
        "Earlier work: https://doi.org/10.1234/other",
        "Earlier work. DOI: 10.1234/other",
        "References\nPublished online. DOI: 10.1234/other",
        "References\n[1] Study\nDOI: 10.1234/other",
    ],
)
def test_missing_article_doi(text: str) -> None:
    assert paper_checks({"doi": "10.1234/form"}, [_block(text)], {}) == []


def test_single_attachment_and_article_url() -> None:
    form = {"article_url": "https://doi.org/10.1234/form"}
    blocks = [_block("https://doi.org/10.1234/other")]
    check = _results(form, blocks, {"f1": "other_proof"})["PAPER_LOCAL_DOI"]
    assert check.conclusion == "non_compliant"
    assert check.evidence[0].quote == "https://doi.org/10.1234/other"
    assert paper_checks(form, blocks, {"f1": "submission_proof"}) == []
    assert (
        paper_checks(form, blocks, {"f1": "other_proof", "f2": "paper_fulltext"}) == []
    )
    assert paper_checks({}, [], {}) == []


@pytest.mark.parametrize(
    ("order", "identity"), [(1, "first_author"), (4, "other_author")]
)
def test_author_rank(order: int, identity: str) -> None:
    form = {
        "authors": [{"name": name} for name in ("A Wu", "B Chen", "C Chen", "Qi Luo")],
        "author_order": order,
        "author_identity": identity,
    }
    byline = "A Wu1, B Chen2,\nC Chen3, Qi Luo4"
    checks = _results(form, [_block(f"Title\n{byline}\nABSTRACT")], {})
    assert checks["PAPER_LOCAL_AUTHOR_ORDER"].conclusion == "compliant"
    assert checks["PAPER_LOCAL_AUTHOR_ORDER"].evidence[0].quote == byline
    changed = _results(form, [_block("Qi Luo, B Chen, C Chen, A Wu")], {})
    assert changed["PAPER_LOCAL_AUTHOR_ORDER"].conclusion == "non_compliant"

    assert (
        changed["PAPER_LOCAL_AUTHOR_ORDER"].evidence[0].quote
        == "Qi Luo, B Chen, C Chen, A Wu"
    )


def test_no_identity_finding_without_byline() -> None:
    assert (
        paper_checks({"author_order": 4, "author_identity": "first_author"}, [], {})
        == []
    )


@pytest.mark.parametrize(
    ("account", "listed"),
    [
        ("张三", "张三"),
        ("张三", "San Zhang"),
        ("San Zhang", "张三"),
        ("San Zhang", "ZHANG San"),
        ("San Zhang", "S. Zhang"),
        ("", "李四"),
    ],
)
def test_ambiguous_or_equivalent_name_needs_no_action(
    account: str, listed: str
) -> None:
    form = {"authors": [{"name": listed}], "author_order": 1, "student_name": "王五"}
    checks = paper_checks(form, [_block(f"作者：{listed}")], {}, account)
    assert [check["rule_id"] for check in checks] == ["PAPER_LOCAL_AUTHOR_ORDER"]


@pytest.mark.parametrize("kind", ["paper", "patent"])
def test_account_discrepancy_is_a_local_hint_with_no_review_task(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    form: dict[str, Any]
    if kind == "paper":
        line = "作者：李四¹、张三²"
        form = {
            "title": "测试论文",
            "publication_status": "published",
            "contribution": "撰写",
            "authors": [{"name": "李四"}, {"name": "张三"}],
            "author_order": 1,
            "author_identity": "first_author",
        }
    else:
        line = "(72)发明人：李四、张三"
        form = {
            "title": "测试专利",
            "patent_status": "applied",
            "patent_type": "发明",
            "application_number": "CN1234",
            "applicant": "测试大学",
            "application_date": "2026-05-01",
            "inventors": "李四，张三",
            "inventor_order": 1,
        }
    block = _block(line)
    monkeypatch.setattr(review, "parse_file", Mock(return_value=([block], [])))
    check = {
        "rule_id": "roster",
        "conclusion": "compliant",
        "severity": "info",
        "explanation": "署名顺序与原件相符",
        "evidence": [{"source_id": "S1"}],
    }
    model = Mock(return_value={"checks": [check]})
    monkeypatch.setattr(review, "request_submission_review", model)
    analyze = cast(Callable[[object, object, None], dict[str, Any]], review.analyze)
    pack = {
        "kind": kind,
        "version_id": "frozen",
        "files": [{"id": "f1", "name": "proof.pdf"}],
        "snapshot": {
            "form": form,
            "file_ids": ["f1"],
            "student_name": "张三",
            "requirements": {"version": f"{kind}-1", "kind": kind},
        },
    }
    config = {"mode": "pi", "timeout_seconds": 30}
    result = analyze(pack, config, None)
    payload = model.call_args.args[2]
    assert "student_name" not in payload and "first_author_verified" not in payload
    (hint,) = [
        Check.model_validate(c)
        for c in result["checks"]
        if c["severity"] == "suggestion"
    ]
    assert hint.rule_id == f"{kind.upper()}_LOCAL_STUDENT_NAME"
    assert "第 2 位" in hint.explanation and hint.evidence[0].quote == line
    validate_evidence([hint], [block], exact=True)
    job = SimpleNamespace(
        input_pack=pack, result=result, config=config, status="succeeded"
    )
    assert review.student_action_checks(job) == []
    assert review.assess(job)[0] == "passed"


def test_account_check_requires_original_unambiguous_byline() -> None:
    form = {"authors": [{"name": "李四"}], "author_order": 1}
    assert paper_checks(form, [_block("参考文献\n李四")], {}, "张三") == []
    inventors = {"inventors": "李四、张三", "inventor_order": 1}
    for line in (
        "申请人：李四、张三",
        "发明人：李四",
        "发明人：李四、张三\n发明人：张三、李四",
    ):
        assert patent_checks(inventors, [_block(line)], {}, "张三") == []


def test_only_a_complete_ordered_byline_can_settle_first_author() -> None:
    form = {
        "authors": [{"name": name} for name in ("A Wu", "B Chen", "Qi Luo")],
        "author_order": 1,
        "author_identity": "first_author",
    }
    byline = _block("A Wu1, B Chen2, Qi Luo3")
    swapped = _block("A Wu1, Qi Luo3, B Chen2")
    checks = paper_checks(form, [byline], {})
    assert verified_first_author(form, checks)
    assert not verified_first_author(
        {**form, "author_identity": "corresponding_author"}, checks
    )
    for blocks in ([swapped], [byline, swapped], [_block("A Wu et al.")]):
        assert not verified_first_author(form, paper_checks(form, blocks, {}))


@pytest.mark.parametrize("citation", ["S1", "S9"])
def test_verified_byline_only_resolves_duplicate_author_finding(
    monkeypatch: pytest.MonkeyPatch, citation: str
) -> None:
    block = _block("A Wu1, B Chen2, Qi Luo3")
    monkeypatch.setattr(review, "parse_file", Mock(return_value=([block], [])))
    complaint = {
        "rule_id": "author_order_and_identity",
        "conclusion": "non_compliant",
        "severity": "blocking",
        "explanation": "与第一作者不一致",
        "evidence": [{"source_id": citation}],
    }
    other = {**complaint, "rule_id": "journal", "explanation": "刊名不一致"}
    model = Mock(return_value={"checks": [complaint, other]})
    monkeypatch.setattr(review, "request_submission_review", model)
    analyze = cast(Callable[[object, object, None], dict[str, Any]], review.analyze)
    result = analyze(
        {
            "kind": "paper",
            "version_id": "frozen",
            "files": [{"id": "f1", "name": "paper.pdf"}],
            "snapshot": {
                "form": {
                    "authors": [
                        {"name": name} for name in ("A Wu", "B Chen", "Qi Luo")
                    ],
                    "author_order": 1,
                    "author_identity": "first_author",
                },
                "requirements": {"version": "paper-1"},
            },
        },
        {"mode": "pi", "timeout_seconds": 30},
        None,
    )
    assert model.call_args.args[2]["first_author_verified"] is True
    findings = {item["rule_id"]: item["conclusion"] for item in result["checks"]}
    assert findings["PAPER_LOCAL_AUTHOR_ORDER"] == "compliant"
    if citation == "S1":
        assert "author_order_and_identity" not in findings
        assert findings["journal"] == "non_compliant"
    else:
        assert findings["author_order_and_identity"] == "unable_to_determine"
