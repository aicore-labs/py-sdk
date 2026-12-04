"""Run ``protocol/conformance/frames.json`` against the Python reader.

Two outcome kinds describe host behaviour rather than a process reader:

* ``host-rejects-request`` — the frame is a request the process must never send.
  The reader still classifies it as a request; the vector is satisfied when that
  request targets the ``host/`` namespace, which the host answers with ``-32601``.
* ``fatal`` — produced by the reader raising :class:`FatalFrameError`.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agentstudio_extension.errors import INVALID_REQUEST, MESSAGES, METHOD_NOT_FOUND
from agentstudio_extension.framing import (
    DEFAULT_MAX_FRAME_BYTES,
    KIND_NOTIFICATION,
    KIND_REQUEST,
    KIND_RESPONSE,
    FatalFrameError,
    classify,
    iter_frames,
)

CONFORMANCE_DIR = Path(__file__).resolve().parents[1] / "protocol" / "conformance"


def load_cases():
    payload = json.loads((CONFORMANCE_DIR / "frames.json").read_text(encoding="utf-8"))
    assert payload["protocol"] == 1
    assert payload["transport"] == "ndjson"
    assert payload["cases"], "frames.json has no cases"
    return payload["cases"]


def build_chunks(case):
    if case.get("bytes"):
        # The oversize case names a length instead of a huge literal.
        assert case["bytes"] > DEFAULT_MAX_FRAME_BYTES
        return [b"x" * case["bytes"] + b"\n"]
    return [chunk.encode("utf-8") for chunk in case["stream"]]


def describe(frame):
    if frame.error is not None:
        return {"kind": "reject", "error": {"code": frame.error.code, "message": frame.error.message}}
    message = frame.value
    kind = classify(message)
    if kind == KIND_NOTIFICATION:
        return {"kind": "notification", "method": message["method"]}
    if kind == KIND_RESPONSE:
        outcome = {"kind": "response", "id": message.get("id")}
        error = message.get("error")
        if isinstance(error, dict):
            outcome["error"] = {"code": error.get("code")}
        return outcome
    if kind == KIND_REQUEST:
        if message["method"].startswith("host/"):
            return {"kind": "host-rejects-request", "id": message.get("id"), "error": {"code": METHOD_NOT_FOUND}}
        return {"kind": "request", "id": message.get("id"), "method": message["method"]}
    return {"kind": "reject", "error": {"code": INVALID_REQUEST, "message": MESSAGES[INVALID_REQUEST]}}


def observe(case):
    stream = io.BytesIO(b"".join(build_chunks(case)))
    frames = []
    fatal = None
    try:
        for frame in iter_frames(stream, DEFAULT_MAX_FRAME_BYTES):
            frames.append(frame)
    except FatalFrameError as exc:
        fatal = exc
    outcomes = [describe(frame) for frame in frames]
    if fatal is not None:
        outcomes.append({"kind": "fatal", "error": {"code": fatal.code, "message": fatal.message}})
    return frames, outcomes


def matches(expected, actual):
    for key, want in expected.items():
        if key == "error":
            got = actual.get("error") or {}
            if any(got.get(name) != value for name, value in want.items()):
                return False
        elif actual.get(key) != want:
            return False
    return True


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: case["name"])
def test_reader_satisfies_frame_vector(case):
    frames, outcomes = observe(case)
    assert len(frames) == case["expect"]["frames"], f"{case['name']}: extracted {len(frames)} frames"
    expected = case["expect"]["outcomes"]
    assert len(outcomes) == len(expected), f"{case['name']}: {outcomes}"
    for index, (want, got) in enumerate(zip(expected, outcomes)):
        assert matches(want, got), f"{case['name']} outcome {index}: want {want}, got {got}"
