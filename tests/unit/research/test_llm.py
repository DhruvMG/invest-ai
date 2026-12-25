from types import SimpleNamespace
from typing import Any

import pytest

from invest_ai.research.llm import (
    MAX_INPUT_TOKENS,
    AnthropicBackend,
    LlmError,
    LlmRequest,
    Tool,
    check_size,
    response_from_message,
)

TOOL = Tool(
    "record_x",
    "Record x.",
    {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "required": ["x"],
        "additionalProperties": False,
    },
)


def request(prompt: str = "Read this.") -> LlmRequest:
    return LlmRequest("profile", "claude-haiku-5-5", "System rules.", prompt, TOOL, 4000)


def message(*blocks: Any, stop: str = "tool_use", **usage: int) -> SimpleNamespace:
    counts = {"input_tokens": 1000, "output_tokens": 200} | usage
    return SimpleNamespace(content=list(blocks), stop_reason=stop, usage=SimpleNamespace(**counts))


def tool_use(name: str, data: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", name=name, input=data)


def test_params_force_one_strict_tool_with_cached_system_and_no_thinking() -> None:
    params = request().params()

    assert params["tool_choice"] == {"type": "tool", "name": "record_x"}
    assert params["tools"][0]["strict"] is True
    assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert params["thinking"] == {"type": "disabled"}
    assert "temperature" not in params  # current models reject it
    assert params["messages"] == [{"role": "user", "content": "Read this."}]


def test_request_hash_is_stable_and_input_sensitive() -> None:
    assert request().request_hash == request().request_hash
    assert request().request_hash != request("Read that.").request_hash


def test_tool_input_is_the_reply() -> None:
    reply = response_from_message(
        message(
            SimpleNamespace(type="text"),
            tool_use("record_x", {"x": "y"}),
            cache_read_input_tokens=50,
            cache_creation_input_tokens=10,
        ),
        "record_x",
    )

    assert reply.data == {"x": "y"}
    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (1000, 200)
    assert (reply.usage.cache_read_tokens, reply.usage.cache_write_tokens) == (50, 10)


@pytest.mark.parametrize(
    ("msg", "error"),
    [
        (message(stop="max_tokens"), "max_tokens"),
        (message(stop="refusal"), "declined"),
        (message(tool_use("other", {}), stop="end_turn"), "no record_x tool call"),
        (message(tool_use("record_x", ["not", "an", "object"])), "expected an object"),
    ],
)
def test_bad_replies_raise(msg: SimpleNamespace, error: str) -> None:
    with pytest.raises(LlmError, match=error):
        response_from_message(msg, "record_x")


def test_oversized_request_is_refused() -> None:
    with pytest.raises(LlmError, match="should have been chunked"):
        check_size(request("x" * (MAX_INPUT_TOKENS * 4)))


class FakeMessages:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.batches = FakeBatches()

    def create(self, **params: Any) -> SimpleNamespace:
        self.sent.append(params)
        return message(tool_use("record_x", {"x": "direct"}))


class FakeBatches:
    def __init__(self) -> None:
        self.polls = 0
        self.requests: list[dict[str, Any]] = []

    def create(self, requests: list[dict[str, Any]]) -> SimpleNamespace:
        self.requests = requests
        return SimpleNamespace(id="batch_1")

    def retrieve(self, batch_id: str) -> SimpleNamespace:
        self.polls += 1
        status = "ended" if self.polls > 1 else "in_progress"
        return SimpleNamespace(
            id=batch_id, processing_status=status, request_counts=SimpleNamespace(processing=1)
        )

    def results(self, batch_id: str) -> list[SimpleNamespace]:
        ok, failed = (r["custom_id"] for r in self.requests)
        return [
            SimpleNamespace(
                custom_id=ok,
                result=SimpleNamespace(
                    type="succeeded", message=message(tool_use("record_x", {"x": "batched"}))
                ),
            ),
            SimpleNamespace(custom_id=failed, result=SimpleNamespace(type="expired")),
            SimpleNamespace(custom_id="unknown", result=SimpleNamespace(type="errored")),
        ]


def test_backend_single_call_sends_the_params() -> None:
    messages = FakeMessages()
    backend = AnthropicBackend(client=SimpleNamespace(messages=messages))

    reply = backend.complete(request())

    assert reply.data == {"x": "direct"}
    assert messages.sent == [request().params()]


def test_backend_batch_polls_and_maps_results_by_custom_id() -> None:
    messages = FakeMessages()
    slept: list[float] = []
    backend = AnthropicBackend(client=SimpleNamespace(messages=messages), sleep=slept.append)

    results = backend.complete_batch({"a": request("one"), "b": request("two")})

    assert slept == [backend.poll_seconds]
    ok = results["a"]
    assert not isinstance(ok, LlmError)
    assert ok.data == {"x": "batched"} and ok.batch
    assert isinstance(results["b"], LlmError)
    assert "unknown" not in results
