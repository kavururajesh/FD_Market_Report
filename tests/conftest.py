"""Tests run offline against a temporary database; the MVP is found through report_config.yaml (mvp_path)."""

import os
import sys
from pathlib import Path

os.environ["LLM_MODE"] = "offline"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import fd_report  # noqa: E402,F401  (attaches the MVP: src.* becomes importable)


@pytest.fixture()
def store(tmp_path):
    from src.memory.store import Store

    return Store(tmp_path / "t.db")
