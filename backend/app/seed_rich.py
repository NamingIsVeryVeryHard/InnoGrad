"""Deterministic fictional research records for the opt-in simulation cohort."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol, cast

from .assessments import rules
from .assessments.annual import DIMENSIONS
from .assessments.api import ConfirmInput, DimensionInput
from .db import AssessmentReview, Decision
from .submissions.forms import SubmissionKind

Form = dict[str, object]

# Each row follows the corresponding student's research direction.
TOPICS = (
    ("开放题评分", "评分者分歧", "多面 Rasch 模型"),
    ("几何证明导学", "提示时机", "多智能体辩论"),
    ("跨校课堂识别", "视角偏移", "域自适应"),
    ("自适应练习", "复习间隔", "知识追踪"),
    ("作文自动反馈", "事实偏差", "检索增强生成"),
    ("协同备课", "资源复用", "教学知识图谱"),
    ("形成性评价", "题目难度漂移", "贝叶斯估计"),
    ("代数解题辅导", "错因定位", "分步推理验证"),
    ("课堂互动分析", "多人遮挡", "时序特征融合"),
    ("在线阅读支持", "认知负荷", "眼动序列分析"),
    ("编程作业点评", "反馈一致性", "对比学习"),
    ("虚拟实验教学", "操作遗漏", "过程挖掘"),
)
VENUES = (
    "学习科学与测评研究",
    "Journal of Intelligent Tutoring",
    "教育视觉计算学报",
    "Adaptive Learning Research",
    "语言智能与教育",
    "数字教学实践研究",
)
IDENTITIES = ("first_author", "co_first_author", "corresponding_author", "other_author")
STATES = ("archived", "approved", "returned", "pending_review", "draft")


# Milestones are ordered newest first. Scholarship applications cite the latest archive.
HISTORIES: tuple[tuple[tuple[str, str], ...], ...] = (
    (
        ("2026-09-16", "published"),
        ("2026-05-11", "accepted"),
        ("2026-02-24", "published"),
        ("2025-07-08", "published"),
        ("2024-11-20", "published"),
    ),
    (
        ("2026-10-03", "submitted"),
        ("2026-04-17", "accepted"),
        ("2025-12-05", "published"),
    ),
    (
        ("2026-08-12", "accepted"),
        ("2026-06-25", "published"),
        ("2025-09-19", "accepted"),
        ("2025-03-14", "published"),
    ),
    (
        ("2026-07-23", "published"),
        ("2026-03-12", "published"),
        ("2025-10-18", "published"),
    ),
    (("2026-09-28", "accepted"), ("2026-01-16", "submitted")),
    (
        ("2026-08-07", "submitted"),
        ("2026-05-22", "published"),
        ("2025-11-11", "published"),
        ("2025-06-17", "published"),
    ),
    (("2026-10-05", "accepted"), ("2026-04-08", "published")),
    (("2026-06-11", "submitted"),),
    (("2026-09-12", "published"), ("2026-07-14", "accepted")),
    (("2026-10-02", "submitted"),),
    (("2026-10-09", "accepted"), ("2026-09-22", "submitted")),
    (("2026-09-27", "submitted"),),
)


def academic_period(day: date) -> str:
    start = day.year if day.month >= 9 else day.year - 1
    return f"{start}—{start + 1}"


def archived_papers(
    index: int, name: str, year: int, as_of: date
) -> Iterator[tuple[date, Form]]:
    enrollment = date(year, 9, 1)
    latest = max(enrollment, as_of - timedelta(days=22))
    for edition, (milestone, publication) in enumerate(HISTORIES[index]):
        day = min(date.fromisoformat(milestone), latest)
        if day < enrollment:
            break
        yield day, paper(index, edition, name, day, publication, enrollment)
        latest = day - timedelta(days=7)


def paper(
    index: int, edition: int, name: str, day: date, publication: str, enrollment: date
) -> Form:
    topic, problem, method = TOPICS[index]
    title = (
        f"基于{method}的{topic}方法研究",
        f"{topic}中的{problem}：跨学期追踪研究",
        f"{topic}场景下的{problem}测量与效度检验",
        f"从实验室到真实课堂：{method}在{topic}中的迁移表现",
        f"{topic}数据集构建与标注一致性分析",
        f"{method}能否改善{topic}效果？一项班级对照实验",
        f"面向{topic}的{problem}诊断工具设计与评价",
    )[edition]
    serial = index * 10 + edition + 1
    elapsed = (day - enrollment).days
    if publication == "published" and elapsed < 90:
        publication = "accepted"
    if publication == "accepted" and elapsed < 30:
        publication = "submitted"
    identity = IDENTITIES[(index + edition) % 4]
    order = {
        "first_author": 1,
        "co_first_author": 2,
        "corresponding_author": 3,
        "other_author": 2,
    }[identity]
    authors = ["王若桐", ("徐嘉言", "赵文澜", "沈清越")[index % 3]]
    authors.insert(order - 1, name)
    doi = f"10.99999/innograd.sim.{day.year}.{serial:04d}"
    form: Form = {
        "title": "[模拟] " + title,
        "paper_metadata_version": 2,
        "publication_status": publication,
        "authors": [
            {"name": author, "order": pos} for pos, author in enumerate(authors, 1)
        ],
        "author_identity": identity,
        "author_order": order,
        "journal": VENUES[(index + edition) % len(VENUES)],
        "doi": doi,
        "article_url": f"https://doi.org/{doi}",
        "submission_date": (
            day
            - timedelta(
                days=min(
                    elapsed,
                    {"published": 105, "accepted": 66, "submitted": 0}[publication],
                )
            )
        ).isoformat(),
        "contribution": f"负责{topic}实验设计，整理{12 + serial}个班级的匿名记录，采用{method}复核{problem}案例并撰写方法与结果部分。",
    }
    if publication != "submitted":
        form["acceptance_date"] = (
            day - timedelta(days=32 if publication == "published" else 0)
        ).isoformat()
    if publication == "published":
        form["publication_date"] = day.isoformat()
    return form


@dataclass(frozen=True)
class Record:
    kind: SubmissionKind
    status: str
    day: date
    form: Form
    role: str | None = "other_proof"
    task_title: str = ""
    artifact: dict[str, str] | None = None


def records(
    index: int, name: str, year: int, stage: str, as_of: date, archived_paper: Form
) -> Iterator[Record]:
    """Distribute five states per kind among each grade's three students."""
    topic, problem, method = TOPICS[index]
    grade, position = divmod(index, 3)
    kinds: tuple[SubmissionKind, ...] = (
        "competition",
        "exchange",
        "software_copyright",
        "research_project",
        "paper",
        "annual",
        "midterm",
        "scholarship",
        "patent",
    )
    for offset, kind in enumerate(kinds):
        for slot, status in enumerate(STATES):
            if (slot + offset) % 3 != position:
                continue
            if slot == 0 and kind in ("annual", "paper"):
                continue  # Already archived by the baseline cohort.
            variant = grade + slot
            enrollment = date(year, 9, 1)
            day = max(
                enrollment, as_of - timedelta(days=(17, 1, 5, 3, 0)[slot] + index % 3)
            )
            event = max(enrollment, day - timedelta(days=2)).isoformat()
            code = f"{year}-{offset + 1}{slot + 1}"
            second = slot >= 3
            if kind == "paper":
                yield Record(
                    kind,
                    status,
                    day,
                    paper(
                        index,
                        5 + int(second),
                        name,
                        day,
                        ("published", "accepted", "submitted")[variant % 3],
                        enrollment,
                    ),
                )
            elif kind == "patent":
                yield Record(
                    kind,
                    status,
                    day,
                    {
                        "title": f"[模拟] 一种用于{topic}的{method}分析方法",
                        "patent_type": "发明专利",
                        "application_number": f"{event[:4]}1{index:03}00{slot:02}.0",
                        "applicant": "明川教育技术实验室",
                        "inventors": name,
                        "inventor_order": 1,
                        "application_date": event,
                        "patent_status": "applied",
                    },
                    "patent_application",
                )
            elif kind == "competition":
                individual = variant % 2 == 0
                contest = "教育数据创新挑战赛" if second else "研究生智慧教学设计大赛"
                role = ("award_certificate", "award_certificate", None)[variant % 3]
                yield Record(
                    kind,
                    status,
                    day,
                    {
                        "title": f"[模拟] {contest}·{topic}赛道",
                        "organizer": "长三角教育技术学会",
                        "award_level": ("省级一等奖", "全国二等奖", "校级三等奖")[
                            variant % 3
                        ],
                        "award_date": event,
                        "team_members": [name]
                        if individual
                        else [name, "郭思源", "潘逸辰"],
                        "my_role": "个人参赛" if individual else "队长",
                        "description": f"实现{topic}原型，现场演示{problem}诊断流程。",
                        "publicity_url": f"https://awards.example.org/results/{code}"
                        if variant % 3
                        else "",
                    },
                    role,
                )
            elif kind == "exchange":
                mode, proof = (
                    ("attend", "attendance_proof"),
                    ("talk", "presentation_proof"),
                    ("poster", "poster_proof"),
                    ("practice_task", "practice_task_proof"),
                )[variant % 4]
                yield Record(
                    kind,
                    status,
                    day,
                    {
                        "title": f"[模拟] {topic}"
                        + ("实践工作坊" if second else "青年学者论坛"),
                        "activity_date": event,
                        "end_date": max(
                            enrollment, day - timedelta(days=1)
                        ).isoformat(),
                        "location_or_organizer": ("上海", "杭州", "南京")[variant % 3]
                        + "·智慧教育研究中心",
                        "participation_mode": mode,
                        "presentation_title": f"{method}在{topic}中的应用",
                        "practice_task_description": f"主持{topic}小组试教，整理教师访谈与课堂观察表。",
                        "participation_summary": f"围绕{problem}与一线教师讨论误判样例，修订标注指南。",
                        "reference_url": f"https://events.example.org/{code}",
                    },
                    proof,
                )
            elif kind == "software_copyright":
                state, proof = (
                    ("registered", "copyright_certificate"),
                    ("applying", "registration_application"),
                    ("unregistered", "development_proof"),
                )[variant % 3]
                software: Form = {
                    "software_name": f"[模拟] {topic}"
                    + ("数据标注平台" if second else "诊断系统"),
                    "version": f"V1.{variant}",
                    "copyright_holders": [name, "明川教育技术实验室"],
                    "development_work": f"实现{method}模块，编写{problem}测试用例和批量导出接口。",
                    "registration_status": state,
                }
                if state == "registered":
                    software.update(
                        registration_number=f"{event[:4]}SR9{year}{slot:02}",
                        registration_date=event,
                    )
                yield Record(kind, status, day, software, proof)
            elif kind == "research_project":
                artifact, proof = (
                    ("experiment_report", "experiment_report"),
                    ("dataset", "dataset_doc"),
                    ("code", "code_artifact"),
                    ("prototype", "prototype_doc"),
                )[variant % 4]
                yield Record(
                    kind,
                    status,
                    day,
                    {
                        "project_name": f"[模拟] {topic}"
                        + ("校本应用试点" if second else "关键技术研究"),
                        "student_role": ("lead", "core_member", "participant", "other")[
                            variant % 4
                        ],
                        "role_description": (
                            "子课题负责人",
                            "算法设计",
                            "样本标注",
                            "合作校联络员",
                        )[variant % 4],
                        "completion_date": event,
                        "stage_deliverables": f"完成{topic}试点，归集{24 + index}节课的记录，按{problem}分组复核。",
                    },
                    proof,
                    artifact={
                        "artifact_type": artifact,
                        "name": topic
                        + ("实验报告", "样本清单", "代码说明", "原型手册")[variant % 4],
                    },
                )
            elif kind in ("annual", "midterm"):
                label = "中期考核" if kind == "midterm" else "年度培养报告"
                label += "补充材料" if second else "阶段总结"
                progress = (
                    "试验尚未完成，目前仅整理了首批课堂观察表，缺少对照组和个别访谈记录。"
                    if stage == "入学训练" and kind == "midterm"
                    else f"围绕{topic}开展两轮课堂试验，负责样本筛选、{method}实现和误差分析，在组会汇报{problem}案例。"
                )
                yield Record(
                    kind,
                    status,
                    day,
                    {
                        "title": f"[模拟] {topic}·{label}",
                        "grade_stage": f"{year}级 · {stage}",
                        "summary": f"本阶段完成研究方法课和{36 + index * 2}篇文献精读。{progress}",
                        "plan": f"下学期新增两所合作校，复核{problem}对结果的影响，提交{topic}试点报告。",
                    },
                    task_title=label,
                )
            else:
                label = "研究生创新奖学金" if second else "研究生学业奖学金"
                preliminary, applied = (1 + index % 2, 1 + grade % 2)
                yield Record(
                    kind,
                    status,
                    day,
                    {
                        "title": f"[模拟] {name}·{label}申请",
                        "summary": f"{topic}研究取得阶段成果。{problem}诊断相关专利初审通过{preliminary}件，另有{applied}件数据处理专利仅递交申请。",
                        "patent_preliminary": preliminary,
                        "patent_application_only": applied,
                        "software_count": index % 3,
                        "papers": [
                            {
                                "title": archived_paper["title"],
                                "venue": archived_paper["journal"],
                                "status": archived_paper["publication_status"],
                                "source_url": archived_paper["article_url"],
                                "role": {
                                    "first_author": "first",
                                    "co_first_author": "cofirst",
                                    "corresponding_author": "corresponding",
                                    "other_author": "second",
                                }[str(archived_paper["author_identity"])],
                                "grade": ("其他SCI/EI/核心", "其他正式论文")[index % 2],
                                "first_author_affiliation": "华东师范大学",
                                "affiliation": "ecnu",
                            }
                        ],
                        "competitions": [
                            {
                                "name": f"{topic}教学案例征集赛",
                                "level": "school",
                                "award": "second",
                                "role": "individual",
                                "team_size": 1,
                            }
                        ],
                        "research_application": f"负责校级{topic}系统试点，完成{method}模块，向教师提供{problem}分析报告。",
                        "student_service": f"担任班级学习委员，组织{2 + grade}次面向中学教师的志愿培训。",
                    },
                    task_title=label,
                )


class _ScoringRules(Protocol):
    def preview(self, kind: str, form: Form, rules: Form) -> Mapping[str, object]: ...
    def final_result(
        self, kind: str, body: ConfirmInput, rules: Form
    ) -> Mapping[str, object]: ...


def assessment_review(
    kind: str, decision: Decision, form: Form, requirements: Form
) -> AssessmentReview:
    scoring = cast(_ScoringRules, rules)
    suggestion = scoring.preview(kind, form, requirements)
    result: Form = {}
    conclusion = "returned"
    if decision.outcome == "approved":
        body = ConfirmInput(
            version_id=decision.version_id,
            expected_lock_version=2,
            outcome="approved",
            note=decision.opinion,
        )
        if kind == "scholarship":
            body.scores = cast(dict[str, float], suggestion["scores"])
            conclusion = "scored"
        else:
            limited = "试验尚未完成" in str(form["summary"])
            body.dimensions = [
                DimensionInput(
                    name=dimension,
                    information=24 if limited else 34,
                    target=29 if limited else 45,
                    target_status="部分达标" if limited else "达标",
                    basis=f"[模拟] {dimension}依据：{form['summary']}",
                )
                for dimension in DIMENSIONS
            ]

        result = dict(scoring.final_result(kind, body, requirements))
        if kind == "midterm":
            conclusion = (
                "passed" if result["suggested_conclusion"] == "合格" else "failed"
            )
        result["source"] = "simulation"
    result["original_suggestion"] = suggestion
    return AssessmentReview(
        version_id=decision.version_id,
        reviewer_id=decision.reviewer_id,
        conclusion=conclusion,
        result=result,
        note=decision.opinion,
        created_at=decision.created_at,
    )
