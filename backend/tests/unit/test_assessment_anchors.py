"""Check scoring against cited facts, including inconsistent model extractions."""

from collections.abc import Mapping
from typing import Any
from unittest.mock import patch

import pytest

from app.assessments import agent
from app.assessments.annual import DIMENSIONS, annual_requirements
from app.assessments.rules import requirements, score_scholarship


def scholarship(
    text: str,
    *,
    citation: str = "R0001",
    attachment: str = "",
    scores: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    form = {
        "title": "奖学金",
        "summary": "年度总结",
        "research_application": text,
        "student_service": "班长；参加志愿服务",
    }
    response = {
        "strategy": 12,
        "contribution": 12,
        "importance": 10,
        "completion": 6,
        "application": 8,
        "research_source_ids": [citation],
        "research_reason": "国家重大项目负责人，成果已在国家平台上线。",
        **(scores or {}),
    }
    blocks = (
        [{"file_id": "f", "page_number": 1, "paragraph_id": None, "text": attachment}]
        if attachment
        else []
    )
    pack = {"snapshot": {"requirements": requirements("scholarship"), "form": form}}
    with patch.object(agent, "request_structured", return_value=response):
        return agent.suggest(pack, {"mode": "pi"}, blocks)


@pytest.mark.parametrize("closed", [True, False])
def test_project_completion_and_actual_use_are_independent(closed: bool) -> None:
    status = "已结题" if closed else "尚未结题"
    text = (
        f"本人作为核心成员参与校级智能教育项目，已完成系统原型，项目{status}。"
        "在两所学校试用，尚未上线。下一步计划接入国家智慧教育平台。"
    )
    result = scholarship(text)
    assert result["scores"] == {
        "papers": 0,
        "patents": 0,
        "competitions": 0,
        "strategy": 10,
        "contribution": 9,
        "importance": 6,
        "completion": 6 if closed else 4,
        "application": 4,
        "student_work": 3,
        "social_service": 1,
    }
    assert result["total"] == (39 if closed else 37)
    assert result["evidence"][0]["quote"] == text
    assert "国家重大" not in str(result["reasons"])
    assert result["source"] == "model_assisted_rules"


def test_only_cited_evidence_can_support_a_research_anchor() -> None:
    result = scholarship(
        "本人主持国家战略项目，已结题。",
        citation="B0001",
        attachment="校级智能教育项目仍在研，已完成系统原型。",
    )
    assert result["scores"]["strategy"] == 10
    assert result["scores"]["importance"] == 6
    assert result["scores"]["completion"] <= 4
    assert list(result["citation_index"]) == ["B0001"]


def test_within_band_judgement_preserves_actual_work_and_excludes_invented_role() -> (
    None
):
    text = "本人参与校级智能教育项目，负责开发课堂反馈模块。已完成系统原型，在两所学校试用。"
    scores = {
        "strategy": 8,
        "contribution": 7,
        "importance": 5,
        "completion": 3,
        "application": 3,
    }
    result = scholarship(text, scores=scores)
    assert {key: result["scores"][key] for key in scores} == scores
    assert "负责开发课堂反馈模块" in result["reasons"]["contribution"]
    assert "项目负责人" not in str(result["reasons"])
    assert scholarship(text, scores=dict.fromkeys(scores, 0.0))["total"] == 4


@pytest.mark.parametrize(
    "text",
    [
        "本人未参与智能教育项目，系统尚未上线。",
        "下一步计划开发智能教育平台。",
        "暂无科研成果。",
    ],
)
def test_unsubstantiated_research_cannot_add_points(text: str) -> None:
    assert scholarship(text)["total"] == 4
    assert (
        score_scholarship(
            {"title": "申请", "summary": "总结", "research_application": text}
        )["total"]
        == 0
    )


def midterm(
    name: str, text: str, *, observed: bool, credits: float | None = 32
) -> dict[str, Any]:
    blocks = [{"file_id": "f", "page_number": 3, "paragraph_id": None, "text": text}]
    facts = {
        "dimensions": [
            {
                "name": dim,
                "claim_present": dim == name,
                "observed_present": dim == name and observed,
                "target_status": "达标" if dim == name else "未体现",
                "source_ids": ["B0001"] if dim == name else [],
                "basis": "模型认为已达标" if dim == name else "未体现",
            }
            for dim in DIMENSIONS
        ],
        "ai_writing_note": "",
    }
    return agent.validate_references(
        facts,
        agent.source_catalog(blocks),
        blocks,
        annual_requirements(required_credits=credits),
    )


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("课程学习", "课程学习已修满32学分。"),
        ("文献阅读", "本年度已阅读52篇文献。"),
        ("科研训练", "于2026年3月12日投稿论文1篇，尚在审稿。"),
        ("学术交流", "本年度参加学术会议两次。"),
    ],
)
def test_explicit_observations_survive_model_omission(name: str, text: str) -> None:
    result = midterm(name, text, observed=False)
    index = DIMENSIONS.index(name)
    assert result["facts"][index]["observed_present"]
    assert result["dimensions"][index]["information"] == 40
    assert result["evidence"] == [
        {"label": name, "quote": text, "source": "附件·f 第3页（B0001）"}
    ]


def test_course_credits_use_only_actual_total_and_configured_target() -> None:
    text = "课程学习已修满28.5学分。计划修满35学分。"
    result = midterm("课程学习", text, observed=True)
    assert result["facts"][1]["target_status"] == "未达标"
    assert result["dimensions"][1]["cap"] == 59
    assert "28.5" in result["dimensions"][1]["basis"]
    missing = midterm("课程学习", text, observed=True, credits=None)
    assert missing["dimensions"][1]["cap"] == 79
    assert missing["facts"][1]["target_status"] != "未达标"


@pytest.mark.parametrize("text", ["选修课已修满8学分。", "已修满9学分。已修满32学分。"])
def test_ambiguous_or_partial_credits_do_not_override_course_assessment(
    text: str,
) -> None:
    result = midterm("课程学习", text, observed=False)
    assert not result["facts"][1]["observed_present"]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("实践落地", "计划在两所中学试用系统，尚未开展试点。"),
        ("文献阅读", "计划阅读60篇文献。"),
        ("课程学习", "计划修满32学分。"),
        ("科研训练", "计划于2026年3月12日投稿论文1篇。"),
    ],
)
def test_plans_do_not_establish_actual_observations(name: str, text: str) -> None:
    result = midterm(name, text, observed=True)
    fact = result["facts"][DIMENSIONS.index(name)]
    assert not fact["observed_present"]
    assert fact["target_status"] == "待核验"


def test_unrelated_citation_requires_review_without_credit_for_claim() -> None:
    text = "The author completed the experiment and analysis."
    name = "智能教育契合度"
    result = midterm(name, text, observed=True)
    dimension = result["dimensions"][DIMENSIONS.index(name)]
    assert dimension["information"] == 9
    assert dimension["target"] == 40
    assert "待核验" in dimension["basis"]
    assert result["evidence"][0]["quote"] == text
    assert any(
        name in warning and "单独复核" in warning for warning in result["warnings"]
    )
