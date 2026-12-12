"""Public interface for teacher query planning, execution, and HTTP registration."""
from typing import TYPE_CHECKING

from .contract import (
    METRIC_CATALOG,
    ConversationDetail,
    ConversationSummary,
    CreateConversationRequest,
    DegreeFilter,
    DrilldownPatchTurnInput,
    NaturalLanguageTurnInput,
    PaperQuerySpec,
    PaperTimeRange,
    PublicationStatusFilter,
    QueryPatch,
    QuerySpec,
    ResultEnvelope,
    ReviewStatusFilter,
    ScholarshipQuerySpec,
    StructuredSpecTurnInput,
    TeacherAgentError,
    TurnRequest,
    TurnResponse,
    apply_patch,
    export_schemas,
    validate_query_spec,
)

if TYPE_CHECKING:
    from .api import register, router
    from .conversation import ActorContext, TeacherQueryEngine
    from .planner import ChatCompletionQueryPlanner, InnoAgentQueryPlanner, QueryPlanner, RuleQueryPlanner, build_planner

__all__ = [
    "ActorContext", "ChatCompletionQueryPlanner", "ConversationDetail", "ConversationSummary",
    "CreateConversationRequest", "DegreeFilter", "DrilldownPatchTurnInput", "InnoAgentQueryPlanner",
    "METRIC_CATALOG", "NaturalLanguageTurnInput", "PaperQuerySpec", "PaperTimeRange",
    "PublicationStatusFilter", "QueryPatch", "QueryPlanner", "QuerySpec", "ResultEnvelope",
    "ReviewStatusFilter", "RuleQueryPlanner", "ScholarshipQuerySpec", "StructuredSpecTurnInput",
    "TeacherAgentError", "TeacherQueryEngine", "TurnRequest", "TurnResponse", "apply_patch",
    "build_planner", "export_schemas", "register", "router", "validate_query_spec",
]


def __getattr__(name):
    """Keep query-only imports independent of the HTTP and agent runtimes."""
    if name in ("register", "router"):
        from . import api
        return getattr(api, name)
    if name in ("ActorContext", "TeacherQueryEngine"):
        from . import conversation
        return getattr(conversation, name)
    if name in ("ChatCompletionQueryPlanner", "InnoAgentQueryPlanner", "QueryPlanner",
                "RuleQueryPlanner", "build_planner"):
        from . import planner
        return getattr(planner, name)
    raise AttributeError(name)


def __dir__():
    return sorted(set(globals()) | set(__all__))
