# as-ext protocol v1

Status: frozen; additive revisions stay on protocol `1`. Protocol number: `1`.
The current additive revision adds `host/llm.*` and the opt-in process→host request
channel advertised by `initialize.params.capabilities.hostRequests`.

This document is the executable contract between the Agent Studio host, extension
UIs and extension processes. Machine-readable names, error codes and limits live in
[`methods.json`](./methods.json); that file is the single source of truth and
conformance vectors live in [`conformance/`](./conformance/). When this document and
`methods.json` disagree, `methods.json` wins for names, and a bug must be filed to fix
one of them.

All links use JSON-RPC 2.0 objects. Batch arrays are not supported on any link.

## 1. Transports

| Link | Transport | Frame format |
| --- | --- | --- |
| UI ↔ host | `MessagePort` obtained during the handshake | one JSON-RPC object per `postMessage` |
| host ↔ process | process `stdin` / `stdout` | NDJSON: one JSON-RPC object per line |
| UI ↔ local service | WebSocket / MJPEG / WebRTC | outside this contract |

Rules:

- Process `stdout` carries **protocol frames only**. A single stray `print`/
  `console.log` corrupts the stream. All logs, traces and warnings go to `stderr`.
- Process `stdin` is written by the host only; the process must not expect anything
  else on it.
- The UI never talks to the process directly. UI → host → process is the only path,
  and only for methods listed in `process.bridge.methods`.
- Frames are separated by `\n` on stdio. An empty line is ignored, not an error.
- A reader must buffer partial lines until the newline arrives, and must dispatch a
  trailing frame that is terminated by EOF instead of a newline.

## 2. UI handshake

The UI is loaded in an iframe (or the extension window route) by the host. The
handshake is strictly ordered; the host refuses anything out of order.

1. UI generates a fresh, unpredictable `nonce` (≥16 bytes, hex or base64url) for this
   page load.
2. UI posts to its parent window:
   `{"jsonrpc":"2.0","method":"ext/hello","params":{"protocol":1,"nonce":"<nonce>"}}`.
3. Host validates all of the following before answering; on any failure the message
   is ignored and the UI eventually hits its own handshake timeout:
   - `event.source` is the `contentWindow` of the iframe the host created for this
     instance (never a global "any message" listener);
   - `event.origin` is the origin the host itself assigned to the instance: the
     loopback static origin for `bundled`, the declared URL origin for `remote`, the
     process service origin for `served`, or `null` for `srcdoc` sandboxed
     `bundled/load=inline`;
   - `protocol` equals `1`, otherwise the host logs and closes the instance;
   - `nonce` is non-empty and does not collide with an already-completed handshake of
     the same instance.
4. Host replies to that exact window and origin with
   `{"jsonrpc":"2.0","method":"host/init","params":{"protocol":1,"nonce":"<nonce>","context":<InitContext>,"port":<MessagePort?>}}`,
   transferring the port. `MessagePort` is not JSON-serializable: the `port` entry above
   is only a rendering of the message that carries the transfer list, and the live port
   is delivered outside `context`. The echoed `nonce` lets the UI drop replies that do
   not belong to the load it started.
5. UI sends the notification `ext/ready` **on the port** once its own JSON-RPC client
   is installed. Only after `ext/ready` may the host send `ui/tool.call` or `host/theme`.
6. Host may push the notification `host/theme` on the port at any time after
   `ext/ready`, e.g.
   `{"theme":"dark","locale":"zh-CN","tokens":{"--color-background-primary":"#121314"}}`.
   UI must apply it without a reload. `tokens` is optional and additive; a UI that
   does not understand it keeps working with `theme` alone.

If a required port is missing from `host/init`, the UI must fall back to
`window.parent.postMessage` for subsequent frames and must still send `ext/ready`.

An `ext/hello` whose `protocol` is not `1` is a fatal mismatch: the host keeps the UI
isolated (no capabilities) and surfaces a version error.

### 2.1 Host theme tokens

`host/theme.params.tokens` is a flat map of CSS custom property names to CSS values.
The host sends the complete set on every theme change, so a UI may re-apply the whole
map. Names must start with `--`, and values must be non-empty strings; receivers drop
malformed entries instead of failing the update. `@aicore-labs/ui-sdk` writes
the map to `document.documentElement.style` and mirrors `theme` on
`<html data-theme="…">`.

| Token | Meaning |
| --- | --- |
| `--color-background-primary` | canvas / page background |
| `--color-background-secondary` | panel / card background |
| `--color-background-elevated` | popover, overlay background |
| `--color-background-hover` | hover wash for interactive rows |
| `--color-text-primary` | primary text |
| `--color-text-secondary` | muted text |
| `--color-text-subtle` | weakest text (hints, metadata) |
| `--color-border-primary` | default border |
| `--color-border-strong` | hover / focus border |
| `--color-accent-primary` | accent and primary action |
| `--color-accent-contrast` | text on the accent color |
| `--color-status-success` | success state |
| `--color-status-warning` | warning state |
| `--color-status-danger` | error state |
| `--font-sans` | UI font stack |
| `--font-mono` | monospace font stack |
| `--border-radius-md` | control radius |
| `--border-radius-lg` | panel radius |

The token names and semantics are part of the host contract; extensions must always
provide a CSS fallback for every token they consume.

## 3. `host/init.context`

`context` matches the Go type `uibridge.InitContext` exactly:

```json
{
  "extension": { "id": "com.example.stock", "version": "1.2.0" },
  "host": { "version": "0.6.0", "locale": "zh-CN", "theme": "dark" },
  "window": { "mode": "embedded", "instanceId": "main:view-1" },
  "service": { "url": "ws://127.0.0.1:54321/quotes", "token": "…" },
  "settings": { "REFRESH_MS": 500 }
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `extension.id` | string | extension id from the manifest |
| `extension.version` | string | active version |
| `host.version` | string | host version |
| `host.locale` | string | BCP-47-ish locale used by the host |
| `host.theme` | string | `dark` / `light` at handshake time |
| `window.mode` | string | `embedded` or `window` |
| `window.instanceId` | string | unique per UI instance, used to correlate calls |
| `service` | object, optional | only when a local service reported `service.ready` |
| `service.url` | string | loopback URL including the service path |
| `service.token` | string | per-launch token, also in `AGENT_STUDIO_EXTENSION_TOKEN` |
| `settings` | object, optional | non-secret setting values only |

Secrets never reach the UI: `settings[].type = "secret"` values are injected into the
process environment only and are absent from `context.settings`. The service token is
the only credential a UI receives, and it is scoped to that launch's loopback service.

## 4. UI → host capabilities (`host/*`)

A UI request is a normal JSON-RPC request on the port:

```json
{"jsonrpc":"2.0","id":7,"method":"host/storage.get","params":{"key":"watchlist"}}
```

The host authorizes every `host/*` call against the installed manifest using exactly
the rules implemented by `uibridge.AuthorizeHostMethod`:

| Method | Allowed when |
| --- | --- |
| `host/storage.get` | `permissions.storage == "host"` |
| `host/storage.set` | `permissions.storage == "host"` |
| `host/storage.delete` | `permissions.storage == "host"` |
| `host/openExternal` | `permissions.openExternal == true` |
| `host/notifications.show` | `permissions.notifications == true` |
| `host/window.popout` | `ui.allowPopout != false` (absent means allowed) |
| `host/window.dock` | always allowed |
| `host/settings.get` | always allowed |
| `host/window.state.get` | always allowed |
| `host/window.state.set` | always allowed |
| `host/llm.models` | `permissions.llm == true` (plus a host grant) |
| `host/llm.chat` | `permissions.llm == true` (plus a host grant) |

Camera and other device capabilities are **not** part of the `host/*` namespace. They are
delegated by the host through the iframe `allow` attribute, driven by
`permissions.camera` (see `host-api.md` §4.1): declaring the permission lets the UI call
`navigator.mediaDevices.getUserMedia`; the window keeps the platform default policy, so
the OS or WebView still prompts the user. A UI that does not declare the permission is
denied by Permissions Policy even if the user granted the OS permission.

Rules that fall out of the table:

- Any other `host/*` method, and any method that does not start with `host/`, is not a
  host capability. Unknown or unauthorized `host/*` calls fail with `-32601`; the host
  does not reveal whether the method exists.
- `permissions.storage` defaults to `process` when a process is declared and to `host`
  otherwise, so storage calls are only reachable for pure-UI extensions unless the
  manifest opts in explicitly.
- `ui.allowPopout` is tri-state: absent or `true` allows `host/window.popout`, `false`
  denies it.
- `host/settings.get`, `host/window.state.get` and `host/window.state.set` carry no
  permission. They only expose the instance's own settings/window state and never
  other extensions' data.
- `permissions.llm` only declares the capability. The host must separately grant a
  concrete model list to the extension; granting is a host-side user action, not a
  manifest field. API keys never leave the host.

Method payloads use plain objects; the host validates them and answers `-32602` for
missing or mistyped fields.

### 4.1 AI models (`host/llm.*`)

V1 exposes two non-streaming methods. They are available only when the manifest
declares `permissions.llm: true` **and** the host has granted at least one model to
that extension. The extension can only see granted models.

`host/llm.models` takes `{}` and answers:

```json
{
  "granted": true,
  "default": "mdl-a",
  "models": [
    {
      "id": "mdl-a",
      "name": "DeepSeek Chat",
      "provider": "deepseek",
      "model": "deepseek-chat",
      "contextWindow": 64000,
      "tags": ["chat"],
      "health": "ready"
    }
  ],
  "limits": {
    "maxMessages": 64,
    "maxInputBytes": 262144,
    "maxOutputTokens": 4096,
    "timeoutMs": 120000
  }
}
```

`host/llm.chat` accepts:

```json
{
  "model": "mdl-a",
  "messages": [
    {"role": "system", "content": "..."},
    {"role": "user", "content": "..."}
  ],
  "temperature": 0.2,
  "maxOutputTokens": 800
}
```

- `model` is optional; omitted means the granted default model.
- Only `system`, `user` and `assistant` text messages are accepted.
- The host clamps `maxOutputTokens` to the advertised limit.
- The response is `{model, message:{role:"assistant",content}, finishReason?, usage?}`.
- Business failures use `-32010` and below with a stable `error.data.reason`:
  `llm_not_granted`, `llm_not_configured`, `llm_model_forbidden`,
  `llm_model_unavailable`, `llm_upstream_error`, `llm_invalid_response`.
- Streaming, tool calls and embeddings are not part of v1.

## 5. Host → UI tool calls

`ui/tool.call` is a host→UI **request**; it is not part of the `host/*` namespace and
must not be treated as a capability the UI may call.

```json
{"jsonrpc":"2.0","id":"call-42","method":"ui/tool.call",
 "params":{"callId":"call-42","tool":"chart.select","method":"chart.select","args":{"symbol":"600519"}}}
```

| Param | Type | Meaning |
| --- | --- | --- |
| `callId` | string | host-generated call identity, unique per extension instance |
| `tool` | string | manifest tool name (`agent.tools[].name`) |
| `method` | string | UI handler method from `agent.tools[].handler.method` |
| `args` | object | tool arguments, already validated against `inputSchema` |

The UI answers with a result envelope on the same JSON-RPC id:

```json
{"jsonrpc":"2.0","id":"call-42","result":{"result":{ "selected": "600519" }}}
```

- `result.result` is the tool result; the host serializes it to JSON text and enforces
  the 1 MiB `toolResultBytes` limit.
- Business failures are returned as a normal result containing the error the tool wants
  the Agent to see; only transport/protocol failures use a JSON-RPC error object.
- If the UI cannot handle the tool (closed, wrong instance, unknown `method`) it
  answers `-32005` (`ui not open`) or `-32601` (`method not found`).

### Cancellation

The host cancels an outstanding UI call with the notification

```json
{"jsonrpc":"2.0","method":"$/cancel","params":{"id":"call-42"}}
```

where `id` is the **`callId`**, not the JSON-RPC id of the `ui/tool.call` request. A
cancelled UI call may still answer, but the host drops the result. Cancelling an
unknown `callId` is a no-op and must not be reported.

## 6. Host → process lifecycle

### 6.1 `initialize` (notification)

After the process is spawned, the host writes a **notification** (no `id`, no
response):

```json
{"jsonrpc":"2.0","method":"initialize",
 "params":{"protocol":1,
           "extension":{"id":"com.example.stock","version":"1.2.0"},
           "host":{"name":"Agent Studio"},
           "capabilities":{"hostRequests":["host/llm.models","host/llm.chat"]}}}
```

`capabilities.hostRequests` advertises the host methods this process may call. The host
only includes methods allowed by the installed manifest; absent or empty means the
process must not send host requests. Old hosts omit the field, so new SDKs must fail
closed instead of probing.

This matches `process.Manager.attach` in
`backend/biz/extension/process/session.go`.

- The SDK must be **idempotent**: a second `initialize` (e.g. after a daemon-level
  restart of the same generation) updates state instead of failing or double-registering
  handlers.
- If `params.protocol` is unsupported, the process must log the mismatch to `stderr`
  and exit non-zero. It must not answer with a JSON-RPC error, because the frame has no
  `id`.
- Any capability the process registers (bridge methods, service endpoint) is only
  usable after `initialize` returns control to the SDK's event loop.

### 6.2 `$/shutdown` (notification)

```json
{"jsonrpc":"2.0","method":"$/shutdown"}
```

The host then closes `stdin` and waits `process.stopTimeoutSeconds` (default 5 s)
before killing the process tree. Pending calls fail with `-32002`. The process should
stop accepting work, flush what it must, and exit; it must not rely on the host
reading its final `stdout` after exit.

### 6.3 `$/progress` (notification)

```json
{"jsonrpc":"2.0","method":"$/progress","params":{"id":"12","percent":40,"message":"下载中","stage":"fetch"}}
```

- `id` is required and must equal the JSON-RPC id of the request being progressed,
  stringified.
- `percent` is optional (defaults to 0), `message` and `stage` are optional strings.
- A `$/progress` whose `id` matches no pending request is dropped by the host.
- Progress is forwarded to the Agent/UI only for calls that asked for it.

### 6.4 `$/cancel` (notification)

```json
{"jsonrpc":"2.0","method":"$/cancel","params":{"id":"12"}}
```

Sent when the caller's context ends (timeout or explicit cancel). The process should
abandon the work as soon as practical. If it later writes a response for that id, the
host discards it. Implementations should make writes idempotent per client id.

### 6.5 Requests and responses

- The host sends requests with numeric ids (`1`, `2`, …) per process generation.
- The process answers `{"jsonrpc":"2.0","id":<id>,"result":…}` or
  `{"jsonrpc":"2.0","id":<id>,"error":{…}}`.
- The process may send requests only for methods advertised in
  `initialize.params.capabilities.hostRequests`. V1 advertises only
  `host/llm.models` and `host/llm.chat`.
- Process request ids are independent from host request ids and must be unique per
  generation. The host answers on the same id; a process may cancel with
  `{"jsonrpc":"2.0","method":"$/cancel","params":{"id":"sdk-1"}}`.
- Requests for methods that were not advertised, or that fail the manifest
  permission check, fail with `-32601`; malformed params fail with `-32602`.
- Notifications from the process are matched against the manifest whitelist before
  they reach the rest of the host.

## 7. Bridge whitelist and events

- `process.bridge.methods` is an allowlist: a caller may only invoke a method present
  in that map. Undeclared methods fail with `-32601`, and methods beginning with
  `$/` or `host/` are never routable through the bridge
  (`uibridge.BridgeMethodAllowed`).
- Each entry may set `timeoutMs`; the host enforces it (`-32001`), and `$/cancel` is
  emitted on expiry.
- `process.bridge.events` is an allowlist of process→host notification names. A
  notification not in the list is dropped; `$/`-prefixed notifications are never
  forwarded as extension events.
- `process.bridge.maxConcurrent`, `maxRequestBytes`, `maxResponseBytes` bound
  concurrency and payload size (`-32004` on violation).

## 8. Local service (`service.ready`)

`manifest.service` declares a loopback service. After startup the process reports its
actual port through stdio, using `service.readyMethod` (default `service.ready`,
constant `service.DefaultReadyMethod`):

```json
{"jsonrpc":"2.0","method":"service.ready","params":{"port":54321,"path":"/quotes"}}
```

- `port` must be 1–65535; the host builds `http://127.0.0.1:<port><path>` (or
  `ws://` for `transport=websocket`) and never trusts a process-supplied host.
- `path` defaults to `manifest.service.path`, then `/`, and must start with `/`.
- The service must bind loopback only and authenticate with
  `AGENT_STUDIO_EXTENSION_TOKEN`. The host injects the same token into
  `context.service.token` in `host/init`.
- A malformed `service.ready` moves the extension to `error`; it is not retried
  silently.
- On process restart the endpoint is dropped and a new `service.ready` is required;
  the host then pushes a new `host/init` context (or a `host/service` event) to open
  UIs so they reconnect.

## 9. Environment variables

Every process start receives:

| Variable | Value |
| --- | --- |
| `AGENT_STUDIO_EXTENSION_ID` | extension id |
| `AGENT_STUDIO_EXTENSION_ROOT` | absolute package directory of the active version |
| `AGENT_STUDIO_EXTENSION_VERSION` | active version string |
| `AGENT_STUDIO_EXTENSION_DATA` | absolute per-extension data directory (when the host configures one) |
| `AGENT_STUDIO_EXTENSION_TOKEN` | random 32-byte hex token for the loopback service, rotated per launch |

`AGENT_STUDIO_EXTENSION_TOKEN` is never written to disk and never placed in URLs; use
it as a WebSocket subprotocol/first frame or an `Authorization` header. `manifest.env`
and `settings[].env` entries are merged in by the host; settings values win only where
the manifest declares the mapping.

## 10. Errors

| Code | Meaning |
| --- | --- |
| `-32700` | parse error (invalid JSON frame) |
| `-32600` | invalid request (not a JSON-RPC object, bad `jsonrpc`) |
| `-32601` | method not found **or** not authorized |
| `-32602` | invalid params |
| `-32603` | internal error |
| `-32001` | timeout |
| `-32002` | cancelled |
| `-32003` | process unavailable / restarting |
| `-32004` | resource limit (concurrency, frame size, response size) |
| `-32005` | UI not open |
| `-32010` and below | business error floor: extension-defined codes, with a stable reason in `error.data` |

Extensions must not use codes in the reserved `-32001 … -32005` range for business
reasons. `-32601` is intentionally indistinguishable from "unauthorized" so a UI
cannot probe for capabilities it was not granted.

## 11. Size limits

| Limit | Value | Where enforced |
| --- | --- | --- |
| `frameBytes` | 4 MiB (4194304) | every NDJSON frame on stdio and every port message |
| `toolResultBytes` | 1 MiB (1048576) | tool results returned to the Agent |

Default bridge limits from normalization: `maxConcurrent` 8, `maxRequestBytes` 1 MiB,
`maxResponseBytes` 4 MiB. Oversized inbound frames are a fatal stream error
(`-32004`) for the process link; oversized results are rejected by the host, not by
the process.

## 12. Versioning

Protocol `1` evolves by **additive change only**:

- new optional params, new methods, new notification names, new error codes in the
  business range — allowed;
- renaming/removing a method, changing a payload shape, changing an error code for an
  existing condition, or tightening a limit — **breaking**.

Any breaking change requires protocol `2`, a new `protocol` number in `methods.json`,
and a matching tightening of `engines.agentStudio` (and, when needed,
`ui.protocol`) so old hosts refuse new packages and new hosts can keep speaking
protocol `1`. Version negotiation happens twice: `ext/hello.params.protocol` for the
UI and `initialize.params.protocol` for the process. Neither side may downgrade
silently — a mismatch is logged to stderr and the participant is not used.

## 13. Conformance

Every SDK must pass the vectors in [`conformance/`](./conformance/):

- `frames.json` — NDJSON framing and reader strictness;
- `semantics.json` — request/response/notification sequences for the canonical
  handlers `echo`, `fail`, `slow`, `progress`.

See [`conformance/README.md`](./conformance/README.md) for the vector format.
