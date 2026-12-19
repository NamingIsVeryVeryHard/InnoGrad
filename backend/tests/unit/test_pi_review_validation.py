import json
from unittest.mock import patch

import pytest

from app.harness.contracts import PlannerUnavailableError
from app.harness.runtime import parse_review, review_json
from app.model_client.settings import RuntimeSettings
from app.submissions.forms import validate_submission_form
from app.submissions.review import invoke_model

DATA = '{"checks":[]}'


@pytest.mark.parametrize("lang", ["json", "JSON", ""])
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_only_unwrap_one_complete_fence(lang: str, newline: str) -> None:
    raw = f" \t```{lang}{newline}{DATA}{newline}``` "
    assert parse_review(raw) == parse_review(DATA)
    with pytest.raises(ValueError):
        parse_review(raw, max_bytes=len(raw.encode()) - 1)


@pytest.mark.parametrize(
    "text",
    [
        DATA + DATA,
        DATA[:-1],
        "ignore " + DATA,
        DATA + " more",
        f"```js\n{DATA}\n```",
        f"```json\n{DATA}\n```\n```\n{DATA}\n```",
        "null",
        "[]",
        '{"a":NaN}',
        '{"a":Infinity}',
    ],
)
def test_reject_extra_or_invalid_output(text: str) -> None:
    with pytest.raises(ValueError):
        parse_review(text)


def test_transient_and_json_retries_share_a_deadline_and_call_budget() -> None:
    runtime = RuntimeSettings(
        "https://example.invalid",
        "model",
        "synthetic",
        "pi",
        "pi",
        "openai-completions",
        False,
    )
    with (
        patch("app.harness.runtime.monotonic", side_effect=[0, 0, 2, 2]),
        patch(
            "app.harness.runtime.run_agent",
            side_effect=[PlannerUnavailableError("busy"), DATA],
        ) as agent,
    ):
        assert review_json(runtime, "test", "input", 5) == {"checks": []}
        assert [call.kwargs["timeout_seconds"] for call in agent.call_args_list] == [
            5,
            3,
        ]
    with patch(
        "app.harness.runtime.run_agent",
        side_effect=["{", PlannerUnavailableError("busy"), DATA],
    ) as agent:
        with pytest.raises(ValueError):
            review_json(runtime, "test", "input", 5)
        assert agent.call_count == 2


@pytest.mark.parametrize(
    ("text", "claimed", "expected"),
    [
        ("Published online: June 13, 2023", "compliant", "compliant"),
        ("发表日期：2023年6月13日", "compliant", "compliant"),
        ("Publication date: 14 Jun 2023", "non_compliant", "non_compliant"),
        ("Published: 2023-06-14", "compliant", "unable_to_determine"),
        ("Not published 2023-06-13", "compliant", "not_applicable"),
        ("Revision Accepted: 2023-06-13", "compliant", "not_applicable"),
        ("July - August 2023", "non_compliant", "not_applicable"),
        ("July - August 2023", "unable_to_determine", "not_applicable"),
        ("July - August 2023", "not_applicable", "not_applicable"),
    ],
)
def test_publication_day_requires_dated_publication_evidence(
    text: str, claimed: str, expected: str
) -> None:
    payload: dict[str, object] = {
        "kind": "paper",
        "form": {"publication_status": "published", "publication_date": "2023-06-13"},
        "blocks": [
            {
                "file_id": "paper",
                "page_number": 1,
                "paragraph_id": None,
                "source_id": "S1",
                "text": text,
            }
        ],
    }
    check = {
        "rule_id": "publication_date_recorded",
        "conclusion": claimed,
        "severity": "info",
        "explanation": "model claim",
        "evidence": [{"source_id": "S1"}],
    }
    with patch(
        "app.submissions.review.request_submission_review",
        return_value={"checks": [check]},
    ):
        (result,) = invoke_model({"mode": "pi"}, payload)
    assert result["conclusion"] == expected
    if expected == "unable_to_determine":
        assert result["limitations"] and "model claim" not in json.dumps(result)
    if expected == "not_applicable":
        assert not result["limitations"] and not result["evidence"]
        assert "model claim" not in json.dumps(result)


@pytest.mark.parametrize("date", [None, "", "2023-06-13"])
def test_published_paper_does_not_require_a_day_check(date: str | None) -> None:
    fields = {
        "title": "Study",
        "publication_status": "published",
        "contribution": "Writing",
    }
    if date is not None:
        fields["publication_date"] = date
    form = validate_submission_form("paper", fields, ["paper"])
    assert form.get("publication_date") == date
    payload = {
        "kind": "paper",
        "form": form,
        "blocks": [
            {
                "source_id": "S1",
                "file_id": "paper",
                "page_number": 1,
                "paragraph_id": None,
                "text": "July - August 2023 Vol. 39 No. 4",
            }
        ],
    }
    status = {
        "rule_id": "publication_status",
        "conclusion": "compliant",
        "severity": "info",
        "explanation": "原件有卷期",
        "evidence": [{"source_id": "S1"}],
    }
    with patch(
        "app.submissions.review.request_submission_review",
        return_value={"checks": [status]},
    ):
        (result,) = invoke_model({"mode": "pi"}, payload)
    assert result["conclusion"] == "compliant"
    assert result["evidence"][0]["source_id"] == "S1"


@pytest.mark.parametrize(
    ("date", "rule"),
    [
        ("", "paper_publication_date"),
        ("", "publication_date_check"),
        ("2023-06-13", "publication_date_recorded"),
        ("2023-06-13", "publication_date_match"),
    ],
)
def test_optional_dates_do_not_trigger_a_request_for_proof(
    date: str, rule: str
) -> None:
    payload = {
        "kind": "paper",
        "form": {"publication_status": "published", "publication_date": date},
        "blocks": [
            {
                "source_id": "S1",
                "file_id": "paper",
                "page_number": 1,
                "paragraph_id": None,
                "text": "July - August 2023 Vol. 39 No. 4",
            }
        ],
    }
    check = {
        "rule_id": rule,
        "conclusion": "unable_to_determine",
        "severity": "blocking",
        "explanation": "缺少发表日",
        "limitations": ["请补交精确日期证明"],
    }
    with patch(
        "app.submissions.review.request_submission_review",
        return_value={"checks": [check]},
    ):
        (result,) = invoke_model({"mode": "pi"}, payload)
    assert result["conclusion"] == "not_applicable"
    assert not result["limitations"] and not result["suggestion"]


@pytest.mark.parametrize("status", ["submitted", "accepted", "published"])
def test_optional_publication_day_keeps_other_date_constraints(status: str) -> None:
    with pytest.raises(ValueError, match="有效"):
        validate_submission_form(
            "paper",
            {
                "title": "Study",
                "publication_status": status,
                "publication_date": "2023-02-30",
                "contribution": "Writing",
            },
            ["paper"],
        )
