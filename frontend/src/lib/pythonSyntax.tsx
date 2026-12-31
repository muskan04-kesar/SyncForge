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
export function renderPythonLineTokens(line: string) {
  const tokenRegex =
    /(#.*$)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_][A-Za-z0-9_]*)\b/g;

  const nodes: Array<{ text: string; className?: string }> = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = tokenRegex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      nodes.push({ text: line.slice(lastIndex, match.index) });
    }
    const [full, comment, strLit, numLit, ident] = match;
    if (comment) {
      nodes.push({ text: full, className: "text-slate-500 italic" });
    } else if (strLit) {
      nodes.push({ text: full, className: "text-amber-300" });
    } else if (numLit) {
      nodes.push({ text: full, className: "text-sky-300" });
    } else if (ident) {
      if (PY_KEYWORDS.has(ident)) {
        nodes.push({ text: full, className: "text-emerald-400 font-medium" });
      } else if (PY_BUILTINS.has(ident)) {
        nodes.push({ text: full, className: "text-teal-300" });
      } else {
        nodes.push({ text: full, className: "text-slate-100" });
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
