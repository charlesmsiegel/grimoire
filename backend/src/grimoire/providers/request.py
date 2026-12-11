"""The exact bytes a call sends, and the envelope a human or app authorizes.

The authorized payload binds the destination URL and the body together, so an
approval for one endpoint cannot be spent on another.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace

from .config import ProviderEndpoint

ROLES = ("system", "user", "assistant")


@dataclass(frozen=True, slots=True)
class PostImage:
    chat: str
    post: str
    image: str
    audience: str
    after: int | None = None
    carried_alt: str | None = None

    def __post_init__(self):
        if self.after is not None and (type(self.after) is not int or self.after < 0):
            raise ValueError("Invalid picture position.")
        if self.carried_alt is not None and not isinstance(self.carried_alt, str):
            raise ValueError("Invalid carried image description.")


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    content: str = field(repr=False)
    images: tuple[PostImage, ...] = field(default=(), repr=False)

    carrier: bool = False

    def __post_init__(self) -> None:
        if type(self.carrier) is not bool or self.carrier and (self.role != 'user' or self.content):
            raise ValueError('Invalid image carrier.')
        if not isinstance(self.images, tuple) or not all(isinstance(p, PostImage) for p in self.images):
            raise ValueError("Message images must be scoped post references.")
        if self.images and self.role != "user":
            raise ValueError("Post pictures belong to user-role content only.")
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
    def from_generation_messages(cls, messages: Iterable[ChatMessage | tuple[str, str]], max_output_tokens: int, *,
                                 temperature: float | None = None) -> ModelRequest:
        """Recognize the final direction produced by the actor prompt composer."""
        turns = tuple(message if isinstance(message, ChatMessage) else ChatMessage(*message) for message in messages)
        direction = ""
        if len(turns) > 1 and turns[-1].role == "system":
            direction = turns[-1].content
            turns = turns[:-1]
        return cls(turns, max_output_tokens, temperature, direction)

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


def freeze_messages(messages):
    """Owner prompt captures keep the already composed reference set and its text lowering."""
    return [{"role": m.role, "content": m.content,
             **({"carrier": True} if m.carrier else {}),
             **({"images": [{k: v for k, v in asdict(ref).items() if v is not None} for ref in m.images]} if m.images else {})} for m in messages]


def restore_messages(rows):
    if not isinstance(rows, (list, tuple)):
        raise ValueError("A frozen prompt requires messages.")
    messages = []
    count = 0
    for row in rows:
        if not isinstance(row, Mapping) or not {"role", "content"} <= row.keys() <= {"role", "content", "images", "carrier"}:
            raise ValueError("Invalid frozen message.")
        images = row.get("images", ())
        if not isinstance(images, (list, tuple)) or len(images) > 20 - count:
            raise ValueError("Invalid frozen picture count.")
        refs = []
        for ref in images:
            if (not isinstance(ref, Mapping) or not {"chat", "post", "image", "audience"} <= ref.keys() <= {"chat", "post", "image", "audience", "after", "carried_alt"}
                    or not all(isinstance(v, str) and 0 < len(v) <= 4096 for v in (ref[k] for k in ("chat", "post", "image", "audience")))):
                raise ValueError("Invalid frozen picture reference.")
            refs.append(PostImage(**ref))
        count += len(refs)
        messages.append(ChatMessage(row["role"], row["content"], tuple(refs), row.get("carrier", False)))
    return tuple(messages)


def compose_images(request, limit):
    remaining = max(0, min(20, limit))
    messages = []
    for message in reversed(request.messages):
        keep = message.images[-remaining:] if remaining else ()
        remaining -= len(keep)
        if keep or not message.carrier:
            messages.append(replace(message, images=keep))
    return replace(request, messages=tuple(reversed(messages)))


def _dumps(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _messages_body(request: ModelRequest, model: str) -> dict[str, object]:
    """Anthropic's Messages API: leading system messages become the top-level ``system``."""
    messages = [m for m in request.messages if not m.carrier]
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


def request_body(request: ModelRequest, endpoint: ProviderEndpoint, model: str, *, messages=None) -> bytes:
    """Compact, deterministic, ASCII-only JSON for one streaming completion."""
    if endpoint.protocol == "anthropic_messages":
        body = _messages_body(request, model)
        if request.temperature is not None:
            body["temperature"] = request.temperature
        return _dumps(body)
    turns = (list(messages) if messages is not None else
             [{"role": m.role, "content": m.content} for m in request.messages if not m.carrier])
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
        [[m.role, m.content, *[asdict(ref) for ref in m.images]] for m in request.messages] + (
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


def tagged_messages(rows, resolve):
    """Translate a verified tagged snapshot. Its resolver binds local URLs to witnessed posts."""
    messages = []
    if not isinstance(rows, list):
        raise ValueError("Invalid snapshot messages.")
    for row in rows:
        if not isinstance(row, dict) or not {"role", "content"} <= row.keys() <= {"role", "content", "carrier"}:
            raise ValueError("Unsupported snapshot message.")
        role, content, carrier = row["role"], row["content"], row.get("carrier", False)
        if isinstance(content, str):
            messages.append(ChatMessage(role, content, carrier=carrier))
            continue
        if not isinstance(content, list):
            raise ValueError("Unsupported snapshot content.")
        text, refs = [], []
        position = 0
        for part in content:
            if not isinstance(part, dict):
                raise ValueError("Invalid snapshot part.")
            if part.get("type") == "text" and set(part) == {"type", "text"} and isinstance(part["text"], str):
                text.append(part["text"])
                position += len(part["text"])
            elif (role == "user" and part.get("type") == "image_ref"
                  and set(part) == {"type", "url", "alt", "carried"} and isinstance(part["url"], str)
                  and isinstance(part["alt"], str) and type(part["carried"]) is bool):
                ref = resolve(part["url"]) if part["url"].startswith("/api/") else None
                if ref is not None:
                    refs.append(replace(ref, after=position, carried_alt=part["alt"] if part["carried"] else None))
            else:
                raise ValueError("Unsupported snapshot part.")
        message = ChatMessage(role, "".join(text), tuple(refs), carrier)
        if refs or not carrier:
            messages.append(message)
    return messages
