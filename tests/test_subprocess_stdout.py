"""Real subprocess tests: stdout protection, exit codes and stderr reporting.

These run ``sys.executable -c`` with ``PYTHONPATH`` pointing at ``src`` so the
stdout redirect (``os.dup`` + ``os.dup2``) is exercised on the real file
descriptors instead of an injected stream.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

NOISY_EXTENSION = textwrap.dedent(
    """
    import sys

    from agentstudio_extension import serve

    @serve.handler("noisy")
    def noisy(ctx, params):
        print("noise on stdout")
        sys.stdout.write("second noise line\\n")
        return {"echoed": params}

    serve.run()
    """
)

MISMATCH_EXTENSION = textwrap.dedent(
    """
    from agentstudio_extension import serve

    serve.run()
    """
)


def run_extension(script, frames, timeout=30):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_ROOT)
    lines = [frame if isinstance(frame, str) else json.dumps(frame) for frame in frames]
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return subprocess.run(
        [sys.executable, "-c", script],
        input=payload,
        capture_output=True,
        env=env,
        timeout=timeout,
    )


def parse_frames(stdout):
    lines = [line for line in stdout.decode("utf-8").split("\n") if line]
    return [json.loads(line) for line in lines]


def test_print_in_a_handler_does_not_corrupt_the_protocol_stream():
    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "noisy", "params": {"symbol": "600519"}},
        {"jsonrpc": "2.0", "method": "$/shutdown"},
    ]
    completed = run_extension(NOISY_EXTENSION, frames)

    assert completed.returncode == 0, completed.stderr.decode("utf-8", "replace")
    assert parse_frames(completed.stdout) == [{"jsonrpc": "2.0", "id": 1, "result": {"echoed": {"symbol": "600519"}}}]

    stderr = completed.stderr.decode("utf-8", "replace")
    assert "noise on stdout" in stderr
    assert "second noise line" in stderr


def test_shutdown_exits_zero_on_the_real_process():
    completed = run_extension(MISMATCH_EXTENSION, [{"jsonrpc": "2.0", "method": "$/shutdown"}])

    assert completed.returncode == 0
    assert completed.stdout == b""


def test_protocol_mismatch_exits_one_with_a_stderr_line_and_no_frames():
    frames = [{"jsonrpc": "2.0", "method": "initialize", "params": {"protocol": 7}}]
    completed = run_extension(MISMATCH_EXTENSION, frames)

    assert completed.returncode == 1
    assert completed.stdout == b""
    assert "unsupported protocol 7" in completed.stderr.decode("utf-8", "replace")


def test_fatal_oversized_frame_exits_non_zero():
    huge = json.dumps({"jsonrpc": "2.0", "id": 1, "result": "x" * (4 * 1024 * 1024)})
    completed = run_extension(MISMATCH_EXTENSION, [huge + "\n"], timeout=60)

    assert completed.returncode == 1
    assert completed.stdout == b""
    assert "fatal stream error" in completed.stderr.decode("utf-8", "replace")


def test_package_exports_the_documented_names():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_ROOT)
    code = "import agentstudio_extension as m; print(','.join(sorted(m.__all__)))"
    completed = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, timeout=30)

    assert completed.returncode == 0
    assert (
        completed.stdout.decode().strip()
        == "Context,LLMChatRequest,LLMChatResult,LLMLimits,LLMMessage,LLMModel,LLMModels,LLMUsage,ParamsT,ResultT,RpcError,Server,TypedHandler,TypedHandlerT,run,serve"
    )
