"""Generate and verify frontend/src/data/facts.json from repo sources and CI artifacts.

Extracts verified metrics directly from:
  - eval/results.json and eval/baseline.json (reproducible benchmark metrics)
  - backend/app/security/ast_guard.py (stdlib module allowlist + sandbox helper names)
  - backend/app/config.py & backend/app/sandbox/docker_runner.py (runtime limits)
  - frontend/src/lib/fileParser.ts (client browser upload and extraction bounds)
  - pytest collection count across backend/tests (via active Python venv or --check parity)

Usage:
  python scripts/generate_facts.py          # writes frontend/src/data/facts.json
  python scripts/generate_facts.py --check  # exits non-zero if committed facts.json is stale
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
FACTS_PATH = REPO_ROOT / "frontend" / "src" / "data" / "facts.json"
AST_GUARD_PATH = REPO_ROOT / "backend" / "app" / "security" / "ast_guard.py"
CONFIG_PATH = REPO_ROOT / "backend" / "app" / "config.py"
DOCKER_RUNNER_PATH = REPO_ROOT / "backend" / "app" / "sandbox" / "docker_runner.py"
FILE_PARSER_PATH = REPO_ROOT / "frontend" / "src" / "lib" / "fileParser.ts"
EVAL_RESULTS_PATH = REPO_ROOT / "eval" / "results.json"
EVAL_BASELINE_PATH = REPO_ROOT / "eval" / "baseline.json"


def _resolve_pytest_python() -> str | None:
    venv_win = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    venv_posix = REPO_ROOT / ".venv" / "bin" / "python"
    candidates = [str(venv_win), str(venv_posix), sys.executable]
    for py in candidates:
        if not py or not Path(py).exists():
            continue
        probe = subprocess.run(
            [py, "-c", "import pytest, fastapi, pydantic, langgraph"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0:
            return py
    return None


def _collect_pytest_count(existing_facts: dict[str, object] | None, *, require_live_pytest: bool) -> int:
    py = _resolve_pytest_python()
    if py is None:
        if require_live_pytest:
            raise RuntimeError("Python environment with pytest + backend deps required for live count.")
        if existing_facts and isinstance(existing_facts.get("backend_test_count"), int):
            return int(existing_facts["backend_test_count"])
        raise RuntimeError("Unable to resolve pytest environment and no prior backend_test_count exists.")

    proc = subprocess.run(
        [py, "-m", "pytest", "tests", "--collect-only", "-q"],
        cwd=str(REPO_ROOT / "backend"),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pytest collection failed ({proc.returncode}): {proc.stderr or proc.stdout}")
    match = re.search(r"(\d+)\s+tests?\s+collected", proc.stdout)
    if not match:
        raise RuntimeError(f"Could not parse pytest collection count from:\n{proc.stdout}")
    return int(match.group(1))


def _parse_ast_guard() -> dict[str, object]:
    tree = ast.parse(AST_GUARD_PATH.read_text(encoding="utf-8"), filename=str(AST_GUARD_PATH))
    allowed_modules: list[str] = []
    helper_funcs: list[str] = []
    constants: dict[str, int] = {}

    for node in tree.body:
        target_name = None
        value_node = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target_name = node.target.id
            value_node = node.value

        if not target_name or value_node is None:
            continue

        if target_name == "ALLOWED_MODULE_SYMBOLS" and isinstance(value_node, ast.Dict):
            for key_node in value_node.keys:
                if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
                    allowed_modules.append(key_node.value)
        elif target_name == "SANDBOX_HELPER_FUNCTIONS" and isinstance(value_node, ast.Call):
            if value_node.args and isinstance(value_node.args[0], ast.Set):
                for elt in value_node.args[0].elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        helper_funcs.append(elt.value)
        elif target_name in ("MAX_CODE_BYTES", "MAX_AST_NODES") and isinstance(value_node, ast.Constant):
            if isinstance(value_node.value, int):
                constants[target_name] = value_node.value

    if not allowed_modules or not helper_funcs:
        raise RuntimeError("Failed to extract AST allowlist or sandbox helper list from ast_guard.py")

    return {
        "stdlib_modules": sorted(allowed_modules),
        "stdlib_module_count": len(allowed_modules),
        "sandbox_helpers": sorted(helper_funcs),
        "sandbox_helper_count": len(helper_funcs),
        "max_code_bytes": constants.get("MAX_CODE_BYTES", 32768),
        "max_ast_nodes": constants.get("MAX_AST_NODES", 2000),
    }


def _parse_config_defaults() -> dict[str, object]:
    text = CONFIG_PATH.read_text(encoding="utf-8")

    def _extract_field_default(alias_name: str, cast):
        pattern = re.compile(
            rf"default=([^,\n]+),\s*(?:[a-z_]+=[^\n,]+,\s*)*alias=\"{re.escape(alias_name)}\"",
            re.MULTILINE,
        )
        m = pattern.search(text)
        if not m:
            raise RuntimeError(f"Could not locate config Field default for alias={alias_name}")
        return cast(ast.literal_eval(m.group(1).strip()))

    return {
        "free_daily_runs_per_ip": _extract_field_default("FREE_DAILY_GENERATION_LIMIT", int),
        "rate_limit_max_requests": _extract_field_default("RATE_LIMIT_MAX_REQUESTS", int),
        "rate_limit_window_seconds": _extract_field_default("RATE_LIMIT_WINDOW_SECONDS", int),
        "max_repair_attempts": _extract_field_default("MAX_SYNTHESIS_RETRIES", int),
        "sandbox_timeout_default_seconds": _extract_field_default("SANDBOX_TIMEOUT_SECONDS", float),
        "cache_ttl_seconds": _extract_field_default("CACHE_TTL_SECONDS", int),
    }


def _parse_docker_runner_limits() -> dict[str, object]:
    text = DOCKER_RUNNER_PATH.read_text(encoding="utf-8")
    mem_m = re.search(r'memory_limit:\s*str\s*=\s*"(\d+)m"', text)
    pids_m = re.search(r"pids_limit:\s*int\s*=\s*(\d+)", text)
    batch_m = re.search(r"MAX_BATCH_ROWS\s*=\s*(\d+)", text)
    return {
        "sandbox_memory_mb": int(mem_m.group(1)) if mem_m else 128,
        "sandbox_pids_limit": int(pids_m.group(1)) if pids_m else 32,
        "sandbox_max_batch_rows": int(batch_m.group(1)) if batch_m else 500,
    }


def _parse_file_parser_limits() -> dict[str, int]:
    text = FILE_PARSER_PATH.read_text(encoding="utf-8")
    bytes_m = re.search(r"MAX_UPLOAD_BYTES\s*=\s*(\d+)\s*\*\s*1024\s*\*\s*1024", text)
    rows_m = re.search(r"MAX_EXTRACTED_SAMPLE_ROWS\s*=\s*(\d+)", text)
    return {
        "max_client_upload_mib": int(bytes_m.group(1)) if bytes_m else 5,
        "max_extracted_sample_rows": int(rows_m.group(1)) if rows_m else 10,
    }


def _load_eval_metrics() -> dict[str, object]:
    results = json.loads(EVAL_RESULTS_PATH.read_text(encoding="utf-8"))
    rs = results["summary"]
    out: dict[str, object] = {
        "eval_file_count": int(rs["total_files"]),
        "eval_total_cells": int(rs["total_cells"]),
        "eval_results_mode": str(results.get("mode", "deterministic")),
        "eval_results_accuracy_pct": float(rs["overall_accuracy_pct"]),
        "eval_results_first_try_pct": float(rs["first_try_pass_rate_pct"]),
        "eval_results_pii_leaks": int(rs["total_pii_leaks"]),
    }
    if EVAL_BASELINE_PATH.exists():
        baseline = json.loads(EVAL_BASELINE_PATH.read_text(encoding="utf-8"))
        bs = baseline["summary"]
        out.update(
            {
                "eval_baseline_mode": str(baseline.get("mode", "live")),
                "eval_baseline_accuracy_pct": float(bs["overall_accuracy_pct"]),
                "eval_baseline_first_try_pct": float(bs["first_try_pass_rate_pct"]),
                "eval_baseline_pii_leaks": int(bs["total_pii_leaks"]),
            }
        )
    return out


def compute_facts(*, require_live_pytest: bool = False) -> dict[str, object]:
    existing: dict[str, object] | None = None
    if FACTS_PATH.exists():
        existing = json.loads(FACTS_PATH.read_text(encoding="utf-8"))

    ast_data = _parse_ast_guard()
    cfg_data = _parse_config_defaults()
    runner_data = _parse_docker_runner_limits()
    parser_data = _parse_file_parser_limits()
    eval_data = _load_eval_metrics()
    test_count = _collect_pytest_count(existing, require_live_pytest=require_live_pytest)

    return {
        "billing_live": False,
        "pilot_export_count": 3,
        "pilot_email": "founders@syncforge.dev",
        "github_url": "https://github.com/muskan04-kesar/SyncForge",
        "backend_test_count": test_count,
        **ast_data,
        **cfg_data,
        **runner_data,
        **parser_data,
        **eval_data,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or verify frontend/src/data/facts.json.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail with non-zero status if committed facts.json differs from computed sources.",
    )
    parser.add_argument(
        "--require-live-pytest",
        action="store_true",
        help="Require active pytest environment to collect exact backend_test_count.",
    )
    args = parser.parse_args()

    computed = compute_facts(require_live_pytest=args.require_live_pytest)
    formatted = json.dumps(computed, indent=2) + "\n"

    if args.check:
        if not FACTS_PATH.exists():
            print(f"ERROR: {FACTS_PATH} does not exist. Run python scripts/generate_facts.py", file=sys.stderr)
            return 1
        committed = json.loads(FACTS_PATH.read_text(encoding="utf-8"))
        if committed != computed:
            print("ERROR: frontend/src/data/facts.json is out of sync with repo sources!", file=sys.stderr)
            print("Committed vs Computed diff keys:", file=sys.stderr)
            all_keys = sorted(set(committed.keys()) | set(computed.keys()))
            for k in all_keys:
                if committed.get(k) != computed.get(k):
                    print(f"  - {k}: committed={committed.get(k)!r} vs computed={computed.get(k)!r}", file=sys.stderr)
            return 1
        print(f"OK: {FACTS_PATH} matches repo sources ({computed['backend_test_count']} tests, {computed['stdlib_module_count']} stdlib modules, {computed['sandbox_helper_count']} helpers).")
        return 0

    FACTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    FACTS_PATH.write_text(formatted, encoding="utf-8")
    print(f"Wrote {FACTS_PATH} ({computed['backend_test_count']} tests).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
