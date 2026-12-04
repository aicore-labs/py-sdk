"""Host request and LLM helper tests."""

from __future__ import annotations

import threading
import time

import pytest

from agentstudio_extension.errors import METHOD_NOT_FOUND, TIMEOUT, RpcError
from agentstudio_extension.host import HostClient
from agentstudio_extension.llm import LLMChatRequest, chat, models


class FakeWriter:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    def __call__(self, frame: dict) -> bool:
        self.frames.append(frame)
        return True


def wait_for(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition was not met before the timeout")
        time.sleep(0.002)


def test_request_returns_host_result() -> None:
    writer = FakeWriter()
    client = HostClient(writer)
    client.set_capabilities(["host/llm.models"])
    result: list = []
    thread = threading.Thread(target=lambda: result.append(client.request("host/llm.models", {})))
    thread.start()
    wait_for(lambda: bool(writer.frames))
    call_id = writer.frames[0]["id"]
    assert client.handle_response({"jsonrpc": "2.0", "id": call_id, "result": {"granted": True}})
    thread.join(1)
    assert result == [{"granted": True}]


def test_request_rejects_unadvertised_method() -> None:
    client = HostClient(FakeWriter())
    with pytest.raises(RpcError) as excinfo:
        client.request("host/llm.chat", {})
    assert excinfo.value.code == METHOD_NOT_FOUND


def test_request_error_response_becomes_rpc_error() -> None:
    writer = FakeWriter()
    client = HostClient(writer)
    client.set_capabilities(["host/llm.chat"])
    errors: list[RpcError] = []

    def run() -> None:
        try:
            client.request("host/llm.chat", {})
        except RpcError as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    wait_for(lambda: bool(writer.frames))
    client.handle_response(
        {
            "jsonrpc": "2.0",
            "id": writer.frames[0]["id"],
            "error": {"code": -32010, "message": "not granted", "data": {"reason": "llm_not_granted"}},
        }
    )
    thread.join(1)
    assert errors and errors[0].code == -32010
    assert errors[0].data == {"reason": "llm_not_granted"}


def test_request_timeout_sends_cancel() -> None:
    writer = FakeWriter()
    client = HostClient(writer)
    client.set_capabilities(["host/llm.chat"])
    with pytest.raises(RpcError) as excinfo:
        client.request("host/llm.chat", {}, timeout=0.01)
    assert excinfo.value.code == TIMEOUT
    assert any(frame.get("method") == "$/cancel" for frame in writer.frames)


class FakeClient:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.calls: list[tuple[str, object, object]] = []

    def request(self, method: str, params: object = None, timeout: object = None) -> object:
        self.calls.append((method, params, timeout))
        return self.payload


def test_llm_models_parses_metadata() -> None:
    client = FakeClient(
        {
            "granted": True,
            "default": "mdl-a",
            "models": [
                {
                    "id": "mdl-a",
                    "name": "A",
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "tags": ["chat"],
                    "health": "ready",
                }
            ],
            "limits": {"maxMessages": 64, "maxInputBytes": 1024, "maxOutputTokens": 4096, "timeoutMs": 120000},
        }
    )
    result = models(client)  # type: ignore[arg-type]
    assert result.granted and result.default == "mdl-a"
    assert result.models[0].model == "deepseek-chat"
    assert result.limits.max_output_tokens == 4096


def test_llm_chat_parses_usage_and_sends_options() -> None:
    client = FakeClient(
        {
            "model": "mdl-a",
            "message": {"role": "assistant", "content": "ok"},
            "finishReason": "stop",
            "usage": {"promptTokens": 1, "completionTokens": 2, "totalTokens": 3},
        }
    )
    request = LLMChatRequest(
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.2,
        max_output_tokens=128,
    )
    result = chat(client, request)  # type: ignore[arg-type]
    assert result.message.content == "ok"
    assert result.usage is not None and result.usage.total_tokens == 3
    assert client.calls[0][1] == {
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.2,
        "maxOutputTokens": 128,
    }
