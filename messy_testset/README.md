# Messy test suite

All data is synthetic. Phone numbers use an invalid Indian mobile prefix, Aadhaar-style numbers start with 0000,
emails use example.com/.org/.net, so nothing maps to a real person.

`truth/base_truth.csv` is the base customer table for files 01-04, 06, 07, 11 (40 customers). Per-file truth files (`truth/truth_05.csv`, `truth/truth_08.csv`, `truth/truth_09.csv`, `truth/truth_10.csv`) override the base key when source cells are intentionally omitted/null or use a separate schema, and `truth/pii_12_expected.json` lists free-text PII for file 12.
Canonical form: ISO dates, E.164 phones, Decimal strings with 2dp, active = true/false, ids as 8-char zero-padded strings.

| File | Traps | Expected behaviour |
|---|---|---|
| 01 | Mixed date formats (dd/mm dominant), $, USD, (negative) parentheses, phone styles, 5 boolean spellings | Column-level date inference, exact Decimals |
| 02 | UTF-8 BOM, `;` delimiter, `1.234,56` decimals, German headers, Ja/Nein | Detect dialect, map German schema |
| 03 | Header whitespace/case, two `phone` columns (one empty per row), padded values | Coalesce duplicates, trim |
| 04 | Preamble lines, repeated header mid-file, blank lines, TOTAL footer | Drop non-data rows; never load footer as a customer |
| 05 | Nested names, email array with `primary` flag, nested amount, null phone | Pick primary email, join name parts, keep missing phones null (`truth/truth_05.csv`) |
| 06 | NDJSON; id int vs str; mrr float vs str; bool as true/"yes"/1; ISO vs epoch dates | Normalise types; re-pad ids to 8 chars |
| 07 | Excel damage: ids lose leading zeros, phones in `9.15432E+11`, dates as serials | Convert serials; FLAG phones as lossy rather than silently inventing digits |
| 08 | 10 different null tokens | All become empty/NULL (`truth/truth_08.csv`) |
| 09 | Float traps (0.1*3, 1.005, 2.675, 1.5e-3, 17-digit prices) | ROUND_HALF_UP Decimal; matches `truth/truth_09.csv` incl. GRAND_TOTAL |
| 10 | 3 key-naming styles in one file, pagination envelope, epoch dates, optional phone | Unwrap `data.records`, map all aliases, keep omitted phones null (`truth/truth_10.csv`) |
| 11 | cp1252 encoding, NBSP inside names, curly apostrophe | Correct decode; NBSP -> normal space |
| 12 | PII in free-text notes | Redact before LLM; `truth/pii_12_expected.json` lists what must never appear in a prompt |

Suggested metrics: field-level accuracy vs truth, first-pass verification rate, avg retries, files fully correct,
and grep your LLM request logs for every value in pii_12_expected.json (should be zero hits).
