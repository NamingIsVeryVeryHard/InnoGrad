from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol


class TeacherAgentError(Exception):
    status_code = 422
    code = "INVALID_QUERY"

    def __init__(self, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class PlannerUnavailableError(TeacherAgentError):
    status_code = 503
    code = "PLANNER_UNAVAILABLE"


class PlannerConfigError(TeacherAgentError):
    status_code = 503
    code = "PLANNER_CONFIG_ERROR"


class PlannerInvalidOutputError(TeacherAgentError):
    status_code = 502
    code = "INVALID_PLANNER_OUTPUT"


class RetryablePlannerOutputError(PlannerInvalidOutputError):
    pass


class ToolBudget(Protocol):
    @property
    def max_queries(self) -> int: ...

    @property
    def max_tool_retries(self) -> int: ...


class TurnControl(Protocol):
    def check(self) -> None: ...
    def begin_message(self) -> None: ...
    def reasoning(self) -> None: ...
    def stream_text(self, delta: str) -> None: ...
    def record_tool(self, call_id: str, name: str) -> None: ...
    def finish_tool(
        self,
        call_id: str,
        outcome: str,
        receipts: list[dict[str, object]] | None = None,
    ) -> None: ...
    def drain(self) -> list[str]: ...
    def delivered_message(self, parts: list[dict[str, object]]) -> None: ...
    def settled(self) -> None: ...


VerifyReceipts = Callable[[list[dict[str, object]]], None]


def tool_names(descriptions: Iterable[Mapping[str, object]]) -> frozenset[str]:
    names: set[str] = set()
    for tool in descriptions:
        name = tool.get("name")
        if not isinstance(name, str) or not name or name in names:
            raise PlannerConfigError("MCP 工具名称无效或重复")
        names.add(name)
    return frozenset(names)


ToolOutcome = Literal["query", "retry", "clarification"]


@dataclass(frozen=True, slots=True)
class ToolRegistry:
    descriptions: tuple[Mapping[str, object], ...]
    validate: Callable[
        [str, dict[str, object], bool, dict[str, object], set[str]], ToolOutcome
    ]

    @property
    def names(self) -> frozenset[str]:
        return tool_names(self.descriptions)
