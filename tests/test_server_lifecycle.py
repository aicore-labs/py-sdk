"""Lifecycle tests: initialize, protocol mismatch, shutdown, concurrency limits."""

from __future__ import annotations

import time

from agentstudio_extension import server as server_module
from agentstudio_extension.testing import canonical_handlers, run_session

INIT = {
    "jsonrpc": "2.0",
    "method": "initialize",
    "params": {
        "protocol": 1,
        "extension": {"id": "com.example.conformance", "version": "0.0.1"},
        "host": {"name": "Agent Studio"},
    },
}


def echo_frame(call_id, value):
    return {"jsonrpc": "2.0", "id": call_id, "method": "echo", "params": {"value": value}}


def test_second_initialize_updates_state_without_responding_or_re_initialising():
    seen = []
    second = dict(INIT, params=dict(INIT["params"], extension={"id": "com.example.conformance", "version": "0.0.2"}))
    result = run_session(canonical_handlers(), [INIT, second, echo_frame("i1", 1)], on_initialize=seen.append)

    assert seen == [INIT["params"]], "on_initialize must fire once per process generation"
    assert result.frames == [{"jsonrpc": "2.0", "id": "i1", "result": {"value": 1}}]
    assert result.exit_code == 0


def test_initialize_switches_extension_state_for_later_calls():
    captured = {}

    def inspect_ctx(ctx, params):
        captured.update(ctx.extension)
        captured["host"] = ctx.host
        return None

    result = run_session({"meta": inspect_ctx}, [INIT, {"jsonrpc": "2.0", "id": 1, "method": "meta"}])
    assert result.frames == [{"jsonrpc": "2.0", "id": 1, "result": None}]
    assert captured == {"id": "com.example.conformance", "version": "0.0.1", "host": {"name": "Agent Studio"}}


def test_protocol_mismatch_exits_one_and_reports_on_stderr_without_a_frame():
    mismatch = {"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": 2}}
    result = run_session(canonical_handlers(), [mismatch, echo_frame("x", 1)])

    assert result.frames == [], "a protocol mismatch must not answer the notification"
    assert result.exit_code == 1
    assert "unsupported protocol 2" in result.stderr


def test_boolean_protocol_is_a_mismatch_not_a_true_equals_one():
    mismatch = {"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": True}}
    result = run_session(canonical_handlers(), [mismatch])

    assert result.frames == []
    assert result.exit_code == 1


def test_initialize_without_params_exits_one():
    result = run_session(canonical_handlers(), [{"jsonrpc": "2.0", "method": "initialize"}])

    assert result.frames == []
    assert result.exit_code == 1
    assert "initialize" in result.stderr


def test_shutdown_exits_zero_without_emitting_any_frame():
    reasons = []
    result = run_session(canonical_handlers(), [{"jsonrpc": "2.0", "method": "$/shutdown"}], on_shutdown=reasons.append)

    assert result.frames == []
    assert result.exit_code == 0
    assert reasons == ["$/shutdown"]


def test_eof_without_shutdown_also_exits_zero():
    result = run_session(canonical_handlers(), [echo_frame(1, "hi")], on_shutdown=lambda reason: None)

    assert result.exit_code == 0
    assert len(result.frames) == 1


def test_concurrency_saturation_answers_resource_limit():
    frames = [
        {"jsonrpc": "2.0", "id": "a", "method": "slow", "params": {}},
        echo_frame("b", 1),
        {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": "a"}},
    ]
    result = run_session(canonical_handlers(), frames, max_concurrent=1)

    assert result.frames == [
        {"jsonrpc": "2.0", "id": "b", "error": {"code": -32004, "message": "resource limit"}},
        {"jsonrpc": "2.0", "id": "a", "error": {"code": -32002, "message": "cancelled"}},
    ]
    assert result.exit_code == 0


def test_concurrent_calls_up_to_the_limit_all_run():
    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "echo", "params": {"n": 1}},
        {"jsonrpc": "2.0", "id": 2, "method": "echo", "params": {"n": 2}},
    ]
    result = run_session(canonical_handlers(), frames, max_concurrent=2)

    assert result.frames == [
        {"jsonrpc": "2.0", "id": 1, "result": {"n": 1}},
        {"jsonrpc": "2.0", "id": 2, "result": {"n": 2}},
    ]


def test_shutdown_cancels_calls_still_running_after_the_grace_period(monkeypatch):
    monkeypatch.setattr(server_module, "SHUTDOWN_GRACE_SECONDS", 0.05)
    frames = [
        {"jsonrpc": "2.0", "id": "a", "method": "slow", "params": {}},
        {"jsonrpc": "2.0", "method": "$/shutdown"},
    ]
    started = time.monotonic()
    result = run_session(canonical_handlers(), frames)
    elapsed = time.monotonic() - started

    assert elapsed < 3.0, "shutdown must not wait for a handler that never returns"
    assert result.exit_code == 0
    assert result.frames == [{"jsonrpc": "2.0", "id": "a", "error": {"code": -32002, "message": "cancelled"}}]
    assert "grace period" in result.stderr


def test_session_never_emits_requests_towards_the_host():
    frames = [
        INIT,
        {"jsonrpc": "2.0", "id": "p", "method": "progress", "params": {}},
        echo_frame("e", 1),
    ]
    result = run_session(canonical_handlers(), frames)

    assert len(result.frames) == 3
    for frame in result.frames:
        if "method" in frame:
            assert "id" not in frame, f"only notifications may carry a method: {frame}"
        else:
            assert "result" in frame or "error" in frame
