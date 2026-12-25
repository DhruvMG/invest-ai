"""LLM requests with structured output through forced tool use.

Every request names one tool with a strict JSON schema and forces the model to
call it, so the reply is the tool's input. The shared system prompt comes first
and is marked for prompt caching. Thinking is off: the tasks are extraction
with quotes, and forced tool use needs it off.

`LlmBackend` is what the research code calls; `AnthropicBackend` is the real
one (single calls and Message Batches), tests use a fake.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

logger = logging.getLogger(__name__)

MAX_INPUT_TOKENS = 100_000  # Haiku 5.5 is billed at a higher rate above this
CHARS_PER_TOKEN = 3.0  # conservative: English filings run nearer 4
BATCH_POLL_SECONDS = 30.0


class LlmError(RuntimeError):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: Mapping[str, Any]

    def definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.schema,
            "strict": True,
        }


@dataclass(frozen=True)
class LlmRequest:
    task: str  # profile, peers, risks, themes, explainer (sub-steps: "themes.chunk", ...)
    model: str
    system: str
    prompt: str
    tool: Tool
    max_tokens: int

    def params(self) -> dict[str, Any]:
        """Messages API parameters, for a single call or a batch entry."""
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": [
                {"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [{"role": "user", "content": self.prompt}],
            "tools": [self.tool.definition()],
            "tool_choice": {"type": "tool", "name": self.tool.name},
            "thinking": {"type": "disabled"},
        }

    @property
    def request_hash(self) -> str:
        body = json.dumps(self.params(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(body.encode()).hexdigest()

    def estimated_input_tokens(self) -> int:
        chars = len(self.system) + len(self.prompt) + len(json.dumps(self.tool.schema))
        return int(chars / CHARS_PER_TOKEN) + 100


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class LlmResponse:
    data: dict[str, Any]
    usage: Usage
    batch: bool = False


class LlmBackend(Protocol):
    def complete(self, request: LlmRequest) -> LlmResponse: ...

    def complete_batch(
        self, requests: Mapping[str, LlmRequest]
    ) -> dict[str, LlmResponse | LlmError]: ...


def check_size(request: LlmRequest) -> None:
    estimate = request.estimated_input_tokens()
    if estimate > MAX_INPUT_TOKENS:
        raise LlmError(
            f"{request.task}: about {estimate:,} input tokens, over the "
            f"{MAX_INPUT_TOKENS:,} limit; the input should have been chunked"
        )


def _usage(message: Any) -> Usage:
    u = message.usage
    return Usage(
        input_tokens=int(u.input_tokens or 0),
        output_tokens=int(u.output_tokens or 0),
        cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
        cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
    )


def response_from_message(message: Any, tool_name: str, *, batch: bool = False) -> LlmResponse:
    """The forced tool call's input. Raises if the reply was cut off or refused."""
    stop = message.stop_reason
    if stop == "max_tokens":
        raise LlmError("the reply hit max_tokens before the tool call finished")
    if stop == "refusal":
        raise LlmError("the model declined the request")
    for block in message.content:
        if block.type == "tool_use" and block.name == tool_name:
            data = block.input
            if isinstance(data, str):  # defensive: parse rather than trust a string
                data = json.loads(data)
            if not isinstance(data, dict):
                raise LlmError(f"tool input was {type(data).__name__}, expected an object")
            return LlmResponse(data=data, usage=_usage(message), batch=batch)
    raise LlmError(f"no {tool_name} tool call in the reply (stop reason {stop})")


@dataclass
class AnthropicBackend:
    """The Anthropic API. The SDK retries rate limits and server errors itself."""

    client: Any = None
    poll_seconds: float = BATCH_POLL_SECONDS
    sleep: Callable[[float], None] = time.sleep
    on_wait: Callable[[str], None] = field(default=lambda status: None)

    def __post_init__(self) -> None:
        if self.client is None:
            import anthropic

            from invest_ai.config import get_settings

            key = get_settings().anthropic_api_key
            self.client = anthropic.Anthropic(api_key=key.get_secret_value() if key else None)

    def complete(self, request: LlmRequest) -> LlmResponse:
        check_size(request)
        message = self.client.messages.create(**request.params())
        return response_from_message(message, request.tool.name)

    def complete_batch(
        self, requests: Mapping[str, LlmRequest]
    ) -> dict[str, LlmResponse | LlmError]:
        for request in requests.values():
            check_size(request)
        batch = self.client.messages.batches.create(
            requests=[{"custom_id": cid, "params": r.params()} for cid, r in requests.items()]
        )
        while True:
            batch = self.client.messages.batches.retrieve(batch.id)
            if batch.processing_status == "ended":
                break
            counts = batch.request_counts
            self.on_wait(f"batch {batch.id}: {counts.processing} processing")
            self.sleep(self.poll_seconds)
        results: dict[str, LlmResponse | LlmError] = {}
        for item in self.client.messages.batches.results(batch.id):
            matched = requests.get(item.custom_id)
            if matched is None:
                continue
            outcome = item.result
            if outcome.type == "succeeded":
                try:
                    results[item.custom_id] = response_from_message(
                        outcome.message, matched.tool.name, batch=True
                    )
                except LlmError as exc:
                    results[item.custom_id] = exc
            else:
                results[item.custom_id] = LlmError(f"batch request {outcome.type}")
        return results
