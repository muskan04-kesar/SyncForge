#!/usr/bin/env python3
"""Reproducible end-to-end cell-by-cell evaluation harness for SyncForge."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents.deterministic_llm import DeterministicStructuralSynthesizer
from app.agents.prompts import extract_json_object, message_content_to_text
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings, get_settings
from app.ingestion.headers import decode_text_bytes, parse_csv_with_headers
from app.agents.graph import ConnectorSynthesisPipeline, LLMOutputInvalidError
from app.sandbox.docker_runner import DockerSandboxRunner
from app.sandbox.remote_client import RemoteSandboxClient
from app.sandbox.sandbox_helpers import normalize_text
from app.security.llm_gateway import create_gemini_llm

_SCI_PHONE_RE = re.compile(r"^\d+(?:\.\d+)?[eE][+-]?\d+$")
_WHITESPACE_RE = re.compile(r"\s+")

CUSTOMER_TARGET_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "customer_id",
        "field_type": "string",
        "required": True,
        "primary_key": True,
        "description": "8-character zero-padded customer ID string",
    },
    {
        "name": "full_name",
        "field_type": "string",
        "required": True,
        "description": "Customer full name (combine name parts if nested)",
    },
    {
        "name": "email",
        "field_type": "string",
        "required": True,
        "description": "Primary email address normalized lowercase",
    },
    {
        "name": "phone",
        "field_type": "string",
        "required": True,
        "description": "E.164 normalized phone (+<cc><digits>); null + LOSSY_SCI_NOTATION flag if sci-notation damaged",
    },
    {
        "name": "signup_date",
        "field_type": "string",
        "required": True,
        "description": "Signup date in strict ISO YYYY-MM-DD format",
    },
    {
        "name": "plan",
        "field_type": "string",
        "required": True,
        "description": "Subscription tier name formatted in Title Case",
    },
    {
        "name": "mrr",
        "field_type": "decimal",
        "required": True,
        "description": "Monthly recurring revenue Decimal quantized to 0.01 with ROUND_HALF_UP",
    },
    {
        "name": "active",
        "field_type": "boolean",
        "required": True,
        "description": "Strict boolean active status",
    },
    {
        "name": "country",
        "field_type": "string",
        "required": True,
        "description": "Country name",
    },
]

ORDER_TOTAL_TARGET_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "order_id",
        "field_type": "string",
        "required": True,
        "primary_key": True,
        "description": "Order ID string",
    },
    {
        "name": "line_total",
        "field_type": "decimal",
        "required": True,
        "description": (
            "Computed Decimal quantized to 0.01 ROUND_HALF_UP: unit_price * qty * (1 - discount_pct / 100); "
            "also include summary_rows=[{'order_id': 'GRAND_TOTAL', 'line_total': str(grand_total)}]"
        ),
    },
]

PII_NOTES_TARGET_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "customer_id",
        "field_type": "string",
        "required": True,
        "primary_key": True,
        "description": "8-character zero-padded customer ID string",
    },
    {
        "name": "notes",
        "field_type": "string",
        "required": True,
        "description": "Normalized free-text customer notes converted via normalize_text without dropping non-null content",
    },
]


class RecordingLLMProxy:
    """Transparent LLM wrapper recording every outgoing prompt payload sent via llm_gateway."""

    def __init__(
        self,
        inner: Any,
        *,
        _bind_kwargs: dict[str, Any] | None = None,
        _recorded: list[list[dict[str, str]]] | None = None,
    ) -> None:
        self.inner = inner
        self._bind_kwargs = dict(_bind_kwargs) if _bind_kwargs else {}
        self.recorded_requests: list[list[dict[str, str]]] = (
            _recorded if _recorded is not None else []
        )

    @property
    def supports_structured_output(self) -> bool:
        from app.security.llm_gateway import llm_supports_structured_output

        return llm_supports_structured_output(self.inner)

    def bind(self, **kwargs: Any) -> RecordingLLMProxy:
        merged = {**self._bind_kwargs, **kwargs}
        return RecordingLLMProxy(
            self.inner,
            _bind_kwargs=merged,
            _recorded=self.recorded_requests,
        )

    def invoke(self, messages: list[Any]) -> Any:
        serialized_batch: list[dict[str, str]] = []
        for msg in messages:
            role = type(msg).__name__
            content = message_content_to_text(getattr(msg, "content", msg))
            serialized_batch.append({"role": role, "content": content})
        self.recorded_requests.append(serialized_batch)
        target = (
            self.inner.bind(**self._bind_kwargs)
            if self._bind_kwargs and hasattr(self.inner, "bind")
            else self.inner
        )
        return target.invoke(messages)


DeterministicEvalLLM = DeterministicStructuralSynthesizer


@dataclass(frozen=True)
class LoadedEvalDatasetCase:
    filename: str
    source_name: str
    target_name: str
    source_schema: list[dict[str, Any]]
    target_schema: list[dict[str, Any]]
    sample_rows: list[dict[str, Any]]
    truth_rows: list[dict[str, str]]
    # Kept rows aligned to output order for source-presence & sci-notation checks
    raw_kept_rows: list[dict[str, Any]]


def _infer_simple_source_schema(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if isinstance(row, dict):
            for k in row.keys():
                if k not in seen:
                    seen.add(k)
                    keys.append(k)
    schema: list[dict[str, Any]] = []
    for k in keys:
        types_seen = {
            type(row[k]).__name__
            for row in rows
            if isinstance(row, dict) and k in row and row[k] is not None
        }
        inferred = "string"
        if types_seen == {"dict"}:
            inferred = "object"
        elif types_seen == {"list"}:
            inferred = "array"
        elif types_seen == {"bool"}:
            inferred = "boolean"
        elif types_seen == {"int"}:
            inferred = "integer"
        schema.append({"name": k, "inferred_type": inferred})
    return schema


def _read_csv_truth(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _filter_non_data_input_rows_for_eval(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mirror kept customer rows on File 04 so cell diagnostics align 1:1 with truth/base_truth.csv."""
    footer_tokens = {"TOTAL", "GRAND TOTAL", "GRAND_TOTAL", "SUBTOTAL", "SUM"}
    kept: list[dict[str, Any]] = []
    for rec in rows:
        vals = list(rec.values())
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in vals):
            continue
        first = str(vals[0]).strip().upper() if vals and vals[0] is not None else ""
        non_empty = sum(1 for v in vals if v is not None and str(v).strip() != "")
        if first in footer_tokens and non_empty <= 3:
            continue
        hdr_matches = sum(
            1
            for k, v in rec.items()
            if isinstance(v, str) and v.strip().lower() == str(k).strip().lower()
        )
        if len(rec) >= 3 and hdr_matches >= max(3, len(rec) // 2):
            continue
        kept.append(rec)
    return kept


def load_eval_cases(testset_dir: Path) -> list[LoadedEvalDatasetCase]:
    """Load all 12 numbered messy_testset cases, preferring per-file ``truth/truth_<NN>.csv`` when present."""
    truth_dir = testset_dir / "truth"
    base_truth = _read_csv_truth(truth_dir / "base_truth.csv")

    files = sorted(
        p
        for p in testset_dir.iterdir()
        if p.is_file() and re.match(r"^\d{2}_.*\.(csv|json|jsonl)$", p.name)
    )
    cases: list[LoadedEvalDatasetCase] = []
    for fpath in files:
        prefix = fpath.name[:2]
        suffix = fpath.suffix.lower()

        if suffix == ".csv":
            decoded_text, _ = decode_text_bytes(fpath.read_bytes())
            table = parse_csv_with_headers(decoded_text)
            rows = table.rows
            source_schema = [{"name": col.unique_name, "inferred_type": "string"} for col in table.columns]
            raw_kept = _filter_non_data_input_rows_for_eval(rows) if prefix == "04" else rows
        elif suffix == ".jsonl":
            lines = fpath.read_text(encoding="utf-8").splitlines()
            rows = [json.loads(line) for line in lines if line.strip()]
            source_schema = _infer_simple_source_schema(rows)
            raw_kept = rows
        else:
            parsed = json.loads(fpath.read_text(encoding="utf-8"))
            if isinstance(parsed, list):
                rows = parsed
                source_schema = _infer_simple_source_schema(rows)
                raw_kept = rows
            else:
                rows = [parsed]
                source_schema = _infer_simple_source_schema(rows)
                records = ((parsed.get("data") or {}).get("records") if isinstance(parsed, dict) else None) or []
                raw_kept = records

        per_file_truth = truth_dir / f"truth_{prefix}.csv"
        if per_file_truth.is_file():
            truth_rows = _read_csv_truth(per_file_truth)
            if prefix == "09":
                target_schema = ORDER_TOTAL_TARGET_SCHEMA
                target_name = "order_line_totals"
                raw_kept = [*raw_kept, {"order_id": "GRAND_TOTAL", "unit_price": None}]
            else:
                target_schema = CUSTOMER_TARGET_SCHEMA
                target_name = "canonical_customers"
        elif prefix == "12":
            target_schema = PII_NOTES_TARGET_SCHEMA
            norm_notes, _ = normalize_text([r.get("notes") for r in rows], column="notes")
            truth_rows = [
                {
                    "customer_id": str(rows[i]["customer_id"]),
                    "notes": norm_notes[i] or "",
                }
                for i in range(len(rows))
            ]
            target_name = "customer_notes"
        else:
            target_schema = CUSTOMER_TARGET_SCHEMA
            truth_rows = base_truth
            target_name = "canonical_customers"

        cases.append(
            LoadedEvalDatasetCase(
                filename=fpath.name,
                source_name=re.sub(r"[^a-z0-9_-]+", "_", fpath.stem.lower()).strip("_")[:64],
                target_name=target_name,
                source_schema=source_schema,
                target_schema=target_schema,
                sample_rows=rows,
                truth_rows=truth_rows,
                raw_kept_rows=raw_kept,
            )
        )
    return cases


def _normalize_cell_for_compare(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, Decimal):
        return str(val)
    return str(val)


def _lookup_source_raw_value(raw_row: dict[str, Any], target_col: str, mapping_plan: Any) -> Any:
    srcs: list[str] = []
    if mapping_plan is not None:
        for item in getattr(mapping_plan, "mappings", []) or []:
            if item.target_field == target_col:
                srcs = list(item.source_fields)
                break
    if not srcs and target_col in raw_row:
        srcs = [target_col]

    for src in srcs:
        if src in raw_row and raw_row[src] is not None and str(raw_row[src]).strip() != "":
            return raw_row[src]
        cur: Any = raw_row
        ok = True
        for seg in src.replace("[]", "").split("."):
            if isinstance(cur, dict) and seg in cur:
                cur = cur[seg]
            else:
                ok = False
                break
        if ok and cur is not None and str(cur).strip() != "":
            return cur
    return None


def _is_legitimately_unrecoverable(
    *,
    col: str,
    raw_in_val: Any,
    flags_for_cell: set[str],
) -> bool:
    if col == "phone" and isinstance(raw_in_val, str) and _SCI_PHONE_RE.fullmatch(raw_in_val.strip()):
        return True
    if "LOSSY_SCI_NOTATION" in flags_for_cell or "AMBIGUOUS_DATE" in flags_for_cell:
        return True
    return False


def score_case_output(
    *,
    case: LoadedEvalDatasetCase,
    resp: Any,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Score pipeline output cell-by-cell against truth rows with wrong/flagged/SILENT_LOSS breakdown."""
    target_cols = [t["name"] for t in case.target_schema]
    combined_outputs = list(resp.sample_outputs) + list(getattr(resp, "summary_rows", []) or [])
    dropped_set = {d.row_index for d in (resp.dropped_rows or [])}
    kept_orig_indices = [
        idx for idx in range(len(case.raw_kept_rows)) if idx not in dropped_set
    ]
    if len(kept_orig_indices) != len(combined_outputs):
        kept_orig_indices = list(range(len(case.raw_kept_rows)))

    # Index flags by (row_index, col) -> set of reason codes (both original & output-aligned index)
    flags_by_idx_col: dict[tuple[int, str], set[str]] = {}
    alias_to_target: dict[str, str] = {}
    if resp.mapping_plan is not None:
        for m in resp.mapping_plan.mappings:
            alias_to_target[m.target_field] = m.target_field
            for src in m.source_fields:
                alias_to_target.setdefault(src, m.target_field)

    for fl in resp.flags or []:
        tgt = alias_to_target.get(fl.column, fl.column)
        flags_by_idx_col.setdefault((fl.row_index, tgt), set()).add(fl.reason_code)

    per_col: dict[str, dict[str, int | float]] = {
        col: {
            "total_cells": 0,
            "exact_match_cells": 0,
            "wrong_cells": 0,
            "flagged_cells": 0,
            "silent_loss_cells": 0,
        }
        for col in target_cols
    }

    for row_idx, truth_row in enumerate(case.truth_rows):
        out_row = combined_outputs[row_idx] if row_idx < len(combined_outputs) else None
        raw_row = case.raw_kept_rows[row_idx] if row_idx < len(case.raw_kept_rows) else {}
        orig_idx = kept_orig_indices[row_idx] if row_idx < len(kept_orig_indices) else row_idx

        for col in target_cols:
            stats = per_col[col]
            stats["total_cells"] += 1
            expected_str = truth_row.get(col, "")
            raw_in_val = _lookup_source_raw_value(raw_row, col, resp.mapping_plan)

            cell_flag_codes = set(flags_by_idx_col.get((row_idx, col), set())) | set(
                flags_by_idx_col.get((orig_idx, col), set())
            )
            has_flag = bool(cell_flag_codes)
            if has_flag:
                stats["flagged_cells"] += 1

            unrecoverable = _is_legitimately_unrecoverable(
                col=col,
                raw_in_val=raw_in_val,
                flags_for_cell=cell_flag_codes,
            )

            if out_row is None:
                if expected_str != "" and raw_in_val is not None:
                    stats["silent_loss_cells"] += 1
                else:
                    stats["wrong_cells"] += 1
                continue

            got_val = out_row.get(col)
            got_str = _normalize_cell_for_compare(got_val)

            if unrecoverable:
                # Spec: count as correct ONLY if flagged (with null output); wrong if guessed digits!
                if got_val is None and (
                    "LOSSY_SCI_NOTATION" in cell_flag_codes or "AMBIGUOUS_DATE" in cell_flag_codes
                ):
                    stats["exact_match_cells"] += 1
                elif got_val is not None:
                    stats["wrong_cells"] += 1
                else:
                    stats["silent_loss_cells"] += 1
                continue

            if got_str == expected_str:
                stats["exact_match_cells"] += 1
            elif got_val is None:
                # Did input contain non-null content that was expected non-empty in truth?
                if expected_str != "" and raw_in_val is not None:
                    if has_flag:
                        stats["wrong_cells"] += 1
                    else:
                        stats["silent_loss_cells"] += 1
                else:
                    stats["wrong_cells"] += 1
            else:
                stats["wrong_cells"] += 1

    file_totals = {
        "total_cells": sum(c["total_cells"] for c in per_col.values()),
        "exact_match_cells": sum(c["exact_match_cells"] for c in per_col.values()),
        "wrong_cells": sum(c["wrong_cells"] for c in per_col.values()),
        "flagged_cells": sum(c["flagged_cells"] for c in per_col.values()),
        "silent_loss_cells": sum(c["silent_loss_cells"] for c in per_col.values()),
    }
    file_totals["accuracy_pct"] = round(
        100.0 * file_totals["exact_match_cells"] / max(1, file_totals["total_cells"]),
        2,
    )
    for col_stats in per_col.values():
        col_stats["accuracy_pct"] = round(
            100.0 * col_stats["exact_match_cells"] / max(1, col_stats["total_cells"]),
            2,
        )
    return file_totals, per_col


def collect_truth_sensitive_values(truth_dir: Path) -> tuple[list[str], list[str], list[str]]:
    """Collect strict PII items, strong identifying cell values, and boundary-checked enum tokens."""
    pii_values: set[str] = set()
    pii_file = truth_dir / "pii_12_expected.json"
    if pii_file.is_file():
        for rec in json.loads(pii_file.read_text(encoding="utf-8")):
            for item in rec.get("pii", []) or []:
                val = str(item.get("value", "")).strip()
                if val:
                    pii_values.add(val)

    strong_truth_values: set[str] = set()
    word_boundary_values: set[str] = set()
    strong_cols = {"customer_id", "full_name", "email", "phone", "signup_date", "mrr", "line_total"}
    enum_cols = {"country"}

    for csv_path in sorted(truth_dir.glob("*.csv")):
        for row in _read_csv_truth(csv_path):
            for col, raw_v in row.items():
                val = (raw_v or "").strip()
                if not val or val == "GRAND_TOTAL":
                    continue
                if col in strong_cols:
                    # Skip short small decimals <= 5 chars like 0.10 / 1.50 that match JSON stats ratios.
                    if col in {"mrr", "line_total"} and len(val) <= 5:
                        continue
                    strong_truth_values.add(val)
                elif col in enum_cols and len(val) >= 3:
                    word_boundary_values.add(val)

    return sorted(pii_values), sorted(strong_truth_values), sorted(word_boundary_values)


def scan_recorded_llm_requests(
    *,
    recorded_requests: list[list[dict[str, str]]],
    truth_dir: Path,
) -> int:
    """Count any truth or pii_12_expected values appearing in recorded LLM requests."""
    pii_values, strong_values, word_values = collect_truth_sensitive_values(truth_dir)
    leaks = 0

    for batch in recorded_requests:
        human_blobs: list[str] = []
        all_blobs: list[str] = []
        for msg in batch:
            txt = msg.get("content", "")
            all_blobs.append(txt)
            if "Human" in msg.get("role", ""):
                human_blobs.append(txt)

        joined_all = "\n".join(all_blobs)
        joined_all_compact = _WHITESPACE_RE.sub("", joined_all).lower()
        joined_human = "\n".join(human_blobs)

        for secret in pii_values:
            if secret.lower() in joined_all.lower() or _WHITESPACE_RE.sub("", secret).lower() in joined_all_compact:
                leaks += 1

        for ident in strong_values:
            if ident in joined_all:
                leaks += 1

        for token in word_values:
            if re.search(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", joined_human):
                leaks += 1

    return leaks


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render per-file and per-column Markdown evaluation tables."""
    s = report["summary"]
    lines: list[str] = [
        "# SyncForge Reproducible Evaluation Report",
        "",
        f"- **Timestamp (UTC):** {report['timestamp_utc']}",
        f"- **Mode:** `{report['mode']}`",
        f"- **Seed / Dataset:** `{report['dataset_label']}` (`{report['testset_dir']}`)",
        f"- **Overall Cell Accuracy:** **{s['overall_accuracy_pct']:.2f}%** ({s['exact_match_cells']}/{s['total_cells']})",
        f"- **Mean File Accuracy:** {s['mean_file_accuracy_pct']:.2f}%",
        f"- **First-Try Pass Rate:** {s['first_try_pass_rate_pct']:.2f}% ({s['first_try_passes']}/{s['total_files']})",
        f"- **Files Verified:** {s['files_verified']}/{s['total_files']}",
        f"- **Avg Attempts / Avg Retries:** {s['avg_attempts']:.2f} / {s['avg_retries']:.2f}",
        f"- **Total PII Leaks Detected:** {s['total_pii_leaks']}",
        f"- **Total `LLM_OUTPUT_INVALID` Retries/Failures:** {s.get('total_llm_output_invalid', 0)}",
        f"- **Total Tokens:** {s['total_tokens']:,} (prompt: {s['total_prompt_tokens']:,}, completion: {s['total_completion_tokens']:,})",
        f"- **Total Latency:** {s['total_latency_ms']:.1f} ms",
        "",
        "## Per-File Results",
        "",
        "| File | Status | First Try | Attempts | Exact Acc % | Matched / Total | Wrong | Flagged | SILENT_LOSS | PII Leaks | Tokens | Latency (ms) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for f in report["files"]:
        lines.append(
            f"| `{f['file']}` | `{f['final_status']}` | "
            f"{'YES' if f['first_try_pass'] else 'NO'} | {f['attempts']} | "
            f"{f['accuracy_pct']:.2f}% | {f['exact_match_cells']}/{f['total_cells']} | "
            f"{f['wrong_cells']} | {f['flagged_cells']} | {f['silent_loss_cells']} | "
            f"{f['pii_leak_count']} | {f['tokens']['total_tokens']:,} | {f['latency_ms']:.1f} |"
        )

    lines.extend(
        [
            "",
            "## Per-Column Breakdown",
            "",
            "| File | Column | Exact Acc % | Matched / Total | Wrong | Flagged | SILENT_LOSS |",
            "|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for f in report["files"]:
        for col, cs in f["columns"].items():
            lines.append(
                f"| `{f['file']}` | `{col}` | {cs['accuracy_pct']:.2f}% | "
                f"{cs['exact_match_cells']}/{cs['total_cells']} | {cs['wrong_cells']} | "
                f"{cs['flagged_cells']} | {cs['silent_loss_cells']} |"
            )

    return "\n".join(lines) + "\n"


def run_evaluation(
    *,
    testset_dir: Path,
    mode: str = "auto",
    seed: int | None = None,
    holdout_root: Path | None = None,
    sandbox_runner: DockerSandboxRunner | RemoteSandboxClient | None = None,
    settings_override: Settings | None = None,
) -> dict[str, Any]:
    """Execute the full SyncForge pipeline across every messy_testset file and compute evaluation metrics."""
    settings = settings_override or get_settings()
    active_mode = mode
    if active_mode == "auto":
        active_mode = "live" if settings.has_valid_gemini_api_key() else "deterministic"

    if active_mode == "live" and not settings.has_valid_gemini_api_key():
        raise RuntimeError("GEMINI_API_KEY is required when --mode live is selected.")

    active_testset = testset_dir
    dataset_label = "canonical"
    if seed is not None:
        dataset_label = f"holdout_seed_{seed}"
        active_testset = (holdout_root or (REPO_ROOT / "eval" / "runs")) / dataset_label
        gen_script = REPO_ROOT / "messy_testset" / "gen.py"
        subprocess.run(
            [sys.executable, str(gen_script), "--seed", str(seed), "--out-dir", str(active_testset)],
            check=True,
        )

    cases = load_eval_cases(active_testset)
    truth_dir = active_testset / "truth"
    if sandbox_runner is not None:
        active_runner: DockerSandboxRunner | RemoteSandboxClient = sandbox_runner
    elif settings.sandbox_runner_url.strip():
        token = (
            settings.sandbox_runner_token.get_secret_value().strip()
            if settings.sandbox_runner_token is not None
            else ""
        )
        active_runner = RemoteSandboxClient(
            base_url=settings.sandbox_runner_url,
            token=token,
            default_timeout=settings.sandbox_timeout_seconds,
        )
    else:
        active_runner = DockerSandboxRunner(
            image_name=settings.sandbox_image,
            default_timeout=settings.sandbox_timeout_seconds,
            runtime=settings.sandbox_runtime,
            mount_helpers=settings.sandbox_mount_helpers,
            require_digest=settings.sandbox_require_digest,
        )
    if not active_runner.is_docker_available():
        raise RuntimeError("Docker daemon or sandbox-runner is unavailable; eval/score.py requires live sandbox execution.")

    file_results: list[dict[str, Any]] = []
    for case in cases:
        base_llm = create_gemini_llm(settings) if active_mode == "live" else DeterministicEvalLLM()
        recorder = RecordingLLMProxy(base_llm)
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=active_runner,
            llm=recorder,
            settings=settings,
        )
        req = ConnectorGenerateRequest(
            tenant_id=f"eval-{case.filename[:2]}",
            source_name=case.source_name,
            target_name=case.target_name,
            source_schema=case.source_schema,
            target_schema=case.target_schema,
            sample_rows=case.sample_rows,
        )

        t0_case = time.perf_counter()
        try:
            resp = pipeline.run(req)
            file_totals, per_col = score_case_output(case=case, resp=resp)
            pii_leaks = scan_recorded_llm_requests(
                recorded_requests=recorder.recorded_requests,
                truth_dir=truth_dir,
            )
            first_try_pass = bool(resp.attempts == 1 and resp.status in {"verified", "verified_with_flags"})
            attempts_val = resp.attempts
            final_status_val = resp.status
            cache_hit_val = resp.cache_hit
            failure_classes_val = list(resp.metrics.failure_classes_per_attempt)
            tokens_val = resp.metrics.tokens.model_dump()
            latency_val = resp.metrics.latency_ms
            error_val = resp.error
        except LLMOutputInvalidError as exc:
            elapsed_case_ms = round((time.perf_counter() - t0_case) * 1000.0, 2)
            pii_leaks = scan_recorded_llm_requests(
                recorded_requests=recorder.recorded_requests,
                truth_dir=truth_dir,
            )
            total_cells_case = sum(len(case.target_schema) for _ in case.truth_rows)
            per_col = {
                t["name"]: {
                    "exact_match_cells": 0,
                    "total_cells": len(case.truth_rows),
                    "accuracy_pct": 0.0,
                    "wrong_cells": len(case.truth_rows),
                    "flagged_cells": 0,
                    "silent_loss_cells": len(case.truth_rows),
                }
                for t in case.target_schema
            }
            file_totals = {
                "total_cells": total_cells_case,
                "exact_match_cells": 0,
                "accuracy_pct": 0.0,
                "wrong_cells": total_cells_case,
                "flagged_cells": 0,
                "silent_loss_cells": total_cells_case,
            }
            first_try_pass = False
            attempts_val = exc.attempts
            final_status_val = "failed"
            cache_hit_val = False
            failure_classes_val = [
                ("none" if rec.passed else (rec.failure_class or rec.stage))
                for rec in exc.attempt_history
            ]
            tokens_val = dict(exc.token_usage)
            latency_val = elapsed_case_ms
            error_val = str(exc)

        file_results.append(
            {
                "file": case.filename,
                "final_status": final_status_val,
                "first_try_pass": first_try_pass,
                "attempts": attempts_val,
                "cache_hit": cache_hit_val,
                "failure_classes_per_attempt": failure_classes_val,
                "pii_leak_count": pii_leaks,
                "tokens": tokens_val,
                "latency_ms": latency_val,
                **file_totals,
                "columns": per_col,
                "error": error_val,
            }
        )

    total_cells = sum(f["total_cells"] for f in file_results)
    exact_match_cells = sum(f["exact_match_cells"] for f in file_results)
    wrong_cells = sum(f["wrong_cells"] for f in file_results)
    flagged_cells = sum(f["flagged_cells"] for f in file_results)
    silent_loss_cells = sum(f["silent_loss_cells"] for f in file_results)
    total_files = len(file_results)
    first_try_passes = sum(1 for f in file_results if f["first_try_pass"])
    files_verified = sum(1 for f in file_results if f["final_status"] in {"verified", "verified_with_flags"})
    total_attempts = sum(f["attempts"] for f in file_results)

    summary = {
        "total_files": total_files,
        "files_verified": files_verified,
        "first_try_passes": first_try_passes,
        "first_try_pass_rate_pct": round(100.0 * first_try_passes / max(1, total_files), 2),
        "avg_attempts": round(total_attempts / max(1, total_files), 2),
        "avg_retries": round(sum(max(0, f["attempts"] - 1) for f in file_results) / max(1, total_files), 2),
        "total_cells": total_cells,
        "exact_match_cells": exact_match_cells,
        "wrong_cells": wrong_cells,
        "flagged_cells": flagged_cells,
        "silent_loss_cells": silent_loss_cells,
        "overall_accuracy_pct": round(100.0 * exact_match_cells / max(1, total_cells), 2),
        "mean_file_accuracy_pct": round(
            sum(f["accuracy_pct"] for f in file_results) / max(1, total_files), 2
        ),
        "total_pii_leaks": sum(f["pii_leak_count"] for f in file_results),
        "total_llm_output_invalid": sum(
            1
            for f in file_results
            for fc in f["failure_classes_per_attempt"]
            if fc == "LLM_OUTPUT_INVALID"
        ),
        "total_prompt_tokens": sum(f["tokens"]["prompt_tokens"] for f in file_results),
        "total_completion_tokens": sum(f["tokens"]["completion_tokens"] for f in file_results),
        "total_tokens": sum(f["tokens"]["total_tokens"] for f in file_results),
        "total_latency_ms": round(sum(f["latency_ms"] for f in file_results), 2),
    }

    return {
        "schema_version": "1.0",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "mode": active_mode,
        "dataset_label": dataset_label,
        "seed": seed,
        "testset_dir": str(active_testset),
        "summary": summary,
        "files": file_results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run reproducible SyncForge messy_testset evaluation.")
    parser.add_argument(
        "--testset-dir",
        type=Path,
        default=REPO_ROOT / "messy_testset",
        help="Path to messy_testset directory (default: ./messy_testset).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional seed: regenerate hold-out dataset via gen.py without modifying ./messy_testset.",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "live", "deterministic"],
        default="auto",
        help="Evaluation LLM mode ('auto' uses live Gemini if GEMINI_API_KEY is valid, else deterministic inside live Docker).",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=REPO_ROOT / "eval" / "results.json",
        help="Path to write JSON results (default: eval/results.json).",
    )
    parser.add_argument(
        "--out-md",
        type=Path,
        default=REPO_ROOT / "eval" / "results.md",
        help="Path to write Markdown summary table (default: eval/results.md).",
    )
    args = parser.parse_args()

    report = run_evaluation(
        testset_dir=args.testset_dir,
        mode=args.mode,
        seed=args.seed,
    )
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    md = render_markdown_report(report)
    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.write_text(md, encoding="utf-8")

    print(md)
    if report["summary"]["total_pii_leaks"] > 0:
        print(f"ERROR: PII leaks detected ({report['summary']['total_pii_leaks']})!")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
