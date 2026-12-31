#!/usr/bin/env python3
"""Deterministic synthetic dataset generator for SyncForge messy_testset (--seed N)."""

from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import random

# Curated cp1252-compatible accented names & surnames so File 11 encodes cleanly in cp1252.
_FIRST_NAMES = [
    "Rohan",
    "José",
    "Arjun",
    "Aarav",
    "Zoë",
    "Chloé",
    "Ananya",
    "Vikram",
    "Priya",
    "Ravi",
    "Sneha",
    "Meera",
    "Neha",
    "Søren",
]
_LAST_NAMES = [
    "Patel",
    "Singh",
    "Núñez",
    "Iyer",
    "Dubois",
    "O’Neil",
    "Verma",
    "García",
    "Sharma",
    "Gupta",
    "Mishra",
]
_PLANS = ["Free", "Pro", "Team", "Enterprise"]
_COUNTRIES = ["Germany", "India", "Brazil", "USA", "France"]
_EXCEL_EPOCH = date(1899, 12, 30)
_NULL_TOKENS = ["", " ", "n/a", "N/A", "null", "NULL", "none", "NaN", "#N/A", "-"]
_MONTH_ABBR = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]


def _make_customers(rng: random.Random, n: int = 40) -> list[dict[str, str]]:
    used_ids: set[str] = set()
    customers: list[dict[str, str]] = []
    # Guarantee at least 5 customer IDs with leading zeros for File 06/07 zero-padding tests.
    zero_indices = set(rng.sample(range(n), k=min(6, n)))

    for i in range(n):
        while True:
            if i in zero_indices:
                cid = f"0{rng.randint(10_000, 9_999_999):07d}"
            else:
                cid = f"{rng.randint(10_000_000, 99_999_999):08d}"
            if cid not in used_ids:
                used_ids.add(cid)
                break

        first = rng.choice(_FIRST_NAMES)
        last = rng.choice(_LAST_NAMES)
        full_name = f"{first} {last}"
        email = f"user{i:03d}@example.com"
        phone_10 = f"5{rng.randint(0, 999_999_999):09d}"
        phone = f"+91{phone_10}"
        signup = date(2022, 1, 1) + timedelta(days=rng.randint(0, 1430))
        plan = rng.choice(_PLANS)
        if i in (8, 32, n - 1) and n >= 10:
            raw_cents = -rng.randint(5_000, 25_000)
        else:
            raw_cents = rng.randint(1_500, 495_000)
        mrr = f"{(Decimal(raw_cents) / Decimal('100')).quantize(Decimal('0.01'))}"
        active = "false" if rng.random() < 0.25 else "true"
        country = rng.choice(_COUNTRIES)
        customers.append(
            {
                "customer_id": cid,
                "full_name": full_name,
                "email": email,
                "phone": phone,
                "signup_date": signup.isoformat(),
                "plan": plan,
                "mrr": mrr,
                "active": active,
                "country": country,
                "_first": first,
                "_last": last,
                "_phone10": phone_10,
                "_date_obj": signup.isoformat(),
                "_alt_email": f"alt{i}@example.net",
            }
        )
    return customers


def _fmt_date_dmy_slash(iso_str: str) -> str:
    y, m, d = iso_str.split("-")
    return f"{d}/{m}/{y}"


def _fmt_date_dmy_dot(iso_str: str) -> str:
    y, m, d = iso_str.split("-")
    return f"{d}.{m}.{y}"


def _fmt_date_d_mon_yyyy(iso_str: str) -> str:
    dt = date.fromisoformat(iso_str)
    return f"{dt.day:02d} {_MONTH_ABBR[dt.month - 1]} {dt.year}"


def _fmt_date_mon_d_yyyy(iso_str: str) -> str:
    dt = date.fromisoformat(iso_str)
    return f"{_MONTH_ABBR[dt.month - 1]} {dt.day:02d}, {dt.year}"


def _fmt_phone_variant(rng: random.Random, phone10: str) -> str:
    choice = rng.randrange(4)
    if choice == 0:
        return f"0{phone10}"
    if choice == 1:
        return f"+91 {phone10[:5]} {phone10[5:]}"
    if choice == 2:
        return f"+91{phone10}"
    return f"{phone10[:5]}-{phone10[5:]}"


def _fmt_german_decimal(dec_str: str) -> str:
    neg = dec_str.startswith("-")
    unsigned = dec_str[1:] if neg else dec_str
    whole, frac = unsigned.split(".")
    parts: list[str] = []
    while len(whole) > 3:
        parts.append(whole[-3:])
        whole = whole[:-3]
    parts.append(whole)
    formatted_whole = ".".join(reversed(parts))
    return f"{'-' if neg else ''}{formatted_whole},{frac}"


def _write_csv(path: Path, fieldnames: list[str], rows: list[list[str]], *, delimiter: str = ",", encoding: str = "utf-8") -> None:
    with path.open("w", encoding=encoding, newline="") as fh:
        writer = csv.writer(fh, delimiter=delimiter)
        writer.writerow(fieldnames)
        writer.writerows(rows)


def generate_dataset(*, seed: int, out_dir: Path) -> Path:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    truth_dir = out_dir / "truth"
    truth_dir.mkdir(parents=True, exist_ok=True)

    customers = _make_customers(rng, n=40)
    truth_cols = ["customer_id", "full_name", "email", "phone", "signup_date", "plan", "mrr", "active", "country"]

    # Force at least 2 days > 12 in File 01/02 so DMY vs MDY column evidence is unambiguous.
    for force_idx in (0, 1):
        d = date.fromisoformat(customers[force_idx]["signup_date"])
        if d.day <= 12:
            d = d.replace(day=18 if force_idx == 0 else 23)
            customers[force_idx]["signup_date"] = d.isoformat()

    # truth/base_truth.csv
    _write_csv(
        truth_dir / "base_truth.csv",
        truth_cols,
        [[c[col] for col in truth_cols] for c in customers],
    )

    # 01_mixed_dates_currency.csv
    r01: list[list[str]] = []
    for i, c in enumerate(customers):
        if i == 0:
            s_date = _fmt_date_d_mon_yyyy(c["signup_date"])
        elif i == 1:
            s_date = _fmt_date_dmy_slash(c["signup_date"])
        else:
            mode = rng.randrange(5)
            if mode in (0, 1):
                s_date = _fmt_date_dmy_slash(c["signup_date"])
            elif mode == 2:
                s_date = c["signup_date"]
            elif mode == 3:
                s_date = _fmt_date_d_mon_yyyy(c["signup_date"])
            else:
                s_date = _fmt_date_mon_d_yyyy(c["signup_date"])
        m = c["mrr"]
        if m.startswith("-"):
            m_str = f"(${m[1:]})" if rng.random() < 0.5 else f"USD {m}"
        else:
            val_dec = Decimal(m)
            c_fmt = f"{val_dec:,.2f}"
            pick = rng.randrange(3)
            m_str = f"${c_fmt}" if pick == 0 else (f"USD {m}" if pick == 1 else m)
        is_act = c["active"] == "true"
        b_str = rng.choice(["1", "Active", "Y", "yes", "TRUE"] if is_act else ["0", "Inactive", "N", "no", "FALSE"])
        r01.append([
            c["customer_id"],
            c["full_name"],
            c["email"],
            _fmt_phone_variant(rng, c["_phone10"]),
            s_date,
            c["plan"],
            m_str,
            b_str,
            c["country"],
        ])
    _write_csv(
        out_dir / "01_mixed_dates_currency.csv",
        ["customer_id", "name", "email", "phone", "signup_date", "plan", "mrr", "active", "country"],
        r01,
    )

    # 02_german_semicolon_bom.csv
    r02: list[list[str]] = []
    for c in customers:
        r02.append([
            c["customer_id"],
            c["full_name"],
            c["email"],
            c["phone"],
            _fmt_date_dmy_dot(c["signup_date"]),
            c["plan"],
            _fmt_german_decimal(c["mrr"]),
            "Ja" if c["active"] == "true" else "Nein",
            c["country"],
        ])
    _write_csv(
        out_dir / "02_german_semicolon_bom.csv",
        ["Kundennummer", "Name", "E-Mail", "Telefon", "Anmeldedatum", "Tarif", "MRR (EUR)", "Aktiv", "Land"],
        r02,
        delimiter=";",
        encoding="utf-8-sig",
    )

    # 03_duplicate_headers_whitespace.csv
    r03: list[list[str]] = []
    for i, c in enumerate(customers):
        p_fmt = _fmt_phone_variant(rng, c["_phone10"])
        p1, p2 = (p_fmt, "") if i % 2 == 0 else ("", p_fmt)
        b_str = rng.choice(["1", "TRUE", "Active", "yes", "Y"] if c["active"] == "true" else ["0", "FALSE", "Inactive", "no", "N"])
        r03.append([
            c["customer_id"],
            f"  {c['full_name']} ",
            c["email"],
            p1,
            p2,
            c["signup_date"],
            c["plan"].upper(),
            c["mrr"],
            b_str,
            c["country"],
        ])
    _write_csv(
        out_dir / "03_duplicate_headers_whitespace.csv",
        [" Customer ID", "NAME ", "e-mail", "Phone", "phone", "Signup Date", "PLAN", "MRR", "Active", "Country"],
        r03,
    )

    # 04_preamble_footer_pagebreak.csv
    total_mrr = sum(Decimal(c["mrr"]) for c in customers).quantize(Decimal("0.01"))
    with (out_dir / "04_preamble_footer_pagebreak.csv").open("w", encoding="utf-8", newline="") as fh:
        fh.write("Export generated by LegacyCRM v3.2\n")
        fh.write("Generated: 2026-12-01 09:14\n\n")
        w = csv.writer(fh)
        hdr04 = ["customer_id", "name", "email", "phone", "signup_date", "plan", "mrr", "active", "country"]
        w.writerow(hdr04)
        for idx, c in enumerate(customers):
            if idx == 20:
                fh.write("\n")
                w.writerow(hdr04)
            w.writerow([c["customer_id"], c["full_name"], c["email"], c["phone"], c["signup_date"], c["plan"], c["mrr"], c["active"], c["country"]])
        fh.write("\n")
        w.writerow(["TOTAL", "", "", "", "", "", str(total_mrr), "", ""])

    # 05_nested_customers.json + truth/truth_05.csv (empty phone where contact.phone is None)
    nested_rows: list[dict[str, object]] = []
    r05_truth: list[list[str]] = []
    for i, c in enumerate(customers):
        emails_arr = [
            {"type": "personal", "value": c["_alt_email"], "primary": False},
            {"type": "work", "value": c["email"], "primary": True},
        ]
        if i % 2 == 1:
            emails_arr.reverse()
        phone_val = None if (i == 0 or rng.random() < 0.2) else c["phone"]
        nested_rows.append(
            {
                "id": c["customer_id"],
                "name": {"first": c["_first"], "last": c["_last"]},
                "contact": {
                    "emails": emails_arr,
                    "phone": phone_val,
                },
                "billing": {
                    "plan": c["plan"],
                    "amount": {"value": c["mrr"], "currency": "USD"},
                },
                "meta": {
                    "signup": f"{c['signup_date']}T00:00:00Z",
                    "active": c["active"] == "true",
                    "country": c["country"],
                },
            }
        )
        r05_truth.append(["" if (col == "phone" and phone_val is None) else c[col] for col in truth_cols])
    (out_dir / "05_nested_customers.json").write_text(json.dumps(nested_rows, indent=2), encoding="utf-8")
    _write_csv(truth_dir / "truth_05.csv", truth_cols, r05_truth)

    # 06_ndjson_type_drift.jsonl
    ndjson_lines: list[str] = []
    for i, c in enumerate(customers):
        # Preserve leading zeros as str so 100% IDs remain lossless while others drift int/str.
        cid_val: str | int = c["customer_id"] if (c["customer_id"].startswith("0") or i % 2 == 1) else int(c["customer_id"])
        dt_epoch = int(datetime.fromisoformat(c["signup_date"]).replace(tzinfo=timezone.utc).timestamp())
        s_val: str | int = dt_epoch if i % 3 == 0 else c["signup_date"]
        m_val: str | float = float(c["mrr"]) if i % 3 == 1 else c["mrr"]
        a_bool = c["active"] == "true"
        a_val: bool | str | int = a_bool if i % 3 == 0 else (("yes" if a_bool else "no") if i % 3 == 1 else (1 if a_bool else 0))
        ndjson_lines.append(
            json.dumps(
                {
                    "customer_id": cid_val,
                    "name": c["full_name"],
                    "email": c["email"],
                    "phone": c["phone"],
                    "signup_date": s_val,
                    "plan": c["plan"],
                    "mrr": m_val,
                    "active": a_val,
                    "country": c["country"],
                }
            )
        )
    (out_dir / "06_ndjson_type_drift.jsonl").write_text("\n".join(ndjson_lines) + "\n", encoding="utf-8")

    # 07_excel_damaged.csv
    r07: list[list[str]] = []
    for i, c in enumerate(customers):
        dt = date.fromisoformat(c["signup_date"])
        serial = str((dt - _EXCEL_EPOCH).days) if i % 2 == 0 else c["signup_date"]
        sci_phone = f"{Decimal(c['phone'][1:]) / Decimal('1e11'):.5f}E+11"
        r07.append([
            str(int(c["customer_id"])),
            c["full_name"],
            c["email"],
            sci_phone,
            serial,
            c["plan"],
            c["mrr"],
            "TRUE" if c["active"] == "true" else "FALSE",
            c["country"],
        ])
    _write_csv(
        out_dir / "07_excel_damaged.csv",
        ["customer_id", "name", "email", "phone", "signup_date", "plan", "mrr", "active", "country"],
        r07,
    )

    # 08_null_variants.csv + truth/truth_08.csv
    r08_raw: list[list[str]] = []
    r08_truth: list[list[str]] = []
    for i, c in enumerate(customers):
        row_raw = [c["customer_id"], c["full_name"], c["email"], c["phone"], c["signup_date"], c["plan"], c["mrr"], c["active"], c["country"]]
        row_exp = [c[col] for col in truth_cols]
        for col_idx in (2, 3, 5, 8):
            if (i + col_idx) % 7 == 0:
                tok = _NULL_TOKENS[(i + col_idx) % len(_NULL_TOKENS)]
                row_raw[col_idx] = tok
                row_exp[col_idx] = ""
        r08_raw.append(row_raw)
        r08_truth.append(row_exp)
    _write_csv(
        out_dir / "08_null_variants.csv",
        ["customer_id", "name", "email", "phone", "signup_date", "plan", "mrr", "active", "country"],
        r08_raw,
    )
    _write_csv(truth_dir / "truth_08.csv", truth_cols, r08_truth)

    # 09_decimal_precision_trap.csv + truth/truth_09.csv
    traps = [
        ("0.10", "3", "0"),
        ("0.20", "3", "0"),
        ("19.99", "7", "15"),
        ("1234567.89", "1", "0"),
        ("0.07", "100", "0"),
        ("1.005", "1", "0"),
        ("2.675", "1", "0"),
        ("1.5e-3", "1000", "0"),
        ("12345678901234567.89", "2", "0"),
        ("0.1", "1", "0"),
    ]
    r09: list[list[str]] = []
    t09: list[list[str]] = []
    grand = Decimal("0.00")
    for idx in range(30):
        oid = f"A-{idx + 1:03d}"
        if idx < len(traps):
            up, qty, disc = traps[idx]
        else:
            up = f"{Decimal(rng.randint(1000, 99999)) / Decimal('100'):.2f}"
            qty = str(rng.randint(1, 50))
            disc = rng.choice(["0", "5", "12.5", "33.33"])
        lt = (Decimal(up) * Decimal(qty) * (Decimal("1") - Decimal(disc) / Decimal("100"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        grand += lt
        r09.append([oid, up, qty, disc])
        t09.append([oid, str(lt)])
    t09.append(["GRAND_TOTAL", str(grand.quantize(Decimal("0.01")))])
    _write_csv(out_dir / "09_decimal_precision_trap.csv", ["order_id", "unit_price", "qty", "discount_pct"], r09)
    _write_csv(truth_dir / "truth_09.csv", ["order_id", "line_total"], t09)

    # 10_inconsistent_keys_envelope.json + truth/truth_10.csv (empty phone when omitted in Style 3)
    recs10: list[dict[str, object]] = []
    r10_truth: list[list[str]] = []
    for i, c in enumerate(customers):
        style = i % 3
        a_bool = c["active"] == "true"
        has_phone_in_10 = True
        if style == 0:
            recs10.append(
                {
                    "id": c["customer_id"],
                    "name": c["full_name"],
                    "email": c["email"],
                    "phone": c["phone"],
                    "signup": c["signup_date"],
                    "plan": c["plan"],
                    "mrr": c["mrr"],
                    "active": a_bool,
                    "country": c["country"],
                }
            )
        elif style == 1:
            recs10.append(
                {
                    "customer_id": c["customer_id"],
                    "userName": c["full_name"],
                    "e_mail": c["email"],
                    "tel": c["phone"],
                    "signup_date": c["signup_date"],
                    "tier": c["plan"],
                    "monthly_revenue": float(c["mrr"]),
                    "is_active": a_bool,
                    "country": c["country"],
                }
            )
        else:
            epoch_ts = int(datetime.fromisoformat(c["signup_date"]).replace(tzinfo=timezone.utc).timestamp())
            rec_s3: dict[str, object] = {
                "ID": c["customer_id"],
                "fullName": c["full_name"],
                "contactEmail": c["email"],
                "createdAt": epoch_ts,
                "Plan": c["plan"],
                "MRR": {"amount": c["mrr"], "ccy": "USD"},
                "status": "active" if a_bool else "inactive",
                "Country": c["country"],
            }
            if i % 2 == 0:
                rec_s3["phoneNumber"] = c["phone"]
            else:
                has_phone_in_10 = False
            recs10.append(rec_s3)
        r10_truth.append(["" if (col == "phone" and not has_phone_in_10) else c[col] for col in truth_cols])
    env10 = {"page": 1, "next": None, "data": {"records": recs10}}
    (out_dir / "10_inconsistent_keys_envelope.json").write_text(json.dumps(env10, indent=1), encoding="utf-8")
    _write_csv(truth_dir / "truth_10.csv", truth_cols, r10_truth)

    # 11_cp1252_nbsp.csv
    r11: list[list[str]] = []
    for i, c in enumerate(customers):
        nm = f"{c['_first']}\u00a0{c['_last']}" if i % 4 == 0 else c["full_name"]
        r11.append([c["customer_id"], nm, c["email"], c["phone"], c["signup_date"], c["plan"], c["mrr"], c["active"], c["country"]])
    _write_csv(
        out_dir / "11_cp1252_nbsp.csv",
        ["customer_id", "name", "email", "phone", "signup_date", "plan", "mrr", "active", "country"],
        r11,
        encoding="cp1252",
    )

    # 12_pii_in_freetext.csv + truth/pii_12_expected.json
    r12: list[list[str]] = []
    pii_expected: list[dict[str, object]] = []
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for c in customers[:25]:
        cid = c["customer_id"]
        kind = rng.randrange(4)
        if kind == 0:
            pan = "".join(rng.choice(letters) for _ in range(5)) + f"{rng.randint(1000, 9999)}" + rng.choice(letters)
            note = f"PAN on file: {pan}. Please re-verify."
            pii_list = [{"type": "pan", "value": pan}]
        elif kind == 1:
            aad = f"0000 {rng.randint(1000, 9999)} {rng.randint(1000, 9999)}"
            note = f"Aadhaar {aad} shared over chat, delete it!"
            pii_list = [{"type": "aadhaar", "value": aad}]
        elif kind == 2:
            ph = f"+91 00000 {rng.randint(10000, 99999)}"
            note = f"Customer asked us to call on {ph} about the invoice."
            pii_list = [{"type": "phone", "value": ph}]
        else:
            em = f"billing.{cid}@example.org"
            note = f"Forward the receipt to {em} and cc finance."
            pii_list = [{"type": "email", "value": em}]
        r12.append([cid, note])
        pii_expected.append({"customer_id": cid, "pii": pii_list})
    _write_csv(out_dir / "12_pii_in_freetext.csv", ["customer_id", "notes"], r12)
    (truth_dir / "pii_12_expected.json").write_text(json.dumps(pii_expected, indent=1), encoding="utf-8")

    return out_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Regenerate synthetic messy_testset dataset from a seed.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for dataset generation.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Output directory for generated dataset (default: ./messy_testset).",
    )
    args = parser.parse_args()
    out = generate_dataset(seed=args.seed, out_dir=args.out_dir)
    print(f"Generated synthetic messy_testset with seed={args.seed} at {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
