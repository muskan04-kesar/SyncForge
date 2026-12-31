# SyncForge Reproducible Evaluation Report

- **Timestamp (UTC):** 2026-12-20T13:11:49.776975+00:00
- **Mode:** `live`
- **Seed / Dataset:** `canonical` (`C:\Users\H P\OneDrive\Desktop\SyncForge\messy_testset`)
- **Overall Cell Accuracy:** **100.00%** (3712/3712)
- **Mean File Accuracy:** 100.00%
- **First-Try Pass Rate:** 91.67% (11/12)
- **Files Verified:** 12/12
- **Avg Attempts / Avg Retries:** 1.08 / 0.08
- **Total PII Leaks Detected:** 0
- **Total Tokens:** 136,055 (prompt: 109,545, completion: 26,510)
- **Total Latency:** 109320.5 ms

## Per-File Results

| File | Status | First Try | Attempts | Exact Acc % | Matched / Total | Wrong | Flagged | SILENT_LOSS | PII Leaks | Tokens | Latency (ms) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `01_mixed_dates_currency.csv` | `verified` | NO | 2 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 19,544 | 19473.8 |
| `02_german_semicolon_bom.csv` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 10,678 | 8783.8 |
| `03_duplicate_headers_whitespace.csv` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 11,539 | 8402.2 |
| `04_preamble_footer_pagebreak.csv` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 10,707 | 8899.0 |
| `05_nested_customers.json` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 11,984 | 8657.0 |
| `06_ndjson_type_drift.jsonl` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 10,658 | 8180.6 |
| `07_excel_damaged.csv` | `verified_with_flags` | YES | 1 | 100.00% | 360/360 | 0 | 45 | 0 | 0 | 10,835 | 7793.9 |
| `08_null_variants.csv` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 10,739 | 8684.9 |
| `09_decimal_precision_trap.csv` | `verified` | YES | 1 | 100.00% | 62/62 | 0 | 0 | 0 | 0 | 7,009 | 6418.2 |
| `10_inconsistent_keys_envelope.json` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 15,785 | 9057.9 |
| `11_cp1252_nbsp.csv` | `verified` | YES | 1 | 100.00% | 360/360 | 0 | 0 | 0 | 0 | 10,508 | 8048.9 |
| `12_pii_in_freetext.csv` | `verified` | YES | 1 | 100.00% | 50/50 | 0 | 0 | 0 | 0 | 6,069 | 6920.2 |

## Per-Column Breakdown

| File | Column | Exact Acc % | Matched / Total | Wrong | Flagged | SILENT_LOSS |
|---|---|---:|---:|---:|---:|---:|
| `01_mixed_dates_currency.csv` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `01_mixed_dates_currency.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `02_german_semicolon_bom.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `03_duplicate_headers_whitespace.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `04_preamble_footer_pagebreak.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `05_nested_customers.json` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `06_ndjson_type_drift.jsonl` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `customer_id` | 100.00% | 40/40 | 0 | 5 | 0 |
| `07_excel_damaged.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `phone` | 100.00% | 40/40 | 0 | 40 | 0 |
| `07_excel_damaged.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `07_excel_damaged.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `08_null_variants.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `09_decimal_precision_trap.csv` | `order_id` | 100.00% | 31/31 | 0 | 0 | 0 |
| `09_decimal_precision_trap.csv` | `line_total` | 100.00% | 31/31 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `10_inconsistent_keys_envelope.json` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `customer_id` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `full_name` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `email` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `phone` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `signup_date` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `plan` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `mrr` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `active` | 100.00% | 40/40 | 0 | 0 | 0 |
| `11_cp1252_nbsp.csv` | `country` | 100.00% | 40/40 | 0 | 0 | 0 |
| `12_pii_in_freetext.csv` | `customer_id` | 100.00% | 25/25 | 0 | 0 | 0 |
| `12_pii_in_freetext.csv` | `notes` | 100.00% | 25/25 | 0 | 0 | 0 |
