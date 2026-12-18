from typing import TypeAlias

from a2ui.core import A2uiError
from a2ui.core.schema import AgentToRendererMessage

class TextPart:
    text: str

class A2uiPart:
    a2ui: list[AgentToRendererMessage]

class ErrorPart:
    error: A2uiError

StreamPart: TypeAlias = TextPart | A2uiPart | ErrorPart
