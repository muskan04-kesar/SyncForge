import type { SourceFieldSpec } from "../types/syncforge";

export const MAX_UPLOAD_BYTES = 5 * 1024 * 1024; // 5 MiB browser-only limit
export const MAX_EXTRACTED_SAMPLE_ROWS = 10;

export interface ParsedDataFile {
  fileName: string;
  format: "csv" | "json";
  totalRowCount: number;
  sampleRows: Record<string, unknown>[];
  sourceSchema: SourceFieldSpec[];
  suggestedSourceName: string;
}

const RESERVED_IDENTIFIERS = new Set([
  "__proto__",
  "constructor",
  "prototype",
  "and",
  "as",
  "assert",
  "async",
  "await",
  "break",
  "class",
  "continue",
  "def",
  "del",
  "elif",
  "else",
  "eval",
  "except",
  "exec",
  "False",
  "finally",
  "for",
  "from",
  "getattr",
  "global",
  "globals",
  "if",
  "import",
  "in",
  "input",
  "is",
  "lambda",
  "locals",
  "None",
  "nonlocal",
  "not",
  "object",
  "open",
  "or",
  "pass",
  "raise",
  "return",
  "setattr",
  "super",
  "True",
  "try",
  "type",
  "vars",
  "while",
  "with",
  "yield",
]);

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_DT_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}/;
const NUMERIC_STR_RE = /^[+-]?\d+(?:\.\d+)?$/;

function normalizeHeaderIdentifier(raw: string, fallbackIndex: number, used: Set<string>): string {
  const spaceNormalized = raw
    .replace(/[\u00A0\u202F\u2003\u2002\u2007\u2009\u200A]/g, " ")
    .normalize("NFKC")
    .trim()
    .toLowerCase();

  let ascii = spaceNormalized
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .replace(/(?:^|_)e_mail(?=$|_)/g, (m) => (m.startsWith("_") ? "_email" : "email"));

  let candidate = ascii || `col_${fallbackIndex + 1}`;
  if (!/^[a-zA-Z]/.test(candidate)) {
    candidate = `col_${candidate}`;
  }
  if (RESERVED_IDENTIFIERS.has(candidate)) {
    candidate = `col_${candidate}`;
  }
  candidate = candidate.slice(0, 60);

  let unique = candidate;
  let suffix = 2;
  while (used.has(unique)) {
    const suffixStr = `__${suffix}`;
    unique = `${candidate.slice(0, 64 - suffixStr.length)}${suffixStr}`;
    suffix += 1;
  }
  used.add(unique);
  return unique;
}

function sanitizeIdentifier(raw: string, fallbackIndex: number, used: Set<string>): string {
  const ascii = raw
    .normalize("NFKD")
    .replace(/[^\x20-\x7E]/g, "")
    .replace(/[^a-zA-Z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");

  let candidate = ascii || `col_${fallbackIndex + 1}`;
  if (!/^[a-zA-Z]/.test(candidate)) {
    candidate = `col_${candidate}`;
  }
  if (RESERVED_IDENTIFIERS.has(candidate)) {
    candidate = `col_${candidate}`;
  }
  candidate = candidate.slice(0, 60);

  let unique = candidate;
  let suffix = 2;
  while (used.has(unique)) {
    unique = `${candidate.slice(0, 56)}_${suffix}`;
    suffix += 1;
  }
  used.add(unique);
  return unique;
}

function sanitizeSourceSlug(fileName: string): string {
  const stem = fileName.replace(/\.(csv|json)$/i, "").toLowerCase();
  const cleaned = stem
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^[_-]+|[_-]+$/g, "")
    .slice(0, 64);
  if (cleaned.length < 3 || !/^[a-z0-9].*[a-z0-9]$/.test(cleaned)) {
    return "uploaded_export";
  }
  return cleaned;
}

function parseCsvMatrix(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }

    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(cell);
      cell = "";
    } else if (ch === "\r") {
      if (text[i + 1] === "\n") i += 1;
      row.push(cell);
      if (row.some((v) => v.length > 0)) rows.push(row);
      row = [];
      cell = "";
    } else if (ch === "\n") {
      row.push(cell);
      if (row.some((v) => v.length > 0)) rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += ch;
    }
  }

  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    if (row.some((v) => v.length > 0)) rows.push(row);
  }

  return rows;
}

function parseCsvScalar(raw: string): unknown {
  const trimmed = raw.trim();
  if (trimmed === "") return "";
  if (trimmed === "true") return true;
  if (trimmed === "false") return false;
  if (trimmed === "null") return null;

  // Preserve leading-zero strings (e.g. ZIP codes / IDs like "00123") and oversized ints as strings.
  if (/^-?(?:0|[1-9]\d*)$/.test(trimmed) && trimmed.replace("-", "").length <= 15) {
    const num = Number(trimmed);
    if (Number.isSafeInteger(num)) return num;
  }
  if (/^-?(?:0|[1-9]\d*)\.\d+$/.test(trimmed) && raw === trimmed) {
    const num = Number(trimmed);
    if (Number.isFinite(num)) return num;
  }
  return raw;
}

function parseJsonExport(text: string): Record<string, unknown>[] {
  const parsed: unknown = JSON.parse(text);
  let records: unknown[];

  if (Array.isArray(parsed)) {
    records = parsed;
  } else if (parsed && typeof parsed === "object") {
    const obj = parsed as Record<string, unknown>;
    const wrapperKey = ["data", "records", "rows", "items", "results"].find((k) =>
      Array.isArray(obj[k])
    );
    records = wrapperKey ? (obj[wrapperKey] as unknown[]) : [obj];
  } else {
    throw new Error("JSON export must be an array of objects or a JSON object.");
  }

  const objectRows = records.filter(
    (item): item is Record<string, unknown> =>
      Boolean(item) && typeof item === "object" && !Array.isArray(item)
  );
  if (objectRows.length === 0) {
    throw new Error("JSON export contains no object rows.");
  }
  return objectRows;
}

function inferSourceSchema(
  rows: Record<string, unknown>[],
  orderedFields: string[]
): SourceFieldSpec[] {
  const sampleSubset = rows.slice(0, 50);

  return orderedFields.map((fieldName) => {
    const types = new Set<string>();
    const hints = new Set<string>();

    for (const row of sampleSubset) {
      const val = row[fieldName];
      if (val === null || val === undefined) continue;

      if (Array.isArray(val)) {
        types.add("array");
      } else if (typeof val === "object") {
        types.add("object");
      } else if (typeof val === "boolean") {
        types.add("boolean");
      } else if (typeof val === "number") {
        types.add(Number.isInteger(val) ? "integer" : "number");
      } else if (typeof val === "string") {
        types.add("string");
        if (val !== val.trim()) hints.add("whitespace-padded");
        const s = val.trim();
        if (s) {
          if (EMAIL_RE.test(s)) hints.add("email-format");
          else if (ISO_DT_RE.test(s)) hints.add("ISO-datetime");
          else if (ISO_DATE_RE.test(s)) hints.add("ISO-date");
          else if (NUMERIC_STR_RE.test(s)) hints.add("numeric-string");
        }
      }
    }

    let inferredType = "string";
    if (types.size === 1) {
      inferredType = Array.from(types)[0];
    } else if (types.has("integer") && types.has("number") && types.size === 2) {
      inferredType = "number";
    } else if (types.size > 1) {
      inferredType = "string";
    }

    const hintText =
      hints.size > 0 ? ` (${Array.from(hints).sort().join(", ")})` : "";

    return {
      name: fieldName,
      inferred_type: inferredType,
      description: `Inferred from client-side file upload${hintText}`,
    };
  });
}

export async function parseClientDataFile(file: File): Promise<ParsedDataFile> {
  if (file.size === 0) {
    throw new Error("The selected file is empty.");
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    throw new Error("File exceeds the 5 MiB client-side parsing limit.");
  }

  const rawText = (await file.text()).replace(/^\uFEFF/, "").trim();
  if (!rawText) {
    throw new Error("The selected file contains no readable data.");
  }

  const lowerName = file.name.toLowerCase();
  const isJson =
    lowerName.endsWith(".json") ||
    (!lowerName.endsWith(".csv") &&
      (rawText.startsWith("[") || rawText.startsWith("{")));

  if (!isJson && !lowerName.endsWith(".csv")) {
    throw new Error("Unsupported file type. Please drop a .csv or .json file.");
  }

  if (isJson) {
    const rawRows = parseJsonExport(rawText);
    const keyMap = new Map<string, string>();
    const used = new Set<string>();
    const orderedCleanKeys: string[] = [];

    for (const row of rawRows.slice(0, 50)) {
      for (const rawKey of Object.keys(row)) {
        if (!keyMap.has(rawKey)) {
          const clean = sanitizeIdentifier(rawKey, orderedCleanKeys.length, used);
          keyMap.set(rawKey, clean);
          orderedCleanKeys.push(clean);
        }
      }
    }

    if (orderedCleanKeys.length === 0) {
      throw new Error("No valid fields could be inferred from the JSON export.");
    }

    const sampleRows = rawRows.slice(0, MAX_EXTRACTED_SAMPLE_ROWS).map((row) => {
      const normalized: Record<string, unknown> = {};
      for (const [rawKey, val] of Object.entries(row)) {
        const cleanKey = keyMap.get(rawKey);
        if (cleanKey) {
          normalized[cleanKey] = val;
        }
      }
      return normalized;
    });

    return {
      fileName: file.name,
      format: "json",
      totalRowCount: rawRows.length,
      sampleRows,
      sourceSchema: inferSourceSchema(
        rawRows.slice(0, 50).map((row) => {
          const out: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(row)) {
            const clean = keyMap.get(k);
            if (clean) out[clean] = v;
          }
          return out;
        }),
        orderedCleanKeys
      ),
      suggestedSourceName: sanitizeSourceSlug(file.name),
    };
  }

  const matrix = parseCsvMatrix(rawText);
  if (matrix.length < 2) {
    throw new Error("CSV file must include a header row and at least one data row.");
  }

  const rawHeaders = matrix[0];
  const used = new Set<string>();
  const cleanHeaders = rawHeaders.map((h, idx) => normalizeHeaderIdentifier(h, idx, used));
  const dataRows = matrix.slice(1);

  const normalizedRows = dataRows.slice(0, 50).map((cells) => {
    const record: Record<string, unknown> = {};
    for (let idx = 0; idx < cleanHeaders.length; idx += 1) {
      record[cleanHeaders[idx]] = parseCsvScalar(cells[idx] ?? "");
    }
    return record;
  });

  return {
    fileName: file.name,
    format: "csv",
    totalRowCount: dataRows.length,
    sampleRows: normalizedRows.slice(0, MAX_EXTRACTED_SAMPLE_ROWS),
    sourceSchema: inferSourceSchema(normalizedRows, cleanHeaders),
    suggestedSourceName: sanitizeSourceSlug(file.name),
  };
}
