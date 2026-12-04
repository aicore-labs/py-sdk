"""Dispatch tests: rejections, cancellation, handler failures and limits."""

from __future__ import annotations

import threading

import pytest

from agentstudio_extension import RpcError, Server
from agentstudio_extension.errors import business
from agentstudio_extension.testing import canonical_handlers, run_session


def echo_frame(call_id, value):
    return {"jsonrpc": "2.0", "id": call_id, "method": "echo", "params": {"value": value}}


def test_unknown_method_answers_method_not_found_with_the_request_id():
    result = run_session(canonical_handlers(), [{"jsonrpc": "2.0", "id": "s2", "method": "missing.method", "params": {}}])

    assert result.frames == [
        {"jsonrpc": "2.0", "id": "s2", "error": {"code": -32601, "message": "method not found or unauthorized"}}
    ]


def test_cancel_unknown_id_is_a_no_op():
    frames = [
        {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": "never-issued"}},
        echo_frame("s7", 1),
    ]
    result = run_session(canonical_handlers(), frames)

    assert result.frames == [{"jsonrpc": "2.0", "id": "s7", "result": {"value": 1}}]
    assert result.stderr == ""


def test_cancel_sets_the_handler_event_answers_cancelled_and_drops_the_late_result():
    observed = threading.Event()

    def slow(ctx, params):
        ctx.wait()
        observed.set()
        return {"late": True}

    frames = [
        {"jsonrpc": "2.0", "id": "s1", "method": "slow", "params": {}},
        {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": "s1"}},
    ]
    result = run_session({"slow": slow}, frames)

    assert observed.wait(2.0), "the handler must see its cancellation event"
    assert result.frames == [{"jsonrpc": "2.0", "id": "s1", "error": {"code": -32002, "message": "cancelled"}}]


def test_cancel_accepts_a_stringified_numeric_id():
    frames = [
        {"jsonrpc": "2.0", "id": 7, "method": "slow", "params": {}},
        {"jsonrpc": "2.0", "method": "$/cancel", "params": {"id": "7"}},
    ]
    result = run_session(canonical_handlers(), frames)

    assert result.frames == [{"jsonrpc": "2.0", "id": 7, "error": {"code": -32002, "message": "cancelled"}}]


def test_malformed_json_frame_is_a_parse_error_and_the_next_frame_still_runs():
    frames = ['{"jsonrpc":"2.0","id":6,"method":\n', echo_frame(7, "ok")]
    result = run_session(canonical_handlers(), frames)

    assert result.frames == [
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
        {"jsonrpc": "2.0", "id": 7, "result": {"value": "ok"}},
    ]


def test_non_object_and_scalar_frames_are_invalid_requests():
    result = run_session(canonical_handlers(), ["[1,2,3]\n", '"echo"\n'])

    assert result.frames == [
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}},
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}},
    ]


def test_frame_without_jsonrpc_is_answered_on_its_own_id():
    result = run_session(canonical_handlers(), [{"id": 8, "method": "echo", "params": {}}])

    assert result.frames == [{"jsonrpc": "2.0", "id": 8, "error": {"code": -32600, "message": "invalid request"}}]


def test_oversized_frame_is_fatal_and_reported_on_stderr():
    result = run_session(canonical_handlers(), [echo_frame(1, "x" * 200)], max_frame_bytes=64)

    assert result.frames == []
    assert result.exit_code == 1
    assert "resource limit" in result.stderr


def test_handler_exception_becomes_internal_error_with_a_traceback_on_stderr():
    def boom(ctx, params):
        raise RuntimeError("kaboom")

    result = run_session({"boom": boom}, [{"jsonrpc": "2.0", "id": 1, "method": "boom"}])

    assert result.frames == [{"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "internal error"}}]
    assert "kaboom" in result.stderr


def test_handler_returning_none_yields_a_null_result():
    result = run_session({"noop": lambda ctx, params: None}, [{"jsonrpc": "2.0", "id": 1, "method": "noop"}])

    assert result.frames == [{"jsonrpc": "2.0", "id": 1, "result": None}]


def test_non_object_params_reach_the_handler_untouched():
    seen = {}

    def raw(ctx, params):
        seen["params"] = params
        return {"echo": params}

    result = run_session({"raw": raw}, [{"jsonrpc": "2.0", "id": 1, "method": "raw", "params": 5}])

    assert seen["params"] == 5
    assert result.frames == [{"jsonrpc": "2.0", "id": 1, "result": {"echo": 5}}]


def test_unserialisable_result_becomes_internal_error():
    result = run_session({"bad": lambda ctx, params: object()}, [{"jsonrpc": "2.0", "id": 1, "method": "bad"}])

    assert result.frames == [{"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "internal error"}}]


def test_business_error_keeps_code_and_data():
    def quota(ctx, params):
        raise business(-32011, "quota exceeded", {"limit": 10})

    result = run_session({"quota": quota}, [{"jsonrpc": "2.0", "id": 1, "method": "quota"}])

    assert result.frames == [
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32011, "message": "quota exceeded", "data": {"limit": 10}}}
    ]


@pytest.mark.parametrize("name", ["initialize", "$/cancel", "$/progress", "$/shutdown", "$/custom", "host/storage.get", ""])
def test_reserved_and_empty_handler_names_are_rejected(name):
    server = Server()
    with pytest.raises(ValueError):
        server.add_handler(name, lambda ctx, params: None)


def test_non_callable_handler_is_rejected():
    with pytest.raises(TypeError):
        Server().add_handler("ok.name", "not callable")


def test_rpc_error_requires_a_negative_code():
    with pytest.raises(ValueError):
        RpcError(0)
    with pytest.raises(ValueError):
        RpcError(True)


def test_business_helper_rejects_protocol_and_reserved_codes():
    with pytest.raises(ValueError):
        business(-32603, "not business")
    with pytest.raises(ValueError):
        business(-32005, "ui not open")


def test_unknown_notification_is_ignored_and_does_not_stop_the_session():
    frames = [
        {"jsonrpc": "2.0", "method": "watch.changed", "params": {"symbol": "600519"}},
        echo_frame("n1", 2),
    ]
    result = run_session(canonical_handlers(), frames)

    assert result.frames == [{"jsonrpc": "2.0", "id": "n1", "result": {"value": 2}}]
    assert "watch.changed" in result.stderr
