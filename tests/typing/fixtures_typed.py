"""mypy/pyright fixture for typed handlers; deliberately not collected by pytest.

This module is never imported at test time (no ``test_`` prefix). ``mypy`` checks
it through ``[tool.mypy] files`` in ``pyproject.toml`` and through
``tests/test_typing.py``; the ``# type: ignore`` comments must stay *used*, which
is what proves the decorator preserved the precise handler signature.
"""

from __future__ import annotations

from typing import Callable, TypedDict

from agentstudio_extension import Context, ParamsT, ResultT, TypedHandler, serve


class EchoParams(TypedDict):
    value: str


class EchoResult(TypedDict):
    value: str
    length: int


@serve.handler("echo")
def echo(ctx: Context, params: EchoParams) -> EchoResult:
    return {"value": params["value"], "length": len(params["value"])}


# The decorated name keeps the exact function type, params and result included.
kept_signature: Callable[[Context, EchoParams], EchoResult] = echo

ctx = Context(1, "echo", lambda frame: None)
ok: EchoResult = echo(ctx, EchoParams(value="hi"))

# A wrong param type stays an error: ``# type: ignore[arg-type]`` is required,
# so an unused-ignore failure would mean the decorator widened params to ``Any``.
echo(ctx, 5)  # type: ignore[arg-type]

# A wrong result assignment stays an error for the same reason.
wrong_result: Callable[[Context, EchoParams], int] = echo  # type: ignore[assignment]


def typed_identity(handler: TypedHandler[ParamsT, ResultT]) -> TypedHandler[ParamsT, ResultT]:
    """The exported alias accepts a precisely annotated handler."""

    return handler


pinned: TypedHandler[EchoParams, EchoResult] = typed_identity(echo)
