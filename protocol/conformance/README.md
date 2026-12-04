# as-ext v1 conformance vectors

JSON-only vectors that every as-ext v1 implementation must pass. They are consumed
by the TypeScript, Python and Go SDK test suites; no SDK-specific format leaks in.

Protocol reference: [`../as-ext-v1.md`](../as-ext-v1.md). Machine-readable names and
limits: [`../methods.json`](../methods.json).

## Files

| File | Purpose |
| --- | --- |
| `frames.json` | NDJSON framing: how a reader splits a byte stream into frames and what it does with each frame |
| `semantics.json` | Message sequences for the canonical handlers, including error codes and cancellation |

## Canonical handlers

Every SDK — process or UI side — must implement these four handlers. They are the
fixed points that make the vectors portable.

| Handler | Behaviour |
| --- | --- |
| `echo` | Returns `params` verbatim as `result`. Params must be a JSON object; anything else is `-32602`. |
| `fail` | Always responds with JSON-RPC error `-32603` (`internal error`). It never returns a result. |
| `slow` | Acknowledges nothing and waits until it receives `$/cancel` for its request id, then responds `-32002` (`cancelled`). Never completes on its own during the test. |
| `progress` | Emits exactly one `$/progress` notification for the request id (`percent: 50`, `message: "half way"`, `stage: "work"`), then returns `{"ok": true}`. |

Additional rules:

- Handlers registered by an extension never override the four names above; a manifest
  that declares `echo`, `fail`, `slow` or `progress` in `process.bridge.methods` is
  expected to route them to these behaviours in test builds.
- `initialize`, `$/cancel`, `$/progress` and `$/shutdown` are reserved protocol
  methods: an implementation must not expose them through the bridge allowlist.
- The host may advertise process→host methods in
  `initialize.params.capabilities.hostRequests`. V1 advertises only
  `host/llm.models` and `host/llm.chat`; requests outside that list remain
  `-32601`. The `frames.json` vector uses `host/storage.get` to assert that an
  unadvertised host method is still refused.

## `frames.json`

```json
{
  "protocol": 1,
  "transport": "ndjson",
  "cases": [
    {
      "name": "frame split across two writes",
      "severity": "must",
      "stream": ["{\"jsonrpc\":\"2.0\",\"id\":2,", "\"method\":\"echo\"}\n"],
      "bytes": 48,
      "expect": {
        "frames": 1,
        "outcomes": [{ "kind": "request", "id": 2, "method": "echo" }]
      },
      "notes": "Optional human explanation."
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `name` | Stable test name; use it as the test case id. |
| `severity` | `must` = hard requirement, `should` = recommended strictness (see below). |
| `stream` | Byte chunks in arrival order, before newline splitting. The join of all chunks is the whole stream. |
| `bytes` | Optional total byte length of the joined stream. Used instead of a huge literal for oversized frames. |
| `expect.frames` | Number of complete frames the reader must extract from `stream`. |
| `expect.outcomes` | One entry per extracted frame, in order. |
| `notes` | Free-form; never asserted. |

Outcome kinds:

| `kind` | Meaning |
| --- | --- |
| `request` | Dispatch as a request; `id` and `method` are asserted as given. |
| `notification` | Dispatch as a notification; `method` is asserted, `id` is absent or `null`. |
| `response` | Match to a pending request by `id`; no new dispatch. |
| `reject` | The frame is not a valid JSON-RPC message: report it as a protocol error and, when the frame carries an answerable `id`, answer with `error.code`. Never dispatch it. |
| `host-rejects-request` | The process sent a request that the host did not advertise in `initialize.params.capabilities.hostRequests` (or that failed authorization): the host answers `error.code` (`-32601`) and does not fulfil it. |
| `fatal` | The stream is unusable; the reader stops reading and closes the link (`error.code` = `-32004` for oversize). |

`severity: "should"` cases document strictness the reference host reader relaxes for
robustness (for example a missing `jsonrpc` field is tolerated when the frame is
otherwise identifiable). SDK handlers should follow the strict outcome; the vectors
still fail a reader that crashes or misroutes the frame.

## `semantics.json`

```json
{
  "name": "echo",
  "steps": [
    { "send": { "jsonrpc": "2.0", "id": "s1", "method": "echo", "params": { "value": "hello" } } },
    { "expect": { "jsonrpc": "2.0", "id": "s1", "result": { "value": "hello" } } }
  ]
}
```

| Step | Meaning |
| --- | --- |
| `send` | Write this frame to the implementation under test. |
| `expect` | The next frame the implementation emits must match exactly (same keys, same values). |
| `expectSilence.ms` | No frame may be emitted for `ms` milliseconds. |
| `expectExit.code` / `.withinMs` | The process must exit with `code` within `withinMs` and emit no further frames. |

IDs in the vectors are illustrative. Every step is self-contained, so an
implementation should use its own generated ids where the vector allows it; when a
vector asserts an id, map it to the id you actually sent. `error.message` strings are
the canonical texts from `methods.json` and must match; `error.data` is compared only
when present in the vector.

The vectors run over stdio NDJSON. The same message sequences apply to the UI
`MessagePort` link, except `initialize`/`$/shutdown`, which exist only on the process
link.
