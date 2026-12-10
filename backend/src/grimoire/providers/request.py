"""The exact bytes a call sends, and the envelope a human or app authorizes.

The authorized payload binds the destination URL and the body together, so an
approval for one endpoint cannot be spent on another.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from .config import ProviderEndpoint

ROLES = ("system", "user", "assistant")


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    content: str = field(repr=False)

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        if type(self.content) is not str:
            raise ValueError("message content must be a string")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """An opaque prompt with a required output bound, so every call is capped."""

    messages: tuple[ChatMessage, ...] = field(repr=False)
    max_output_tokens: int = 0
    temperature: float | None = None
    post_history_direction: str = field(default="", repr=False)

    @classmethod
    def from_generation_messages(cls, messages: tuple[tuple[str, str], ...], max_output_tokens: int, *,
                                 temperature: float | None = None) -> ModelRequest:
        """Recognize the final direction produced by the actor prompt composer."""
        direction = ""
        if len(messages) > 1 and messages[-1][0] == "system":
            direction = messages[-1][1]
            messages = messages[:-1]
        return cls(tuple(ChatMessage(role, content) for role, content in messages), max_output_tokens,
                   temperature, direction)

    def __post_init__(self) -> None:
        if isinstance(self.messages, (str, bytes)) or not isinstance(self.messages, Iterable):
            raise ValueError("messages must be a collection of ChatMessage")
        messages = tuple(self.messages)
        if not messages or not all(isinstance(m, ChatMessage) for m in messages):
            raise ValueError("a request needs at least one ChatMessage")
        object.__setattr__(self, "messages", messages)
        if not isinstance(self.post_history_direction, str):
            raise ValueError("post_history_direction must be text")
        tokens = self.max_output_tokens
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 1:
            raise ValueError("max_output_tokens must be an int >= 1")
        temperature = self.temperature
        if temperature is not None and (isinstance(temperature, bool) or not isinstance(
                temperature, (int, float)) or not math.isfinite(temperature)):
            raise ValueError("temperature must be a finite number or None")


def _dumps(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _messages_body(request: ModelRequest, model: str) -> dict[str, object]:
    """Anthropic's Messages API: leading system messages become the top-level ``system``."""
    messages = list(request.messages)
    system = []
    while messages and messages[0].role == "system":
        system.append(messages.pop(0).content)
    if not messages or any(m.role == "system" for m in messages):
        raise ValueError("the Messages API takes system text only before the first turn, "
                         "and needs at least one turn after it")
    body: dict[str, object] = {"model": model, "max_tokens": request.max_output_tokens}
    joined = "\n\n".join(text for text in system if text)
    if joined:  # the API refuses an empty system block
        body["system"] = joined
    turns = [{"role": m.role, "content": m.content} for m in messages]
    if request.post_history_direction:
        # Messages has no later system role. Preserve the correction after the transcript.
        if messages[-1].role == "user":
            turns[-1]["content"] += "\n\n" + request.post_history_direction
        else:
            turns.append({"role": "user", "content": request.post_history_direction})
    body["messages"] = turns
    body["stream"] = True
    return body


def request_body(request: ModelRequest, endpoint: ProviderEndpoint, model: str) -> bytes:
    """Compact, deterministic, ASCII-only JSON for one streaming completion."""
    if endpoint.protocol == "anthropic_messages":
        body = _messages_body(request, model)
        if request.temperature is not None:
            body["temperature"] = request.temperature
        return _dumps(body)
    turns = [{"role": m.role, "content": m.content} for m in request.messages]
    if request.post_history_direction:
        turns.append({"role": "system", "content": request.post_history_direction})
    body = {
        "model": model,
        "messages": turns,
        "stream": True,
        "stream_options": {"include_usage": True},
        endpoint.max_tokens_field: request.max_output_tokens,
    }
    if request.temperature is not None:
        body["temperature"] = request.temperature
    return _dumps(body)


def request_digest(request: ModelRequest) -> str:
    """Identifies a request's content without holding its text."""
    return hashlib.sha256(_dumps([
        [[m.role, m.content] for m in request.messages] + (
            [["system", request.post_history_direction]] if request.post_history_direction else []),
        request.max_output_tokens, request.temperature,
    ])).hexdigest()


def envelope(url: str, body: bytes) -> bytes:
    """The authorized payload: destination and exact body, canonically encoded."""
    return json.dumps({"body": body.decode("ascii"), "url": url}, ensure_ascii=True,
                      separators=(",", ":"), sort_keys=True).encode("ascii")


def open_envelope(payload: bytes) -> tuple[str, bytes]:
    value = json.loads(payload)
    return value["url"], value["body"].encode("ascii")
