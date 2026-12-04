"""Server-level notifications: bridge events and service.ready."""

from __future__ import annotations

import io
import json
import os
import threading

import pytest

from agentstudio_extension.server import Server
from agentstudio_extension.testing import decode_frames


def _start_server():
    read_fd, write_fd = os.pipe()
    stdout = io.BytesIO()
    stderr = io.StringIO()
    ready = threading.Event()
    exits = []

    server = Server(
        {},
        on_initialize=lambda _info: ready.set(),
        # 无缓冲：BufferedReader.read(64KiB) 会等待整块或 EOF，管道下会卡住。
        stdin=os.fdopen(read_fd, "rb", buffering=0),
        stdout=stdout,
        stderr=stderr,
        exit_fn=exits.append,
    )
    worker = threading.Thread(target=server.run, name="as-ext-notify", daemon=True)
    worker.start()
    os.write(
        write_fd,
        json.dumps(
            {"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": 1}}
        ).encode("utf-8")
        + b"\n",
    )
    assert ready.wait(2), "server did not reach initialize"
    return server, worker, write_fd, stdout, exits


def test_server_notify_and_report_service():
    server, worker, write_fd, stdout, exits = _start_server()
    try:
        assert server.notify("watch.changed", {"symbol": "600519"}) is True
        assert server.report_service(54321, "/quotes") is True
    finally:
        os.write(write_fd, b'{"jsonrpc":"2.0","method":"$/shutdown"}\n')
        worker.join(5)
        os.close(write_fd)

    frames = decode_frames(stdout.getvalue())
    assert frames == [
        {"jsonrpc": "2.0", "method": "watch.changed", "params": {"symbol": "600519"}},
        {"jsonrpc": "2.0", "method": "service.ready", "params": {"port": 54321, "path": "/quotes"}},
    ]
    assert exits == [0]
    assert not worker.is_alive()


def test_server_report_service_rejects_invalid_endpoints():
    server, worker, write_fd, _stdout, _exits = _start_server()
    try:
        with pytest.raises(ValueError):
            server.report_service(0)
        with pytest.raises(ValueError):
            server.report_service(70000)
        with pytest.raises(ValueError):
            server.report_service(3210, "quotes")
        with pytest.raises(ValueError):
            server.notify("")
    finally:
        os.write(write_fd, b'{"jsonrpc":"2.0","method":"$/shutdown"}\n')
        worker.join(5)
        os.close(write_fd)
