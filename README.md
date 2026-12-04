# agentstudio-extension (Python)

Zero-dependency Python SDK for an Agent Studio **extension process** speaking
[as-ext v1](protocol/as-ext-v1.md) over stdio NDJSON. Python 3.10+.

The process answers host requests and may call the small host allow-list advertised
in `initialize.params.capabilities.hostRequests` (V1: `host/llm.models`,
`host/llm.chat`). It keeps `stdout` for protocol frames only.

## Install

```bash
pip install -e .          # or: pip install agentstudio-extension
```

Without installing, put `src` on `PYTHONPATH`.

## Quick start

```python
from agentstudio_extension import serve

@serve.handler("quotes.snapshot")
def snapshot(ctx, params):
    if not isinstance(params, dict):          # params are passed through untouched
        raise ValueError("params must be an object")
    ctx.progress(40, "fetching", stage="http")
    return {"symbol": params.get("symbol"), "price": 1680.5}

@serve.handler("watch.add")
def watch_add(ctx, params):
    ctx.notify("watch.changed", {"symbol": params["symbol"]})   # bridge event
    return {"ok": True}

if __name__ == "__main__":
    serve.run()
```

Handler names must match `process.bridge.methods`. Reserved names (`initialize`,
`$/cancel`, `$/progress`, `$/shutdown`, `service.ready`, anything starting with
`$/` or `host/`) raise `ValueError` at registration.

A handler returns any JSON-serialisable value, or raises `RpcError`:

```python
from agentstudio_extension import RpcError
from agentstudio_extension.errors import business

raise RpcError(-32602, "invalid params")            # protocol code
raise business(-32011, "quota exceeded", {"limit": 10})   # -32010 and below
```

## Typed handlers

`agentstudio-ext types . --lang python --out _types.py` generates `TypedDict`
params/results from the manifest (`protocol/typed-sdk.md` §7). Import them
and annotate the handler: `@serve.handler` returns the decorated function with its
own signature, so mypy and pyright keep seeing the precise types instead of `Any`.

```python
from agentstudio_extension import Context, RpcError, serve
from _types import EchoParams, EchoResult      # generated, one TypedDict per type

@serve.handler("echo")
def echo(ctx: Context, params: EchoParams) -> EchoResult:
    if not isinstance(params.get("value"), str):
        raise RpcError(-32602, "invalid params")
    return {"value": params["value"]}
```

- `ParamsT`, `ResultT` and `TypedHandler[ParamsT, ResultT]` are exported for your
  own generic wrappers; the generated `TypedDict`s plug straight into them.
- `Server.add_handler(name, handler)` keeps its plain `Handler` signature: it
  returns `None`, so it cannot hand the precise type back. Only the decorator
  (which returns the function) preserves it.
- No runtime validation: the SDK casts, it never checks. Validate untrusted
  params inside the handler (`isinstance`, pydantic, ...).
- `async def` handlers type-check but the dispatcher is synchronous: the coroutine
  is never awaited and cannot be serialised, so the call answers `-32603`.

`python -m mypy` checks `src` plus `tests/typing` under the `[tool.mypy]` settings
in `pyproject.toml`.

## `print` and stdout

`stdout` carries protocol frames. A stray `print` corrupts the stream, so
`serve.run()` and `Server.run()` move fd 1 out of the way before serving:

1. `os.dup(1)` keeps the real stdout as the protocol stream;
2. `os.dup2(2, 1)` points fd 1 at stderr, so `print()` and `sys.stdout` end up
   on stderr.

Log freely; never write to the protocol stream yourself. Injection of
`stdin`/`stdout` (see the test harness) skips the redirect.

## Lifecycle

| Frame | Behaviour |
| --- | --- |
| `initialize` (notification) | stores `extension`/`host` state, calls `on_initialize(params)` once, never answers. A second `initialize` updates state without re-running the hook. |
| `initialize` with `protocol != 1` | one stderr line, `exit_fn(1)`, no frame |
| `$/cancel` | sets `ctx.cancelled` **and** answers `-32002` for that id; a later result is dropped |
| `$/shutdown` | stops accepting, waits up to 5 s for in-flight calls, `exit_fn(0)` |
| EOF | behaves like `$/shutdown` |
| frame > `max_frame_bytes` | fatal `-32004`: nothing is emitted, exit code 1 |

The default `exit_fn` flushes the streams and calls `os._exit`, so a handler
stuck past the grace period cannot keep the process alive. Pass `exit_fn` (or use
the test harness) to observe the code instead of exiting.

## Context

| Member | Meaning |
| --- | --- |
| `ctx.id` / `ctx.method` | request id and bridge method |
| `ctx.cancelled` | `threading.Event` set by `$/cancel` |
| `ctx.wait(timeout=None)` | block until cancelled; `True` when it was |
| `ctx.progress(percent, message=None, stage=None)` | `$/progress` for this id, percent clamped to 0..100 |
| `ctx.report_service(port, path=None)` | `service.ready`; port 1..65535, path must start with `/` |
| `ctx.notify(method, params=None)` | any bridge-event notification |
| `ctx.extension` / `ctx.host` | snapshots from `initialize` |
| `ctx.env` | `AGENT_STUDIO_EXTENSION_*` values |

## Threading and cancellation

Handlers run on a bounded pool (`max_concurrent`, default 4). When every slot is
busy a new request is answered immediately with `-32004` instead of queueing, so
the host's timeout stays meaningful. Handlers may block; make them cooperative:

```python
@serve.handler("archive.build")
def build(ctx, params):
    for index in range(100):
        if ctx.wait(0):                 # zero timeout: poll, never block
            raise RpcError(-32002)      # optional, the SDK already answered
        work(index)
        ctx.progress(index + 1)
    return {"ok": True}
```

Writes are serialised by a lock: frames never interleave, and `$/progress`
always precedes the result of the same call.

## Environment variables

| Variable | Meaning |
| --- | --- |
| `AGENT_STUDIO_EXTENSION_ID` | extension id |
| `AGENT_STUDIO_EXTENSION_ROOT` | absolute package directory of the active version |
| `AGENT_STUDIO_EXTENSION_VERSION` | active version |
| `AGENT_STUDIO_EXTENSION_DATA` | per-extension data directory (may be unset) |
| `AGENT_STUDIO_EXTENSION_TOKEN` | per-launch loopback service token; never log it or put it in a URL |

Read them through `ctx.env["TOKEN"]` (short name) or the full variable name; an
unset variable reads as `""`.

## Local service

```python
@serve.handler("service.start")
def start(ctx, params):
    ctx.report_service(54321, "/quotes")     # host builds http://127.0.0.1:54321/quotes
    return {"ok": True}
```

The host never trusts a process-supplied host. Authenticate loopback requests
with `AGENT_STUDIO_EXTENSION_TOKEN`.

## Testing your handlers in-process

```python
from agentstudio_extension.testing import run_session

result = run_session(
    {"quotes.snapshot": snapshot},
    [
        {"jsonrpc": "2.0", "id": 1, "method": "quotes.snapshot", "params": {"symbol": "600519"}},
        {"jsonrpc": "2.0", "method": "$/shutdown"},
    ],
)
assert result.frames == [{"jsonrpc": "2.0", "id": 1, "result": {"symbol": "600519", "price": 1680.5}}]
assert result.exit_code == 0
```

`run_session` drives a real `Server` over in-memory pipes, so framing, dispatch,
cancellation and shutdown are exercised. `canonical_handlers()` provides the
`echo`/`fail`/`slow`/`progress` fixed points used by the protocol conformance
vectors.

## Limits and errors

`frameBytes` is 4 MiB (`max_frame_bytes`). Error codes and texts come from
`protocol/methods.json`; do not reuse `-32001 .. -32005` for business
failures.

## Layout

```
src/agentstudio_extension/
  server.py     stdio loop, lifecycle, stdout protection, serve/run
  rpc.py        pending map, worker pool, $/cancel
  framing.py    NDJSON reader/writer and frame classification
  context.py    Context, ProcessEnv, session state
  errors.py     canonical codes, RpcError, business()
  typing_support.py  ParamsT/ResultT/TypedHandler, typed decorator overload
  testing.py    run_session harness and canonical handlers
```

## Tests

```bash
python -m pytest -q
```

The suite runs `protocol/conformance/frames.json` and `semantics.json` plus
negative cases (bad frames, oversize, unknown method, cancel, duplicate
initialize, protocol mismatch, stdout pollution in a real subprocess).

`tests/test_typing.py` adds the typed-handler cases (dispatch, `-32603`, reserved
names) and, when `mypy` is installed, type-checks `tests/typing/fixtures_typed.py`
in a subprocess. That fixture is not collected by pytest: it keeps
`# type: ignore` comments that only stay valid while the decorator preserves the
precise handler signature.
