#!/usr/bin/env python3
"""Compare two SyncForge eval results JSON files and enforce accuracy regression bounds."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


def compare_reports(
    baseline: dict[str, Any],
    new: dict[str, Any],
    *,
    max_drop: float = 1.0,
) -> tuple[bool, str, dict[str, Any]]:
    """Compute per-file and overall deltas and check whether accuracy stayed within threshold."""
    base_files = {f["file"]: f for f in baseline.get("files", [])}
    new_files = {f["file"]: f for f in new.get("files", [])}
    ordered_names = list(dict.fromkeys([*base_files.keys(), *new_files.keys()]))

    rows_md: list[str] = [
        "| File | Baseline Acc % | New Acc % | Delta (pp) | Base Status | New Status | Base Att | New Att | PII Leaks | Token Delta |",
        "|---|---:|---:|---:|---|---|---:|---:|---:|---:|",
    ]

    per_file_deltas: list[dict[str, Any]] = []
    for fname in ordered_names:
        bf = base_files.get(fname, {})
        nf = new_files.get(fname, {})
        b_acc = float(bf.get("accuracy_pct", 0.0))
        n_acc = float(nf.get("accuracy_pct", 0.0))
        delta = round(n_acc - b_acc, 2)
        b_tok = int((bf.get("tokens") or {}).get("total_tokens", 0))
        n_tok = int((nf.get("tokens") or {}).get("total_tokens", 0))
        t_delta = n_tok - b_tok
        pii = int(nf.get("pii_leak_count", 0))

        per_file_deltas.append(
            {
                "file": fname,
                "baseline_accuracy_pct": b_acc,
                "new_accuracy_pct": n_acc,
                "delta_pp": delta,
                "baseline_status": bf.get("final_status", "missing"),
                "new_status": nf.get("final_status", "missing"),
                "pii_leak_count": pii,
                "token_delta": t_delta,
            }
        )
        rows_md.append(
            f"| `{fname}` | {b_acc:.2f}% | {n_acc:.2f}% | {delta:+.2f} | "
            f"`{bf.get('final_status', 'missing')}` | `{nf.get('final_status', 'missing')}` | "
            f"{bf.get('attempts', 0)} | {nf.get('attempts', 0)} | {pii} | {t_delta:+,} |"
        )

    b_sum = baseline.get("summary", {})
    n_sum = new.get("summary", {})
    b_overall = float(b_sum.get("overall_accuracy_pct", 0.0))
    n_overall = float(n_sum.get("overall_accuracy_pct", 0.0))
    overall_delta = round(n_overall - b_overall, 2)
    b_mean = float(b_sum.get("mean_file_accuracy_pct", 0.0))
    n_mean = float(n_sum.get("mean_file_accuracy_pct", 0.0))
    mean_delta = round(n_mean - b_mean, 2)
    new_pii = int(n_sum.get("total_pii_leaks", 0))

    passed = (overall_delta >= -abs(max_drop)) and (new_pii == 0)

    header = [
        "# SyncForge Evaluation Delta Report",
        "",
        f"- **Baseline Overall Accuracy:** {b_overall:.2f}% (`{baseline.get('dataset_label', 'unknown')}` / `{baseline.get('mode', 'unknown')}`)",
        f"- **New Overall Accuracy:** {n_overall:.2f}% (`{new.get('dataset_label', 'unknown')}` / `{new.get('mode', 'unknown')}`)",
        f"- **Overall Delta:** **{overall_delta:+.2f} pp** (allowed drop: <= {abs(max_drop):.2f} pp)",
        f"- **Mean File Accuracy Delta:** {mean_delta:+.2f} pp",
        f"- **New PII Leaks:** {new_pii}",
        f"- **Gate Result:** {'PASS' if passed else 'FAIL'}",
        "",
        *rows_md,
        "",
    ]
    return passed, "\n".join(header), {
        "passed": passed,
        "overall_delta_pp": overall_delta,
        "mean_file_delta_pp": mean_delta,
        "max_allowed_drop_pp": abs(max_drop),
        "new_pii_leaks": new_pii,
        "per_file": per_file_deltas,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare two SyncForge eval results JSON files.")
    parser.add_argument("baseline", type=Path, help="Path to baseline results.json")
    parser.add_argument("new", type=Path, help="Path to new results.json")
    parser.add_argument(
        "--max-drop",
        type=float,
        default=1.0,
        help="Maximum allowed percentage-point drop in overall accuracy before exiting 1 (default: 1.0).",
    )
    args = parser.parse_args()

    baseline_data = json.loads(args.baseline.read_text(encoding="utf-8"))
    new_data = json.loads(args.new.read_text(encoding="utf-8"))

    passed, text_report, _ = compare_reports(
        baseline_data,
        new_data,
        max_drop=args.max_drop,
    )
    print(text_report)
    if not passed:
        print(
            f"[FAIL] Accuracy regression gate failed (max allowed drop={args.max_drop:.2f} pp, pii leaks={new_data.get('summary', {}).get('total_pii_leaks', 0)}).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
