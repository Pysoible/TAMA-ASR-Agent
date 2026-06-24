from __future__ import annotations

from typing import Any, Literal, TypedDict


class Part(TypedDict, total=False):
    """A single rendered turn-part in the chat transcript.

    Kept identical to the RecursiveTime harness `Part` so the reused
    translate/sdk_runner/message_log modules work unchanged and the frontend
    can render assistant text + tool-call cards the same way.
    """

    id: str
    timestamp: str
    role: Literal["user", "assistant", "system", "tool"]
    type: Literal["text", "tool_call", "tool_use", "tool_result", "result", "raw"]
    text: str
    name: str
    input: Any
    intend: str
    toolUseId: str
    status: Literal["pending", "completed"]
    resultText: str
    resultRaw: Any
    raw: Any
