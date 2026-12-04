"""Framing unit tests: reassembly, EOF flush, limits, classification, writer."""

from __future__ import annotations

import io
import json

import pytest

from agentstudio_extension.framing import (
    DEFAULT_MAX_FRAME_BYTES,
    KIND_NOTIFICATION,
    KIND_REJECT,
    KIND_REQUEST,
    KIND_RESPONSE,
    FrameWriter,
    FatalFrameError,
    answerable_id,
    classify,
    is_valid_id,
    iter_frames,
)


def read_all(chunks, max_bytes=DEFAULT_MAX_FRAME_BYTES):
    stream = io.BytesIO(b"".join(c if isinstance(c, bytes) else c.encode() for c in chunks))
    return list(iter_frames(stream, max_bytes))


def test_frame_split_mid_multibyte_character_is_reassembled():
    raw = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "echo", "params": {"value": "中文"}}, ensure_ascii=False)
    encoded = raw.encode("utf-8")
    split = encoded.index("中".encode("utf-8")) + 1
    frames = read_all([encoded[:split], encoded[split:] + b"\n"])
    assert len(frames) == 1
    assert frames[0].value["params"]["value"] == "中文"
    assert frames[0].error is None


def test_trailing_frame_without_newline_is_flushed_on_eof():
    frames = read_all(['{"jsonrpc":"2.0","id":4,"method":"echo"}'])
    assert [frame.value["id"] for frame in frames] == [4]


def test_empty_lines_and_crlf_are_ignored():
    frames = read_all(["\r\n", "\n", '{"jsonrpc":"2.0","id":5,"method":"echo"}\r\n', "\n"])
    assert len(frames) == 1
    assert frames[0].raw == b'{"jsonrpc":"2.0","id":5,"method":"echo"}'


def test_text_stream_is_accepted():
    frames = list(iter_frames(io.StringIO('{"jsonrpc":"2.0","id":1,"method":"echo"}\n')))
    assert frames[0].value["id"] == 1


def test_invalid_json_frame_becomes_parse_error_and_does_not_kill_the_stream():
    frames = read_all(['{"jsonrpc":"2.0","id":6,"method":\n', '{"jsonrpc":"2.0","id":7,"method":"echo"}\n'])
    assert frames[0].error is not None and frames[0].error.code == -32700
    assert frames[1].value["id"] == 7


def test_frame_at_limit_is_accepted_but_one_byte_over_is_fatal():
    at_limit = b"x" * 64 + b"\n"
    assert len(read_all([at_limit], max_bytes=64)) == 1

    with pytest.raises(FatalFrameError) as raised:
        read_all([b"x" * 65 + b"\n"], max_bytes=64)
    assert raised.value.code == -32004
    assert raised.value.message == "resource limit"


def test_oversized_partial_line_is_fatal_before_the_newline_arrives():
    with pytest.raises(FatalFrameError) as raised:
        read_all([b"x" * 40, b"y" * 40], max_bytes=64)
    assert raised.value.code == -32004


def test_default_limit_is_four_mebibytes():
    assert DEFAULT_MAX_FRAME_BYTES == 4 * 1024 * 1024


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"jsonrpc": "2.0", "id": 1, "method": "echo"}, KIND_REQUEST),
        ({"jsonrpc": "2.0", "id": "s1", "method": "echo"}, KIND_REQUEST),
        ({"jsonrpc": "2.0", "id": None, "method": "watch.changed"}, KIND_NOTIFICATION),
        ({"jsonrpc": "2.0", "method": "watch.changed"}, KIND_NOTIFICATION),
        ({"jsonrpc": "2.0", "id": 11, "result": {}}, KIND_RESPONSE),
        ({"jsonrpc": "2.0", "id": 12, "error": {"code": -32603}}, KIND_RESPONSE),
        ([1, 2, 3], KIND_REJECT),
        ("echo", KIND_REJECT),
        ({"jsonrpc": "1.0", "id": 9, "method": "echo"}, KIND_REJECT),
        ({"id": 8, "method": "echo"}, KIND_REJECT),
        ({"jsonrpc": "2.0", "id": True, "method": "echo"}, KIND_REJECT),
        ({"jsonrpc": "2.0", "id": 1, "method": ""}, KIND_REJECT),
        ({"jsonrpc": "2.0", "id": 1}, KIND_REJECT),
        ({"jsonrpc": "2.0", "result": {}}, KIND_REJECT),
    ],
)
def test_classify_maps_frames_to_outcome_kinds(message, expected):
    assert classify(message) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("a", True), (7, True), (True, False), (1.5, False), (None, False), ({}, False)],
)
def test_id_validation_rejects_non_jsonrpc_ids(value, expected):
    assert is_valid_id(value) is expected


def test_answerable_id_only_returns_valid_ids():
    assert answerable_id({"jsonrpc": "2.0", "id": "x", "method": "echo"}) == "x"
    assert answerable_id({"jsonrpc": "1.0", "id": 3, "method": "echo"}) == 3
    assert answerable_id({"jsonrpc": "2.0", "id": True, "method": "echo"}) is None
    assert answerable_id([1, 2, 3]) is None


def test_writer_emits_one_compact_object_per_line():
    stream = io.BytesIO()
    writer = FrameWriter(stream)
    assert writer.write({"jsonrpc": "2.0", "id": 1, "result": {"value": "中"}}) is True
    assert writer.write({"jsonrpc": "2.0", "id": 2, "result": None}) is True
    lines = stream.getvalue().decode("utf-8").split("\n")
    assert lines[-1] == ""
    assert lines[0] == '{"jsonrpc":"2.0","id":1,"result":{"value":"中"}}'
    assert lines[1] == '{"jsonrpc":"2.0","id":2,"result":null}'


def test_writer_rejects_nan_results_and_closed_streams():
    writer = FrameWriter(io.BytesIO())
    with pytest.raises(ValueError):
        writer.write({"jsonrpc": "2.0", "id": 1, "result": float("nan")})

    closed = io.BytesIO()
    closed.close()
    assert FrameWriter(closed).write({"jsonrpc": "2.0", "id": 2, "result": 1}) is False


def test_writer_uses_text_streams_for_str_input():
    stream = io.StringIO()
    assert FrameWriter(stream).write({"jsonrpc": "2.0", "id": 1, "result": "ok"}) is True
    assert stream.getvalue() == '{"jsonrpc":"2.0","id":1,"result":"ok"}\n'
