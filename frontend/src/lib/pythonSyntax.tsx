import { Fragment } from "react";

const PY_KEYWORDS = new Set([
  "from",
  "import",
  "def",
  "return",
  "if",
  "elif",
  "else",
  "for",
  "in",
  "not",
  "and",
  "or",
  "is",
  "try",
  "except",
  "raise",
  "pass",
  "break",
  "continue",
  "as",
  "lambda",
  "True",
  "False",
  "None",
]);

const PY_BUILTINS = new Set([
  "Decimal",
  "ROUND_HALF_UP",
  "ROUND_HALF_EVEN",
  "datetime",
  "date",
  "timedelta",
  "str",
  "int",
  "float",
  "bool",
  "dict",
  "list",
  "set",
  "tuple",
  "sorted",
  "isinstance",
  "len",
  "round",
  "min",
  "max",
  "sum",
  "any",
  "all",
  "enumerate",
  "zip",
  "ValueError",
  "TypeError",
  "KeyError",
]);

/** Tokenize Python source into escaped React elements (never dangerouslySetInnerHTML). */
export function renderPythonLineTokens(
  line: string,
  tone: "light" | "dark" = "light"
) {
  const tokenRegex =
    /(#.*$)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_][A-Za-z0-9_]*)\b/g;

  const nodes: Array<{ text: string; className?: string }> = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  const colors =
    tone === "dark"
      ? {
          comment: "text-slate-400 italic",
          string: "text-amber-300",
          number: "text-sky-300",
          keyword: "text-emerald-400 font-medium",
          builtin: "text-teal-300",
          ident: "text-slate-100",
        }
      : {
          comment: "text-[#525866] italic",
          string: "text-[#9A3412]",
          number: "text-[#1E40AF]",
          keyword: "text-[#166534] font-medium",
          builtin: "text-[#0F766E] font-medium",
          ident: "text-[#17191C]",
        };

  while ((match = tokenRegex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      nodes.push({ text: line.slice(lastIndex, match.index) });
    }
    const [full, comment, strLit, numLit, ident] = match;
    if (comment) {
      nodes.push({ text: full, className: colors.comment });
    } else if (strLit) {
      nodes.push({ text: full, className: colors.string });
    } else if (numLit) {
      nodes.push({ text: full, className: colors.number });
    } else if (ident) {
      if (PY_KEYWORDS.has(ident)) {
        nodes.push({ text: full, className: colors.keyword });
      } else if (PY_BUILTINS.has(ident)) {
        nodes.push({ text: full, className: colors.builtin });
      } else {
        nodes.push({ text: full, className: colors.ident });
      }
    }
    lastIndex = tokenRegex.lastIndex;
  }

  if (lastIndex < line.length) {
    nodes.push({ text: line.slice(lastIndex) });
  }

  if (nodes.length === 0) return "\u00a0";

  return nodes.map((part, idx) =>
    part.className ? (
      <span key={idx} className={part.className}>
        {part.text}
      </span>
    ) : (
      <Fragment key={idx}>{part.text}</Fragment>
    )
  );
}
