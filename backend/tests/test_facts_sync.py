"""Ensure frontend/src/data/facts.json remains synchronized with backend & eval sources."""

from __future__ import annotations

import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from scripts.generate_facts import compute_facts  # noqa: E402

FACTS_PATH = REPO_ROOT / "frontend" / "src" / "data" / "facts.json"


def test_facts_json_matches_backend_and_eval_sources() -> None:
    assert FACTS_PATH.is_file(), (
        "frontend/src/data/facts.json is missing; run `python scripts/generate_facts.py`."
    )
    committed = json.loads(FACTS_PATH.read_text(encoding="utf-8"))
    # Recompute non-recursive constants + eval artifacts; pytest count checked by CI `--check`
    expected = compute_facts(require_live_pytest=False)
    for key, expected_val in expected.items():
        if key == "backend_test_count":
            continue
        assert committed.get(key) == expected_val, (
            f"facts.json drift detected for '{key}': "
            f"committed={committed.get(key)!r} != source={expected_val!r}. "
            "Run `python scripts/generate_facts.py`."
        )
    assert isinstance(committed.get("backend_test_count"), int)
    assert committed["backend_test_count"] >= 293
    assert committed["billing_live"] is False
