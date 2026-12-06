from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


METRICS = {
    "goal",
    "delivery",
    "training",
    "submission",
    "attendance",
    "sharing",
    "reading",
    "training_complete",
    "submission_complete",
    "attendance_complete",
    "sharing_complete",
    "reading_complete",
    "contribution_role",
    "contribution_artifact",
    "contribution_link",
    "education_problem",
    "education_scene",
    "education_method",
    "education_validation",
    "practice_artifact",
    "practice_test",
    "practice_trial",
    "practice_delivery",
    "practice_effect",
}


class PipelineError(ValueError):
    """A safe, user-facing pipeline error without provider or document leakage."""


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    page_id: str = Field(alias="pageId", min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=2000)


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str = Field(min_length=1, max_length=120)
    metric: str
    event_id: str = Field(alias="eventId", min_length=1, max_length=300)
    value: bool | None
    date: str | None
    coverage_period: str | None = Field(
        default=None, alias="coveragePeriod", min_length=1, max_length=100
    )
    evidence: list[Evidence] = Field(min_length=1, max_length=20)

    @field_validator("date")
    @classmethod
    def valid_date(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("invalid date") from exc
        return value

    @field_validator("metric")
    @classmethod
    def known_metric(cls, value: str) -> str:
        if value not in METRICS:
            raise ValueError("unknown metric")
        return value


class Facts(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    student_id: str = Field(alias="studentId", min_length=1, max_length=80)
    identity_evidence: list[Evidence] = Field(
        alias="identityEvidence", min_length=1, max_length=20
    )
    observations: list[Observation] = Field(max_length=2000)

    @model_validator(mode="after")
    def unique_observation_ids(self):
        if len({item.id for item in self.observations}) != len(self.observations):
            raise ValueError("duplicate observation id")
        return self


class OrganizedObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str = Field(min_length=1, max_length=120)
    subject: str = Field(min_length=1, max_length=200)
    event_type: str = Field(alias="eventType", min_length=1, max_length=120)
    claim: str = Field(min_length=1, max_length=2000)
    time_text: str | None = Field(alias="timeText", max_length=300)
    time_precision: Literal[
        "date", "month", "year", "academic_year", "range", "unknown"
    ] = Field(alias="timePrecision")
    evidence: list[Evidence] = Field(min_length=1, max_length=20)
    conflict: bool
    notes: list[str] = Field(max_length=20)


class Unresolved(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    evidence: list[Evidence] = Field(max_length=20)


class OrganizedFacts(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    student_id: str = Field(alias="studentId", min_length=1, max_length=80)
    identity_evidence: list[Evidence] = Field(
        alias="identityEvidence", min_length=1, max_length=20
    )
    observations: list[OrganizedObservation] = Field(max_length=2000)
    unresolved: list[Unresolved] = Field(max_length=200)
    rule_facts: Facts = Field(alias="ruleFacts")

    @model_validator(mode="after")
    def unique_observation_ids(self):
        if len({item.id for item in self.observations}) != len(self.observations):
            raise ValueError("duplicate organized observation id")
        return self
