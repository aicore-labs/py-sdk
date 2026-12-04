"""An interactive host must get answers without closing stdin.

A buffered ``read`` on a pipe blocks until the chunk size is filled, so these
tests write one small frame, keep stdin open and require a timely answer.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

EXTENSION = """
from agentstudio_extension import serve

@serve.handler("echo")
def echo(ctx, params):
    return {"echoed": params}

serve.run()
"""


class Interactive:
    """A running extension process whose stdin stays open."""

    def __init__(self, script: str = EXTENSION) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC_ROOT)
        self.process = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self.lines: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.put(line)

    def send(self, frame: dict) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(frame) + "\n")
        self.process.stdin.flush()

    def response(self, call_id: int, timeout: float = 10.0) -> dict:
        while True:
            line = self.lines.get(timeout=timeout)
            message = json.loads(line)
            if message.get("id") == call_id:
                return message

    def close(self) -> None:
        assert self.process.stdin is not None
        try:
            self.send({"jsonrpc": "2.0", "method": "$/shutdown", "params": {}})
            self.process.wait(timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            self.process.kill()
            self.process.wait(timeout=10)


def test_request_is_answered_while_stdin_stays_open() -> None:
    client = Interactive()
    try:
        client.send({"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": 1}})
        client.send({"jsonrpc": "2.0", "id": 7, "method": "echo", "params": {"value": "hi"}})
        message = client.response(7)
        assert message["result"] == {"echoed": {"value": "hi"}}
    finally:
        client.close()


def test_unknown_method_reports_error_without_closing_the_link() -> None:
    client = Interactive()
    try:
        client.send({"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": 1}})
        client.send({"jsonrpc": "2.0", "id": 8, "method": "missing.method", "params": {}})
        message = client.response(8)
        assert message["error"]["code"] == -32601

        client.send({"jsonrpc": "2.0", "id": 9, "method": "echo", "params": {"value": "still alive"}})
        assert client.response(9)["result"] == {"echoed": {"value": "still alive"}}
    finally:
        client.close()


@pytest.mark.skipif(importlib.util.find_spec("numpy") is None, reason="needs numpy to exercise a native DLL load")
def test_native_import_in_handler_survives_an_open_stdin() -> None:
    script = """
import numpy
from agentstudio_extension import serve

@serve.handler("native")
def native(ctx, params):
    return {"shape": list(numpy.zeros((2, 3)).shape)}

serve.run()
"""
    client = Interactive(script)
    try:
        client.send({"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": 1}})
        client.send({"jsonrpc": "2.0", "id": 11, "method": "native", "params": {}})
        message = client.response(11, timeout=30.0)
        assert message["result"] == {"shape": [2, 3]}
    finally:
        client.close()
