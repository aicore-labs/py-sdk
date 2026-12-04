"""Context, environment and service announcement tests."""

from __future__ import annotations

import threading

import pytest

from agentstudio_extension.context import ENV_PREFIX, Context, ProcessEnv, SessionState


def make_context(call_id=1, method="quotes.get", state=None):
    frames = []

    def notify(frame):
        frames.append(frame)
        return True

    return Context(call_id, method, notify, state), frames


def test_env_reads_short_and_full_names_and_defaults_to_empty():
    env = ProcessEnv(
        {
            ENV_PREFIX + "ID": "com.example.stock",
            ENV_PREFIX + "ROOT": "C:/data/ext",
            ENV_PREFIX + "VERSION": "1.2.0",
            ENV_PREFIX + "TOKEN": "deadbeef",
        }
    )

    assert env["ID"] == "com.example.stock"
    assert env["token"] == "deadbeef"
    assert env[ENV_PREFIX + "VERSION"] == "1.2.0"
    assert env["DATA"] == "", "an unset optional variable reads as empty"
    assert set(env) == {"ID", "ROOT", "VERSION", "DATA", "TOKEN"}
    assert len(env) == 5


def test_env_rejects_names_outside_the_extension_prefix():
    env = ProcessEnv({})
    with pytest.raises(KeyError):
        _ = env["PATH"]


def test_wait_returns_false_on_timeout_and_true_after_cancel():
    ctx, _ = make_context()
    assert ctx.wait(0.01) is False

    ctx.cancelled.set()
    assert ctx.wait(0.01) is True
    assert isinstance(ctx.cancelled, threading.Event)


def test_progress_requires_a_request_id_and_clamps_percent():
    ctx, frames = make_context(call_id="s5")
    assert ctx.progress(50, "half way", "work") is True
    assert frames == [
        {"jsonrpc": "2.0", "method": "$/progress", "params": {"id": "s5", "percent": 50, "message": "half way", "stage": "work"}}
    ]

    assert ctx.progress(150) is True
    assert ctx.progress(-3.7) is True
    assert [frame["params"]["percent"] for frame in frames[1:]] == [100, 0]

    notification_ctx, notification_frames = make_context(call_id=None)
    assert notification_ctx.progress(10) is False
    assert notification_frames == []


def test_progress_rejects_a_non_numeric_percent():
    ctx, _ = make_context()
    with pytest.raises(ValueError):
        ctx.progress("half")


def test_report_service_announces_the_port_and_optional_path():
    ctx, frames = make_context()
    assert ctx.report_service(54321, "/quotes") is True
    assert ctx.report_service(54322) is True
    assert frames == [
        {"jsonrpc": "2.0", "method": "service.ready", "params": {"port": 54321, "path": "/quotes"}},
        {"jsonrpc": "2.0", "method": "service.ready", "params": {"port": 54322}},
    ]


@pytest.mark.parametrize("port", [0, 65536, -1, True, "54321", 1.5])
def test_report_service_rejects_invalid_ports(port):
    ctx, frames = make_context()
    with pytest.raises(ValueError):
        ctx.report_service(port)
    assert frames == []


def test_report_service_rejects_a_relative_path():
    ctx, frames = make_context()
    with pytest.raises(ValueError):
        ctx.report_service(8080, "quotes")
    assert frames == []


def test_notify_rejects_an_empty_method():
    ctx, frames = make_context()
    with pytest.raises(ValueError):
        ctx.notify("")
    assert ctx.notify("watch.changed", {"symbol": "600519"}) is True
    assert frames == [{"jsonrpc": "2.0", "method": "watch.changed", "params": {"symbol": "600519"}}]


def test_extension_and_host_are_snapshots_of_initialize_state():
    state = SessionState()
    ctx, _ = make_context(state=state)
    assert ctx.extension == {} and ctx.host == {}

    state.extension = {"id": "com.example", "version": "1.0.0"}
    state.host = {"name": "Agent Studio"}
    snapshot = ctx.extension
    snapshot["id"] = "mutated"

    assert ctx.extension["id"] == "com.example", "handlers must not mutate shared state"
    assert ctx.host == {"name": "Agent Studio"}
    assert ctx.method == "quotes.get"
    assert ctx.id == 1
