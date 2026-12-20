import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.submissions import review

analyze = cast(Callable[[object, object, None], dict[str, Any]], review.analyze)
RULE = "submission_date_recorded"
BLOCKS = [
    {
        "file_id": "f1",
        "page_number": 1,
        "paragraph_id": None,
        "text": "投稿日期：2026-10-04",
    },
    {
        "file_id": "f1",
        "page_number": 2,
        "paragraph_id": None,
        "text": (
            "Manuscript title: River Study.\nAuthor: Synthetic Author.\n"
            "Acceptance date: 2026-10-04. Submission date: not recorded.\n"
            "录用日期：2026-10-04"
        ),
    },
    {
        "file_id": "f2",
        "page_number": 1,
        "paragraph_id": None,
        "text": "投稿日期：2026-10-12",
    },
    {
        "file_id": "f3",
        "page_number": 1,
        "paragraph_id": None,
        "text": "投稿日期：2026年10月04日",
    },
    {
        "file_id": "f1",
        "page_number": 3,
        "paragraph_id": None,
        "text": "Submitted on 4 October 2026. Enviado el 4 de octubre de 2026.",
    },
]
NOTE = {
    "rule_id": RULE,
    "file_id": "f1",
    "page_number": 2,
    "statement": "投稿日期：2026-10-04",
}


def _citation(index: int, quote: str | None = None) -> dict[str, object]:
    block = BLOCKS[index]
    return {
        **{key: block[key] for key in ("file_id", "page_number", "paragraph_id")},
        "quote": quote or block["text"],
    }


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    *,
    evidence: Sequence[Mapping[str, object]] = (),
    conclusion: str = "compliant",
    issue_kind: str | None = None,
    note: Mapping[str, object] | None = NOTE,
    files: dict[str, str] | None = None,
    numbered: bool = False,
) -> dict[str, object]:
    check: dict[str, object] = {
        "rule_id": RULE,
        "conclusion": conclusion,
        "severity": "info",
        "explanation": "日期核验",
        "evidence": list(evidence),
    }
    if issue_kind:
        check["issue_kind"] = issue_kind
    monkeypatch.setattr(
        review, "request_submission_review", Mock(return_value={"checks": [check]})
    )
    blocks = BLOCKS
    if numbered:
        lines = (
            {**block, "text": line}
            for block in BLOCKS
            for line in str(block["text"]).splitlines()
        )
        blocks = [
            {**line, "source_id": f"S{number}"} for number, line in enumerate(lines, 1)
        ]
    payload: dict[str, object] = {
        "blocks": blocks,
        "clarifications": [note] if note else [],
    }
    return review.invoke_model(
        {"mode": "pi"},
        payload,
        annual_files=files or {"f1": "a", "f2": "b", "f3": "c"},
    )[0]


@pytest.mark.parametrize(
    "evidence",
    [
        [],
        [_citation(1, str(NOTE["statement"]))],
        [_citation(0)],
        [_citation(1, "录用日期：2026-10-04")],
        [
            _citation(1, "Manuscript title: River Study."),
            _citation(1, "Author: Synthetic Author."),
            _citation(1, "Acceptance date: 2026-10-04."),
        ],
        [_citation(1, "Acceptance date: 2026-10-04. Submission date: not recorded.")],
        [_citation(1, "---")],
        [_citation(1, "20261004")],
    ],
)
def test_annual_requires_original_quote_at_indicated_location(
    monkeypatch: pytest.MonkeyPatch, evidence: list[dict[str, object]]
) -> None:
    result = _invoke(monkeypatch, evidence=evidence)
    assert result["conclusion"] == "unable_to_determine"
    assert result["issue_kind"] == "missing_evidence"


@pytest.mark.parametrize(
    "quote", ["Submitted on 4 October 2026.", "Enviado el 4 de octubre de 2026."]
)
def test_submission_date_evidence_allows_written_months(
    monkeypatch: pytest.MonkeyPatch, quote: str
) -> None:
    result = _invoke(
        monkeypatch, evidence=[_citation(4, quote)], note={**NOTE, "page_number": 3}
    )
    assert result["conclusion"] == "compliant"
    assert "issue_kind" not in result


def test_coordinate_uses_original_instead_of_transcribing_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note = {**NOTE, "page_number": 1}
    result = _invoke(
        monkeypatch, evidence=[{"source_id": "S1"}], note=note, numbered=True
    )
    assert result["conclusion"] == "compliant"
    assert result["explanation"] == "已在原件中核验投稿日期，具体日期见原文引证。"
    assert result["evidence"] == [{**_citation(0), "source_id": "S1"}]


@pytest.mark.parametrize(
    "evidence",
    [
        [{"source_id": "S999"}],
        [{"source_id": "S1", "file_id": "f2"}],
        [{"source_id": "S1", "page_number": 2}],
        [{"source_id": "S1", "quote": "投稿日期：2026-04-06"}],
        [{"source_id": source} for source in ("S2", "S3", "S4")],
        [{"source_id": "S4"}],
    ],
)
def test_coordinates_reject_wrong_originals_and_unsupported_dates(
    monkeypatch: pytest.MonkeyPatch, evidence: list[dict[str, object]]
) -> None:
    result = _invoke(monkeypatch, evidence=evidence, numbered=True)
    assert result["conclusion"] == "unable_to_determine"
    assert result["issue_kind"] == "missing_evidence"


def test_unsupported_location_keeps_its_actual_quote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    citation = _citation(1)
    result = _invoke(monkeypatch, evidence=[citation], conclusion="unable_to_determine")
    assert result["issue_kind"] == "missing_evidence"
    assert result["evidence"] == [citation]


@pytest.mark.parametrize(
    "note, citations, files, disputed",
    [
        (None, [_citation(0), _citation(2)], None, False),
        (NOTE, [_citation(0), _citation(1)], None, False),
        (NOTE, [_citation(0), _citation(2)], {"f1": "same", "f2": "same"}, False),
        (NOTE, [_citation(0), _citation(3)], None, False),
        (NOTE, [_citation(0), _citation(2)], None, True),
    ],
)
def test_conflict_requires_prior_clarification_and_distinct_frozen_evidence(
    monkeypatch: pytest.MonkeyPatch,
    note: dict[str, object] | None,
    citations: list[dict[str, object]],
    files: dict[str, str] | None,
    disputed: bool,
) -> None:
    result = _invoke(
        monkeypatch,
        evidence=citations,
        conclusion="unable_to_determine",
        issue_kind="conflicting_evidence",
        note=note,
        files=files,
    )
    assert result["issue_kind"] == (
        "conflicting_evidence" if disputed else "missing_evidence"
    )


def test_same_version_cannot_drop_issue_as_inapplicable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _invoke(monkeypatch, conclusion="not_applicable")
    assert result["conclusion"] == "unable_to_determine"
    assert result["issue_kind"] == "missing_evidence"


@pytest.mark.parametrize("same_manuscript", [True, False])
@pytest.mark.parametrize(
    "cross_batch, model_limitations, clarification, bare_date",
    [
        (False, [], {**NOTE, "page_number": 1}, False),
        (False, ["第二份原件的签发方未能确认"], {**NOTE, "page_number": 1}, False),
        (True, [], {**NOTE, "page_number": 1}, False),
        (True, [], None, True),
        (True, [], {**NOTE, "page_number": 1, "carried_issue": True}, True),
        (True, [], {**NOTE, "page_number": 1}, True),
    ],
)
def test_annual_report_keeps_same_manuscript_conflict_if_model_omits_it(
    monkeypatch: pytest.MonkeyPatch,
    same_manuscript: bool,
    cross_batch: bool,
    model_limitations: list[str],
    clarification: dict[str, object] | None,
    bare_date: bool,
) -> None:
    other_id = "SYN-29" if same_manuscript else "SYN-14"
    first_date = "2026-10-04" if bare_date else str(BLOCKS[0]["text"])
    second_date = "2026-10-12" if bare_date else str(BLOCKS[2]["text"])
    blocks = [
        {**BLOCKS[0], "text": "Manuscript ID: SYN-29\n" + first_date},
        {
            **BLOCKS[2],
            "text": f"Manuscript ID: {other_id}\n" + second_date + "\n" + "B" * 500,
        },
    ]
    if cross_batch:
        blocks.insert(1, {**BLOCKS[0], "page_number": 4, "text": "A" * 59980})
    pack: dict[str, object] = {
        "kind": "annual",
        "version_id": "v1",
        "snapshot": {
            "review_workflow": "agent",
            "form": {"summary": "投稿日期"},
            "requirements": {},
        },
        "files": [{"id": "f1", "sha256": "a"}, {"id": "f2", "sha256": "b"}],
        "clarifications": [clarification] if clarification else [],
    }
    seen: set[str] = set()

    def model(
        _config: object,
        _instruction: str,
        payload: dict[str, list[dict[str, str]]],
        *,
        schema: object,
    ) -> dict[str, object]:
        sources = payload["blocks"]
        evidence = [
            {"source_id": source["source_id"]}
            for source in sources
            if source["text"] in {first_date, second_date}
        ]
        if "prior_checks" in payload:
            assert cross_batch
            assert len(evidence) == 2
            assert {item["source_id"] for item in evidence} <= seen
        else:
            assert not seen.intersection(source["source_id"] for source in sources)
            seen.update(source["source_id"] for source in sources)
            assert len(evidence) == (1 if cross_batch else 2)
        return {
            "checks": [
                {
                    "rule_id": RULE,
                    "conclusion": "unable_to_determine"
                    if model_limitations
                    else "compliant",
                    "severity": "info",
                    "explanation": "日期核验",
                    "evidence": evidence[:1],
                    "limitations": model_limitations,
                }
            ]
        }

    monkeypatch.setattr(
        review,
        "parse_file",
        Mock(side_effect=[(blocks[:-1], []), (blocks[-1:], [])]),
    )
    monkeypatch.setattr(review, "request_submission_review", model)
    report = analyze(pack, {"mode": "pi", "timeout_seconds": 30}, None)
    (check,) = [check for check in report["checks"] if check["rule_id"] == RULE]
    if same_manuscript:
        assert check["conclusion"] == "unable_to_determine"
        assert check["issue_kind"] == (
            "missing_evidence" if clarification is None else "conflicting_evidence"
        )
        assert {item["file_id"] for item in check["evidence"]} == {"f1", "f2"}
    elif not model_limitations:
        assert check["conclusion"] == "compliant"
        assert "issue_kind" not in check
    else:
        assert check["issue_kind"] == "missing_evidence"
    assert check["limitations"] == model_limitations
    assert not report["limitations"]
    review.validate_evidence(
        [review.Check.model_validate(check)], report["blocks"], exact=True
    )


def test_cross_batch_capacity_exhaustion_is_an_execution_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocks = [{**BLOCKS[0], "text": "A" * 60001}]
    pack: dict[str, object] = {
        "kind": "annual",
        "version_id": "v1",
        "snapshot": {"review_workflow": "agent", "form": {}, "requirements": {}},
        "files": [{"id": "f1", "sha256": "a"}],
        "clarifications": [{**NOTE, "page_number": 1}],
    }
    monkeypatch.setattr(review, "parse_file", Mock(return_value=(blocks, [])))
    checks: list[list[dict[str, object]]] = [[], []]
    monkeypatch.setattr(review, "invoke_model", Mock(side_effect=checks))
    with pytest.raises(ValueError, match="跨批次原文超出复核容量"):
        analyze(pack, {"mode": "pi", "timeout_seconds": 30}, None)


@pytest.mark.parametrize("error", [json.JSONDecodeError, ValidationError])
def test_invalid_agent_report_remains_an_execution_failure(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def model(*_: object, schema: object) -> object:
        return (
            json.loads("{")
            if error is json.JSONDecodeError
            else {"checks": [{"rule_id": RULE}]}
        )

    monkeypatch.setattr(review, "request_submission_review", model)
    with pytest.raises(error):
        review.invoke_model({"mode": "pi"}, {"blocks": []}, annual_files={})
