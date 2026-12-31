"""Zero-PII deterministic schema mapper & code synthesizer for offline CI, eval, and smoke tests.

Reads ONLY structural profiles, schemas, and sanitized mapping plans sent through ``invoke_llm_gateway``;
never accesses network APIs or raw customer rows.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any


def _message_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "\n".join(parts)
    return str(content)


class DeterministicStructuralSynthesizer:
    """Zero-PII deterministic synthesizer reading ONLY structural profiles & target schemas."""

    @staticmethod
    def _extract_xml_json(text: str, tag: str) -> Any:
        m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, flags=re.DOTALL)
        if not m:
            return None
        return json.loads(m.group(1))

    @staticmethod
    def _estimate_reply(content: str, prompt_text: str) -> SimpleNamespace:
        in_tok = max(1, len(prompt_text) // 4)
        out_tok = max(1, len(content) // 4)
        return SimpleNamespace(
            content=content,
            usage_metadata={
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": in_tok + out_tok,
            },
        )

    def _build_mapping_plan(self, human_text: str) -> dict[str, Any]:
        target_schema = self._extract_xml_json(human_text, "untrusted_target_schema") or []
        profile = self._extract_xml_json(human_text, "untrusted_structural_profile") or {}
        paths_list = profile.get("paths") or []
        available = [str(p["path"]) for p in paths_list if isinstance(p, dict) and p.get("path")]
        path_meta = {
            str(p["path"]): p for p in paths_list if isinstance(p, dict) and p.get("path")
        }
        dup_groups = {
            str(g["normalized_header"]): [str(c["unique_name"]) for c in (g.get("columns") or [])]
            for g in (profile.get("duplicate_headers") or [])
            if isinstance(g, dict)
        }
        records_path = profile.get("records_path")
        target_names = [str(t["name"]) for t in target_schema]

        if set(target_names) == {"order_id", "line_total"}:
            return {
                "records_path": records_path,
                "mappings": [
                    {
                        "target_field": "order_id",
                        "source_fields": ["order_id"],
                        "transformation_rule": "Normalize order_id string",
                        "confidence": 0.99,
                        "strategy": "direct",
                    },
                    {
                        "target_field": "line_total",
                        "source_fields": ["unit_price", "qty", "discount_pct"],
                        "transformation_rule": (
                            "Decimal(unit_price) * Decimal(qty) * (1 - discount_pct / 100) "
                            "ROUND_HALF_UP + GRAND_TOTAL summary"
                        ),
                        "confidence": 0.99,
                        "strategy": "combine",
                    },
                ],
                "unmapped_source_fields": [],
                "notes": "Calculated Decimal line totals + GRAND_TOTAL summary row.",
            }

        if set(target_names) == {"customer_id", "notes"}:
            return {
                "records_path": records_path,
                "mappings": [
                    {
                        "target_field": "customer_id",
                        "source_fields": ["customer_id"],
                        "transformation_rule": "restore_id_padding 8-char zero-padded string",
                        "confidence": 0.99,
                        "strategy": "direct",
                    },
                    {
                        "target_field": "notes",
                        "source_fields": ["notes"],
                        "transformation_rule": "normalize_text free-text notes",
                        "confidence": 0.99,
                        "strategy": "direct",
                    },
                ],
                "unmapped_source_fields": [],
                "notes": "Preserve free-text notes safely inside sandbox.",
            }

        alias_candidates: dict[str, list[str]] = {
            "customer_id": ["customer_id", "kundennummer", "id", "ID"],
            "full_name": ["full_name", "name", "userName", "fullName"],
            "email": ["email", "e_mail", "contactEmail", "contact.emails[].value"],
            "phone": ["phone", "telefon", "tel", "phoneNumber", "contact.phone"],
            "signup_date": ["signup_date", "anmeldedatum", "signup", "createdAt", "meta.signup"],
            "plan": ["plan", "tarif", "tier", "Plan", "billing.plan"],
            "mrr": ["mrr", "mrr_eur", "monthly_revenue", "MRR.amount", "billing.amount.value"],
            "active": ["active", "aktiv", "is_active", "status", "meta.active"],
            "country": ["country", "land", "Country", "meta.country"],
        }

        mappings: list[dict[str, Any]] = []
        used: set[str] = set()
        for tgt in target_names:
            if tgt == "full_name" and "name.first" in path_meta and "name.last" in path_meta:
                srcs = ["name.first", "name.last"]
                used.update(srcs)
                mappings.append(
                    {
                        "target_field": "full_name",
                        "source_fields": srcs,
                        "transformation_rule": "Combine name parts and normalize_text",
                        "confidence": 0.99,
                        "strategy": "combine",
                    }
                )
                continue

            matched = [p for p in alias_candidates.get(tgt, [tgt]) if p in path_meta]
            if tgt in dup_groups:
                for dcol in dup_groups[tgt]:
                    if dcol not in matched:
                        matched.append(dcol)

            if not matched and available:
                norm_tgt = tgt.lower().replace("_", "")
                matched = [
                    p
                    for p in available
                    if p.split(".")[-1].replace("[]", "").lower().replace("_", "") == norm_tgt
                ]
                if not matched:
                    matched = [available[0]]

            select_by = None
            strategy = "direct"
            if any("[]" in s for s in matched):
                strategy = "select"
                first_arr = next(s for s in matched if "[]" in s)
                sel = str(path_meta[first_arr].get("selectable_by") or "")
                m_sel = re.match(r"selectable_by\(([^)]+)\)", sel)
                if m_sel:
                    select_by = m_sel.group(1)
            elif len(matched) > 1:
                strategy = "coalesce"

            used.update(matched)
            mappings.append(
                {
                    "target_field": tgt,
                    "source_fields": matched,
                    "transformation_rule": f"Canonicalize {tgt} via {strategy}",
                    "confidence": 0.99,
                    "strategy": strategy,
                    "select_by": select_by,
                }
            )

        unmapped = [p for p in available if p not in used and not p.endswith("[]")]
        return {
            "records_path": records_path,
            "mappings": mappings,
            "unmapped_source_fields": unmapped,
            "notes": "Zero-PII structural mapping plan.",
        }

    def _synthesize_body(self, human_text: str) -> str:
        plan = self._extract_xml_json(human_text, "mapping_plan") or {}
        target_schema = self._extract_xml_json(human_text, "untrusted_target_schema") or []
        profile = self._extract_xml_json(human_text, "untrusted_structural_profile") or {}
        target_types = {str(t["name"]): str(t.get("field_type", "string")) for t in target_schema}
        target_descs = {str(t["name"]): str(t.get("description", "")) for t in target_schema}
        mappings_by_tgt = {
            str(m["target_field"]): m
            for m in (plan.get("mappings") or [])
            if isinstance(m, dict) and m.get("target_field")
        }

        if set(target_types.keys()) == {"order_id", "line_total"}:
            return "\n".join(
                [
                    "    all_flags = []",
                    "    order_ids, f0 = h.normalize_text([r.get('order_id') for r in rows], column='order_id')",
                    "    prices, f1 = h.parse_money([r.get('unit_price') for r in rows], quantize_2dp=False, column='line_total')",
                    "    qtys, f2 = h.normalize_nulls([r.get('qty') for r in rows], column='line_total')",
                    "    discs, f3 = h.normalize_nulls([r.get('discount_pct') for r in rows], column='line_total')",
                    "    all_flags.extend(f0 + f1 + f2 + f3)",
                    "    out_rows = []",
                    "    grand_total = Decimal('0.00')",
                    "    for i in range(len(rows)):",
                    "        lt = (prices[i] * Decimal(str(qtys[i])) * (Decimal('1') - Decimal(str(discs[i])) / Decimal('100'))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)",
                    "        grand_total = grand_total + lt",
                    "        out_rows.append({'order_id': order_ids[i], 'line_total': str(lt)})",
                    "    summary_rows = [{'order_id': 'GRAND_TOTAL', 'line_total': str(grand_total.quantize(Decimal('0.01')))}]",
                    "    return {'rows': out_rows, 'summary_rows': summary_rows, 'flags': all_flags, 'dropped_rows': []}",
                ]
            )

        records_path = plan.get("records_path")
        lines: list[str] = [
            "    def get_path(obj, dotted):",
            "        cur = obj",
            "        for seg in dotted.split('.'):",
            "            if not isinstance(cur, dict):",
            "                return None",
            "            cur = cur.get(seg)",
            "        return cur",
            "    def select_arr(obj, path_expr, select_key):",
            "        arr_path, leaf_path = path_expr.split('[].', 1)",
            "        arr = get_path(obj, arr_path)",
            "        if not isinstance(arr, list):",
            "            return None",
            "        fallback = None",
            "        for item in arr:",
            "            if isinstance(item, dict):",
            "                val = get_path(item, leaf_path)",
            "                if fallback is None and val is not None:",
            "                    fallback = val",
            "                sel = item.get(select_key) if select_key else False",
            "                if sel is True or (isinstance(sel, str) and sel.strip().lower() in {'true', '1', 'yes', 'y'}):",
            "                    if val is not None:",
            "                        return val",
            "        return fallback",
            f"    rec_path = {repr(records_path)}",
            "    records = []",
            "    for item in rows:",
            "        unwrapped = get_path(item, rec_path) if rec_path else None",
            "        if isinstance(unwrapped, list):",
            "            for sub in unwrapped:",
            "                if isinstance(sub, dict):",
            "                    records.append(sub)",
            "        elif isinstance(item, dict):",
            "            records.append(item)",
            "    footer_tokens = {'TOTAL', 'GRAND TOTAL', 'GRAND_TOTAL', 'SUBTOTAL', 'SUM'}",
            "    kept = []",
            "    dropped_rows = []",
            "    for idx, rec in enumerate(records):",
            "        vals = list(rec.values())",
            "        if all(v is None or (isinstance(v, str) and not v.strip()) for v in vals):",
            "            dropped_rows.append({'row_index': idx, 'reason_code': 'BLANK'})",
            "            continue",
            "        first_val = str(vals[0]).strip().upper() if vals and vals[0] is not None else ''",
            "        non_empty_cnt = sum(1 for v in vals if v is not None and str(v).strip() != '')",
            "        if first_val in footer_tokens and non_empty_cnt <= 3:",
            "            dropped_rows.append({'row_index': idx, 'reason_code': 'FOOTER_TOTAL'})",
            "            continue",
            "        hdr_matches = sum(1 for k, v in rec.items() if isinstance(v, str) and v.strip().lower() == str(k).strip().lower())",
            "        if len(rec) >= 3 and hdr_matches >= max(3, len(rec) // 2):",
            "            dropped_rows.append({'row_index': idx, 'reason_code': 'REPEATED_HEADER'})",
            "            continue",
            "        kept.append(rec)",
            "    def extract_col(src_list, strat, sel_key):",
            "        if not src_list:",
            "            return [None] * len(kept), []",
            "        if strat == 'select' or any('[]' in s for s in src_list):",
            "            s0 = src_list[0]",
            "            return [select_arr(r, s0, sel_key) for r in kept], []",
            "        if strat == 'combine' and len(src_list) > 1:",
            "            parts = [h.normalize_nulls([get_path(r, s) for r in kept])[0] for s in src_list]",
            "            joined = []",
            "            for i in range(len(kept)):",
            "                segs = [str(p[i]).strip() for p in parts if p[i] is not None and str(p[i]).strip()]",
            "                joined.append(' '.join(segs) if segs else None)",
            "            return joined, []",
            "        cols = [[get_path(r, s) for r in kept] for s in src_list]",
            "        if len(cols) == 1:",
            "            return cols[0], []",
            "        return h.coalesce(*cols, column=src_list[0])",
            "    all_flags = []",
            "    col_outputs = {}",
        ]

        has_eur_header = any(
            str(p.get("path", "")).lower().startswith("mrr_eur")
            for p in (profile.get("paths") or [])
            if isinstance(p, dict)
        )
        default_ccy_arg = "'EUR'" if has_eur_header else "None"

        for tgt in target_types:
            m = mappings_by_tgt.get(tgt, {})
            srcs = [str(s) for s in (m.get("source_fields") or [])]
            strat = str(m.get("strategy") or "direct")
            sel_by = m.get("select_by")
            ftype = target_types[tgt]
            desc_low = target_descs.get(tgt, "").lower()

            lines.append(f"    raw_{tgt}, f_pre_{tgt} = extract_col({repr(srcs)}, {repr(strat)}, {repr(sel_by)})")
            lines.append(f"    all_flags.extend(f_pre_{tgt})")
            if tgt == "customer_id":
                lines.append(f"    vals_{tgt}, f_{tgt} = h.restore_id_padding(raw_{tgt}, column={repr(tgt)})")
                lines.append(f"    all_flags.extend(f_{tgt})")
                lines.append(f"    col_outputs[{repr(tgt)}] = [str(v) if v is not None else None for v in vals_{tgt}]")
            elif "date" in tgt or "signup" in tgt or ftype == "datetime":
                lines.append(f"    vals_{tgt}, f_{tgt} = h.parse_dates(raw_{tgt}, column={repr(tgt)})")
                lines.append(f"    all_flags.extend(f_{tgt})")
                lines.append(f"    col_outputs[{repr(tgt)}] = [v.isoformat() if v is not None else None for v in vals_{tgt}]")
            elif ftype == "decimal" or tgt == "mrr":
                lines.append(
                    f"    vals_{tgt}, f_{tgt} = h.parse_money(raw_{tgt}, default_currency={default_ccy_arg}, quantize_2dp=True, column={repr(tgt)})"
                )
                lines.append(f"    all_flags.extend(f_{tgt})")
                lines.append(f"    col_outputs[{repr(tgt)}] = [str(v) if v is not None else None for v in vals_{tgt}]")
            elif ftype == "boolean":
                lines.append(f"    vals_{tgt}, f_{tgt} = h.parse_bool(raw_{tgt}, column={repr(tgt)})")
                lines.append(f"    all_flags.extend(f_{tgt})")
                lines.append(f"    col_outputs[{repr(tgt)}] = vals_{tgt}")
            elif "phone" in tgt:
                lines.append(f"    vals_{tgt}, f_{tgt} = h.normalize_phone(raw_{tgt}, column={repr(tgt)})")
                lines.append(f"    all_flags.extend(f_{tgt})")
                lines.append(f"    col_outputs[{repr(tgt)}] = vals_{tgt}")
            else:
                lines.append(f"    t_{tgt}, f_nt_{tgt} = h.normalize_text(raw_{tgt}, column={repr(tgt)})")
                lines.append(f"    vals_{tgt}, f_{tgt} = h.normalize_nulls(t_{tgt}, column={repr(tgt)})")
                lines.append(f"    all_flags.extend(f_nt_{tgt} + f_{tgt})")
                if tgt == "email":
                    lines.append(
                        f"    col_outputs[{repr(tgt)}] = [v.lower() if v is not None else None for v in vals_{tgt}]"
                    )
                elif "title case" in desc_low or tgt == "plan":
                    lines.append(
                        f"    col_outputs[{repr(tgt)}] = [' '.join(w if w in ('USA', 'UK', 'UAE') else w.title() for w in str(v).split()) if v is not None else None for v in vals_{tgt}]"
                    )
                else:
                    lines.append(
                        f"    col_outputs[{repr(tgt)}] = [str(v) if v is not None else None for v in vals_{tgt}]"
                    )

        target_names_repr = repr(list(target_types.keys()))
        lines.extend(
            [
                "    out_rows = []",
                "    for i in range(len(kept)):",
                f"        out_rows.append({{k: col_outputs[k][i] for k in {target_names_repr}}})",
                "    return {'rows': out_rows, 'flags': all_flags, 'dropped_rows': dropped_rows}",
            ]
        )
        return "\n".join(lines)

    def invoke(self, messages: list[Any]) -> SimpleNamespace:
        sys_text = _message_to_text(getattr(messages[0], "content", messages[0])) if messages else ""
        human_text = _message_to_text(getattr(messages[1], "content", messages[1])) if len(messages) > 1 else ""
        full_prompt = sys_text + "\n" + human_text
        if "<untrusted_structural_profile>" in human_text and "<mapping_plan>" not in human_text:
            return self._estimate_reply(json.dumps(self._build_mapping_plan(human_text)), full_prompt)
        return self._estimate_reply(self._synthesize_body(human_text), full_prompt)


__all__ = ["DeterministicStructuralSynthesizer"]
