"""Test support: import the package from the repository root and locate the protocol vectors."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SDK_ROOT = Path(__file__).resolve().parents[1]
CONFORMANCE_DIR = Path(__file__).resolve().parents[1] / "protocol" / "conformance"

if str(SDK_ROOT) not in sys.path:
    sys.path.insert(0, str(SDK_ROOT))


@pytest.fixture(scope="session")
def conformance_dir() -> Path:
    assert CONFORMANCE_DIR.is_dir(), f"missing conformance vectors at {CONFORMANCE_DIR}"
    return CONFORMANCE_DIR
