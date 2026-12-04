"""Typed handlers: the decorator adds types only, dispatch stays identical."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import TypedDict, cast

import pytest

import agentstudio_extension
from agentstudio_extension import Context, RpcError, serve
from agentstudio_extension.server import Serve
from agentstudio_extension.testing import run_session

SDK_ROOT = Path(__file__).resolve().parents[1]
TYPED_FIXTURE = SDK_ROOT / "tests" / "typing" / "fixtures_typed.py"


class EchoParams(TypedDict):
    value: str


class EchoResult(TypedDict):
    value: str
    length: int


def echo_typed(ctx: Context, params: EchoParams) -> EchoResult:
    """A precisely annotated handler; the decorator must leave it untouched."""

    if not isinstance(params, dict) or not isinstance(params.get("value"), str):
        raise RpcError(-32602, "echo.value must be a string")
    value = cast(str, params["value"])
    return {"value": value, "length": len(value)}


@pytest.fixture()
def typed_server() -> Serve:
    return Serve()


def echo_frame(call_id, params):
    return {"jsonrpc": "2.0", "id": call_id, "method": "echo.typed", "params": params}


def test_typing_symbols_are_exported():
    for name in ("ParamsT", "ResultT", "TypedHandler", "TypedHandlerT"):
        assert name in agentstudio_extension.__all__, f"{name} missing from __all__"
        assert getattr(agentstudio_extension, name) is not None


def test_decorating_a_typed_handler_returns_the_same_function_and_dispatches(typed_server):
    decorated = typed_server.handler("echo.typed")(echo_typed)

    assert decorated is echo_typed, "the decorator must not wrap the handler"

    result = run_session({"echo.typed": decorated}, [echo_frame(1, {"value": "héllo"})])

    assert result.frames == [{"jsonrpc": "2.0", "id": 1, "result": {"value": "héllo", "length": 5}}]
    assert result.exit_code == 0


def test_typed_handler_that_raises_still_maps_to_internal_error(typed_server):
    def boom(ctx: Context, params: EchoParams) -> EchoResult:
        raise RuntimeError("typed kaboom")

    decorated = typed_server.handler("echo.typed")(boom)
    result = run_session({"echo.typed": decorated}, [echo_frame(2, {"value": "x"})])

    assert result.frames == [{"jsonrpc": "2.0", "id": 2, "error": {"code": -32603, "message": "internal error"}}]
    assert "typed kaboom" in result.stderr


def test_typed_handler_rejects_wrong_runtime_params_with_invalid_params():
    result = run_session({"echo.typed": echo_typed}, [echo_frame(3, {"value": 42})])

    assert result.frames == [
        {"jsonrpc": "2.0", "id": 3, "error": {"code": -32602, "message": "echo.value must be a string"}}
    ]


@pytest.mark.parametrize("name", ["initialize", "$/cancel", "$/shutdown", "host/storage.get", ""])
def test_serve_handler_still_rejects_reserved_methods(name):
    with pytest.raises(ValueError):
        serve.handler(name)(echo_typed)


@pytest.mark.skipif(
    importlib.util.find_spec("mypy") is None,
    reason="mypy is not installed; run `python -m pip install mypy` to check tests/typing",
)
def test_mypy_accepts_the_typed_fixture():
    completed = subprocess.run(
        [sys.executable, "-m", "mypy", str(TYPED_FIXTURE)],
        cwd=str(SDK_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
