"""Run ``protocol/conformance/semantics.json`` through the canonical handlers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentstudio_extension.testing import canonical_handlers, run_session

CONFORMANCE_DIR = Path(__file__).resolve().parents[1] / "protocol" / "conformance"


def load_semantics():
    return json.loads((CONFORMANCE_DIR / "semantics.json").read_text(encoding="utf-8"))


def replay(scenario):
    """Send every frame up front, then compare the emitted frames in order."""

    sends = []
    expected = []
    exit_expectation = {"code": 0}
    for step in scenario["steps"]:
        if "send" in step:
            sends.append(step["send"])
        elif "expect" in step:
            expected.append(step["expect"])
        elif "expectExit" in step:
            exit_expectation = step["expectExit"]
        else:
            # ``expectSilence``: a stray frame would break the next exact match.
            assert "expectSilence" in step, f"unknown step {step}"
    return sends, expected, exit_expectation


@pytest.mark.parametrize("scenario", load_semantics()["scenarios"], ids=lambda item: item["name"])
def test_scenario_matches_canonical_behaviour(scenario):
    sends, expected, exit_expectation = replay(scenario)
    result = run_session(canonical_handlers(), sends, timeout=10.0)

    assert not result.timed_out, f"{scenario['name']}: session did not finish"
    assert result.frames == expected, f"{scenario['name']}: unexpected frames in {result.stderr!r}"
    assert result.exit_code == exit_expectation["code"]


def test_vectors_cover_the_four_canonical_handlers():
    payload = load_semantics()
    assert payload["protocol"] == 1
    assert payload["transport"] == "ndjson"
    names = {handler["name"] for handler in payload["handlers"]}
    assert names == {"echo", "fail", "slow", "progress"}
    assert set(canonical_handlers()) == names


def test_reserved_methods_are_not_bridge_handlers():
    from agentstudio_extension.server import RESERVED_METHODS

    for name in ("initialize", "$/cancel", "$/progress", "$/shutdown"):
        assert name in RESERVED_METHODS
