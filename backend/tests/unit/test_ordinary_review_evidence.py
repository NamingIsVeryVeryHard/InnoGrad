"""Ordinary native review resolves citations against the source rows it sent."""

from collections.abc import Callable
from typing import Any, cast
from unittest.mock import Mock

import pytest

from app.submissions import review


@pytest.mark.parametrize(
    ("citation", "expected"),
    [
        ({"source_id": "S1"}, "compliant"),
        ({"source_id": "S2"}, "unable_to_determine"),
        ({"source_id": "S1", "paragraph_id": "p-2"}, "unable_to_determine"),
    ],
)
@pytest.mark.parametrize("mode", ["pi", "dsh"])
def test_native_paper_citations_use_the_sent_original_rows(
    monkeypatch: pytest.MonkeyPatch, citation: dict[str, str], expected: str, mode: str
) -> None:
    block = {
        "file_id": "paper-original",
        "page_number": None,
        "paragraph_id": "p-1",
        "text": "正式发表日期：2026-04-06",
    }
    monkeypatch.setattr(review, "parse_file", Mock(return_value=([block], [])))

    def model(
        config: object, instruction: str, payload: dict[str, object]
    ) -> dict[str, object]:
        assert payload["blocks"] == [{**block, "source_id": "S1"}]
        return {
            "checks": [
                {
                    "rule_id": "publication_date_recorded",
                    "conclusion": "compliant",
                    "severity": "info",
                    "explanation": "原件日期与申报一致",
                    "evidence": [citation],
                }
            ]
        }

    monkeypatch.setattr(review, "request_submission_review", model)
    analyze = cast(Callable[[object, object, None], dict[str, Any]], review.analyze)
    result = analyze(
        {
            "kind": "paper",
            "version_id": "frozen-v1",
            "files": [{"id": block["file_id"], "name": "paper.docx"}],
            "snapshot": {
                "form": {
                    "publication_status": "published",
                    "publication_date": "2026-04-06",
                },
                "requirements": {"version": "paper-1"},
            },
        },
        {"mode": mode, "timeout_seconds": 30},
        None,
    )
    report = result["checks"][1]
    assert report["conclusion"] == expected
    if expected == "compliant":
        assert report["evidence"] == [
            {
                "file_id": block["file_id"],
                "page_number": None,
                "paragraph_id": "p-1",
                "quote": block["text"],
                "source_id": "S1",
            }
        ]
    else:
        assert report["evidence"] == [] and report["limitations"]
