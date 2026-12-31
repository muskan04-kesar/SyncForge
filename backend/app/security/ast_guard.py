"""Static AST security gate for untrusted AI-generated Python data-mapping scripts.

This module forms Layer 2 of SyncForge's defense-in-depth pipeline. It parses
code with ``ast.parse`` and enforces a strict, default-deny allowlist of AST
nodes, imported modules/symbols, builtins, and attribute accesses before any
container is spawned.
"""

from __future__ import annotations

import ast
import unicodedata
from dataclasses import dataclass

from app.security.sanitizer import BIDI_CONTROL_CHARS, sanitize_identifier

MAX_CODE_BYTES = 32_768  # 32 KiB
MAX_CODE_LINES = 500
MAX_AST_NODES = 2_000
MAX_AST_DEPTH = 30

SANDBOX_HELPER_MODULE = "sandbox_helpers"
SANDBOX_HELPER_FUNCTIONS: frozenset[str] = frozenset(
    {
        "coalesce",
        "normalize_nulls",
        "normalize_phone",
        "normalize_text",
        "parse_bool",
        "parse_dates",
        "parse_money",
        "restore_id_padding",
    }
)

PREIMPORTED_SAFE_SYMBOLS: dict[str, tuple[str, str]] = {
    "Decimal": ("decimal", "Decimal"),
    "ROUND_HALF_UP": ("decimal", "ROUND_HALF_UP"),
    "getcontext": ("decimal", "getcontext"),
    "timedelta": ("datetime", "timedelta"),
    "timezone": ("datetime", "timezone"),
}

# Strict allowlist of pure standard-library modules and safe symbols exposed from each.
ALLOWED_MODULE_SYMBOLS: dict[str, frozenset[str]] = {
    "collections": frozenset({"Counter", "OrderedDict", "defaultdict", "deque"}),
    "csv": frozenset(
        {
            "DictReader",
            "DictWriter",
            "Error",
            "QUOTE_ALL",
            "QUOTE_MINIMAL",
            "QUOTE_NONE",
            "QUOTE_NONNUMERIC",
            "Sniffer",
            "reader",
            "writer",
        }
    ),
    "datetime": frozenset({"date", "datetime", "time", "timedelta", "timezone"}),
    "decimal": frozenset(
        {
            "Decimal",
            "InvalidOperation",
            "ROUND_DOWN",
            "ROUND_HALF_EVEN",
            "ROUND_HALF_UP",
            "ROUND_UP",
            "getcontext",
        }
    ),
    "functools": frozenset({"cmp_to_key", "partial", "reduce"}),
    "itertools": frozenset(
        {
            "accumulate",
            "chain",
            "compress",
            "dropwhile",
            "filterfalse",
            "groupby",
            "islice",
            "pairwise",
            "starmap",
            "takewhile",
            "zip_longest",
        }
    ),
    "json": frozenset({"JSONDecodeError", "dumps", "loads"}),
    "math": frozenset({"ceil", "fabs", "floor", "isfinite", "isinf", "isnan", "sqrt", "trunc"}),
    "re": frozenset(
        {
            "DOTALL",
            "IGNORECASE",
            "MULTILINE",
            "compile",
            "escape",
            "findall",
            "fullmatch",
            "match",
            "search",
            "split",
            "sub",
        }
    ),
    "typing": frozenset({"Any", "Dict", "List", "Mapping", "Optional", "Sequence", "Tuple", "Union"}),
    "unicodedata": frozenset({"category", "combining", "lookup", "name", "normalize"}),
    "uuid": frozenset({"NAMESPACE_DNS", "NAMESPACE_URL", "UUID", "uuid4", "uuid5"}),
}

SAFE_BUILTINS: frozenset[str] = frozenset(
    {
        "Exception",
        "False",
        "IndexError",
        "KeyError",
        "None",
        "True",
        "TypeError",
        "ValueError",
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "enumerate",
        "filter",
        "float",
        "frozenset",
        "int",
        "isinstance",
        "len",
        "list",
        "map",
        "max",
        "min",
        "pow",
        "print",
        "range",
        "reversed",
        "round",
        "set",
        "slice",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
    }
)

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "__builtins__",
        "__import__",
        "__loader__",
        "__name__",
        "__package__",
        "__spec__",
        "breakpoint",
        "classmethod",
        "compile",
        "delattr",
        "dir",
        "eval",
        "exec",
        "exit",
        "getattr",
        "globals",
        "hasattr",
        "help",
        "input",
        "locals",
        "memoryview",
        "object",
        "open",
        "property",
        "quit",
        "setattr",
        "staticmethod",
        "super",
        "type",
        "vars",
    }
)

# Non-dunder reflection, frame-inspection, and format-string traversal attributes.
FORBIDDEN_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "ag_await",
        "ag_code",
        "ag_frame",
        "cr_await",
        "cr_code",
        "cr_frame",
        "f_back",
        "f_builtins",
        "f_code",
        "f_globals",
        "f_locals",
        "format",
        "format_map",
        "func_closure",
        "func_code",
        "func_defaults",
        "func_globals",
        "gi_code",
        "gi_frame",
        "gi_yieldfrom",
        "im_class",
        "im_func",
        "im_self",
        "mro",
    }
)

# Exhaustive default-deny AST node allowlist.
# Explicitly excludes ClassDef, While, AsyncFunctionDef, Await, AsyncFor, AsyncWith,
# Global, Nonlocal, Delete, Del, Yield, YieldFrom, With, TryStar, Match, etc.
ALLOWED_AST_NODES: frozenset[type[ast.AST]] = frozenset(
    {
        ast.Module,
        ast.FunctionDef,
        ast.Return,
        ast.Assign,
        ast.AugAssign,
        ast.AnnAssign,
        ast.If,
        ast.For,
        ast.Break,
        ast.Continue,
        ast.Pass,
        ast.Raise,
        ast.Try,
        ast.ExceptHandler,
        ast.Expr,
        ast.Import,
        ast.ImportFrom,
        ast.alias,
        ast.arguments,
        ast.arg,
        ast.Name,
        ast.Load,
        ast.Store,
        ast.Constant,
        ast.List,
        ast.Tuple,
        ast.Set,
        ast.Dict,
        ast.Subscript,
        ast.Slice,
        ast.Starred,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
        ast.comprehension,
        ast.BinOp,
        ast.UnaryOp,
        ast.BoolOp,
        ast.Compare,
        ast.IfExp,
        ast.Call,
        ast.Attribute,
        ast.Lambda,
        ast.JoinedStr,
        ast.FormattedValue,
        ast.keyword,
        # Binary operators
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.FloorDiv,
        ast.Mod,
        ast.Pow,
        ast.BitOr,
        ast.BitAnd,
        ast.BitXor,
        ast.LShift,
        ast.RShift,
        # Unary operators
        ast.UAdd,
        ast.USub,
        ast.Not,
        ast.Invert,
        # Boolean & comparison operators
        ast.And,
        ast.Or,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.Is,
        ast.IsNot,
        ast.In,
        ast.NotIn,
    }
)


def _sanitize_error_message(message: str) -> str:
    """Strip control/format characters and bound message length so raw data never leaks."""
    cleaned = "".join(
        ch for ch in str(message) if ord(ch) >= 32 and ord(ch) != 127 and ch not in BIDI_CONTROL_CHARS
    )
    return cleaned[:240]


class ASTSecurityError(ValueError):
    """Raised when generated Python code violates the static AST security policy."""

    def __init__(
        self,
        message: str,
        *,
        rule: str = "ast_policy_violation",
        code: str | None = None,
        lineno: int | None = None,
        col_offset: int | None = None,
    ) -> None:
        safe_code = (code or rule).strip() or "ast_policy_violation"
        safe_message = _sanitize_error_message(message)
        location = f" (line {lineno}, col {col_offset})" if lineno is not None else ""
        super().__init__(f"{safe_message}{location}")
        self.message = safe_message
        self.rule = safe_code
        self.code = safe_code
        self.lineno = lineno
        self.line = lineno
        self.col_offset = col_offset

    def to_dict(self) -> dict[str, object]:
        """Return a machine-readable AST error payload containing no raw customer data."""
        return {
            "code": self.code,
            "line": self.line,
            "message": self.message,
        }


@dataclass(frozen=True)
class ASTValidationReport:
    """Summary metadata produced when code passes static AST verification."""

    entrypoint: str
    node_count: int
    max_depth: int
    imported_modules: tuple[str, ...]


def _precheck_source(code: str) -> None:
    """Enforce source size, line count, and character hygiene before AST parsing."""
    if type(code) is not str:
        raise ASTSecurityError("Code must be a plain string.", rule="invalid_code_type")
    if not code.strip():
        raise ASTSecurityError("Code must not be empty.", rule="empty_code")

    encoded = code.encode("utf-8", errors="strict")
    if len(encoded) > MAX_CODE_BYTES:
        raise ASTSecurityError(
            f"Code exceeds maximum allowed size of {MAX_CODE_BYTES} bytes.",
            rule="max_code_bytes_exceeded",
        )

    lines = code.splitlines()
    if len(lines) > MAX_CODE_LINES:
        raise ASTSecurityError(
            f"Code exceeds maximum allowed line count of {MAX_CODE_LINES}.",
            rule="max_code_lines_exceeded",
        )

    if "\x00" in code:
        raise ASTSecurityError("Null bytes are not permitted in code.", rule="null_byte")

    for idx, ch in enumerate(code):
        if ch in BIDI_CONTROL_CHARS:
            raise ASTSecurityError(
                f"Bidirectional control character detected at offset {idx}.",
                rule="bidi_control_char",
            )
        cat = unicodedata.category(ch)
        if cat in ("Cs", "Cf"):
            raise ASTSecurityError(
                f"Disallowed invisible or surrogate Unicode character at offset {idx}.",
                rule="disallowed_unicode_char",
            )
        if cat == "Cc" and ch not in ("\n", "\r", "\t"):
            raise ASTSecurityError(
                f"Disallowed control character detected at offset {idx}.",
                rule="control_char",
            )


def _measure_and_check_node_allowlist(tree: ast.AST) -> tuple[int, int]:
    """Verify every AST node is allowlisted and enforce total node & depth caps."""
    node_count = 0
    max_depth = 0
    stack: list[tuple[ast.AST, int]] = [(tree, 1)]

    while stack:
        node, depth = stack.pop()
        node_count += 1
        if depth > max_depth:
            max_depth = depth

        if node_count > MAX_AST_NODES:
            raise ASTSecurityError(
                f"AST node count exceeds limit of {MAX_AST_NODES}.",
                rule="max_ast_nodes_exceeded",
                lineno=getattr(node, "lineno", None),
                col_offset=getattr(node, "col_offset", None),
            )
        if depth > MAX_AST_DEPTH:
            raise ASTSecurityError(
                f"AST nesting depth exceeds limit of {MAX_AST_DEPTH}.",
                rule="max_ast_depth_exceeded",
                lineno=getattr(node, "lineno", None),
                col_offset=getattr(node, "col_offset", None),
            )

        node_type = type(node)
        if node_type not in ALLOWED_AST_NODES:
            raise ASTSecurityError(
                f"Disallowed Python syntax construct: '{node_type.__name__}'.",
                rule="disallowed_ast_node",
                lineno=getattr(node, "lineno", None),
                col_offset=getattr(node, "col_offset", None),
            )

        for child in ast.iter_child_nodes(node):
            stack.append((child, depth + 1))

    return node_count, max_depth


class _ZeroTrustASTValidator:
    """Scope-aware static analyzer for verified AST nodes."""

    def __init__(self, entrypoint: str) -> None:
        self.entrypoint = entrypoint
        self.module_aliases: dict[str, str] = {}
        self.imported_modules: set[str] = set()
        self.scopes: list[set[str]] = [set()]
        self.entrypoint_found = False
        self.helper_param_name: str | None = None

    def _error(self, node: ast.AST, message: str, *, rule: str) -> ASTSecurityError:
        return ASTSecurityError(
            message,
            rule=rule,
            lineno=getattr(node, "lineno", None),
            col_offset=getattr(node, "col_offset", None),
        )

    def _is_bound(self, name: str) -> bool:
        return any(name in scope for scope in reversed(self.scopes))

    def _bind_name(
        self,
        name: str,
        node: ast.AST,
        *,
        allow_discard: bool = False,
    ) -> None:
        if allow_discard and name == "_":
            return
        if name.startswith("_"):
            raise self._error(
                node,
                f"Leading-underscore identifier '{name}' is forbidden.",
                rule="forbidden_underscore_identifier",
            )
        if name in FORBIDDEN_NAMES:
            raise self._error(
                node,
                f"Forbidden identifier '{name}'.",
                rule="forbidden_identifier",
            )
        if name in SAFE_BUILTINS:
            raise self._error(
                node,
                f"Cannot shadow builtin identifier '{name}'.",
                rule="builtin_shadowing",
            )
        if name in self.module_aliases:
            raise self._error(
                node,
                f"Cannot overwrite imported module alias '{name}'.",
                rule="module_alias_shadowing",
            )
        if name == SANDBOX_HELPER_MODULE or name in SANDBOX_HELPER_FUNCTIONS or name in PREIMPORTED_SAFE_SYMBOLS:
            raise self._error(
                node,
                f"Cannot overwrite pre-imported safe symbol '{name}'.",
                rule="helper_shadowing",
            )
        if self.helper_param_name is not None and name == self.helper_param_name:
            raise self._error(
                node,
                f"Cannot overwrite helper parameter '{name}'.",
                rule="helper_shadowing",
            )
        self.scopes[-1].add(name)

    def _validate_target(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self._bind_name(target.id, target, allow_discard=True)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._validate_target(elt)
            return
        if isinstance(target, ast.Starred):
            self._validate_target(target.value)
            return
        if isinstance(target, ast.Subscript):
            self.visit(target.value)
            self.visit(target.slice)
            return
        if (
            isinstance(target, ast.Attribute)
            and target.attr in {"prec", "rounding"}
            and isinstance(target.value, ast.Call)
            and isinstance(target.value.func, ast.Name)
            and target.value.func.id == "getcontext"
            and not target.value.args
            and not target.value.keywords
        ):
            self.visit(target.value)
            return
        raise self._error(
            target,
            f"Disallowed assignment target '{type(target).__name__}'.",
            rule="disallowed_assignment_target",
        )

    def _validate_arguments(self, args: ast.arguments, fn_node: ast.FunctionDef | ast.Lambda) -> None:
        if args.vararg is not None or args.kwarg is not None:
            raise self._error(
                fn_node,
                "Variadic *args and **kwargs parameters are not permitted.",
                rule="disallowed_variadic_args",
            )

        for default in args.defaults:
            self.visit(default)
        for kw_default in args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)

        all_args = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        for arg in all_args:
            if arg.annotation is not None:
                self.visit(arg.annotation)
            self._bind_name(arg.arg, arg)

    def validate_module(self, tree: ast.Module) -> None:
        """Validate module-level structure, imports, definitions, and entrypoint."""
        # Pre-register top-level imports and helper function names so mutual helper calls
        # resolve deterministically while preventing arbitrary global lookups.
        for stmt in tree.body:
            if isinstance(stmt, ast.FunctionDef):
                if (
                    stmt.name.startswith("_")
                    or stmt.name in FORBIDDEN_NAMES
                    or stmt.name in SAFE_BUILTINS
                    or stmt.name == SANDBOX_HELPER_MODULE
                    or stmt.name in SANDBOX_HELPER_FUNCTIONS
                ):
                    raise self._error(
                        stmt,
                        f"Disallowed function name '{stmt.name}'.",
                        rule="forbidden_function_name",
                    )
                self.scopes[0].add(stmt.name)
            elif isinstance(stmt, ast.Import):
                self._register_import(stmt)
            elif isinstance(stmt, ast.ImportFrom):
                self._register_import_from(stmt)

        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, ast.FunctionDef):
                self._visit_top_level_function(stmt)
                continue
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                self.visit(stmt)
                continue
            if (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and type(stmt.value.value) is str
            ):
                # Allow module docstring literal.
                continue
            raise self._error(
                stmt,
                f"Disallowed top-level statement '{type(stmt).__name__}'. Only imports, "
                "constant assignments, and function definitions are permitted at module scope.",
                rule="disallowed_top_level_statement",
            )

        if not self.entrypoint_found:
            raise ASTSecurityError(
                f"Required entrypoint function '{self.entrypoint}(payload)' was not found.",
                rule="missing_entrypoint",
            )

    def _register_import(self, node: ast.Import) -> None:
        for alias in node.names:
            mod_name = alias.name
            if mod_name not in ALLOWED_MODULE_SYMBOLS and mod_name != SANDBOX_HELPER_MODULE:
                raise self._error(
                    node,
                    f"Import of module '{mod_name}' is blocked by security policy.",
                    rule="blocked_import",
                )
            local_name = alias.asname or mod_name
            if (
                local_name.startswith("_")
                or local_name in FORBIDDEN_NAMES
                or local_name in SAFE_BUILTINS
                or local_name in SANDBOX_HELPER_FUNCTIONS
                or (local_name == SANDBOX_HELPER_MODULE and mod_name != SANDBOX_HELPER_MODULE)
            ):
                raise self._error(
                    node,
                    f"Disallowed import alias '{local_name}'.",
                    rule="forbidden_import_alias",
                )
            if local_name in self.scopes[0]:
                raise self._error(
                    node,
                    f"Import alias '{local_name}' conflicts with existing symbol.",
                    rule="import_alias_conflict",
                )
            self.module_aliases[local_name] = mod_name
            self.imported_modules.add(mod_name)

    def _register_import_from(self, node: ast.ImportFrom) -> None:
        if node.level != 0 or not node.module:
            raise self._error(
                node,
                "Relative imports are not permitted.",
                rule="relative_import_blocked",
            )
        if node.module in ALLOWED_MODULE_SYMBOLS:
            allowed_symbols = ALLOWED_MODULE_SYMBOLS[node.module]
        elif node.module == SANDBOX_HELPER_MODULE:
            allowed_symbols = SANDBOX_HELPER_FUNCTIONS
        else:
            raise self._error(
                node,
                f"Import from module '{node.module}' is blocked by security policy.",
                rule="blocked_import",
            )

        self.imported_modules.add(node.module)
        for alias in node.names:
            if alias.name == "*":
                raise self._error(
                    node,
                    "Wildcard imports ('*') are not permitted.",
                    rule="wildcard_import_blocked",
                )
            if alias.name.startswith("_") or alias.name not in allowed_symbols:
                raise self._error(
                    node,
                    f"Symbol '{alias.name}' is not allowlisted from module '{node.module}'.",
                    rule="blocked_import_symbol",
                )
            local_name = alias.asname or alias.name
            if (
                node.module == SANDBOX_HELPER_MODULE and local_name in SANDBOX_HELPER_FUNCTIONS
            ) or (
                local_name in PREIMPORTED_SAFE_SYMBOLS
                and PREIMPORTED_SAFE_SYMBOLS[local_name] == (node.module, alias.name)
            ):
                if local_name != alias.name:
                    raise self._error(
                        node,
                        f"Cannot alias pre-imported symbol '{alias.name}' onto '{local_name}'.",
                        rule="helper_shadowing",
                    )
                self.scopes[-1].add(local_name)
            else:
                self._bind_name(local_name, node)

    def _visit_top_level_function(self, node: ast.FunctionDef) -> None:
        if node.decorator_list:
            raise self._error(
                node,
                "Function decorators are not permitted.",
                rule="decorators_blocked",
            )
        if node.returns is not None:
            self.visit(node.returns)

        has_valid_helper_param = False
        if node.name == self.entrypoint:
            self.entrypoint_found = True
            pos_args = [*node.args.posonlyargs, *node.args.args]
            positional_count = len(pos_args)
            required_positional = positional_count - len(node.args.defaults)
            has_valid_helper_param = (
                positional_count == 2
                and len(node.args.defaults) == 0
                and pos_args[1].arg == "h"
            )
            if node.args.vararg is not None or node.args.kwarg is not None:
                raise self._error(
                    node,
                    f"Entrypoint '{self.entrypoint}' cannot use *args or **kwargs.",
                    rule="invalid_entrypoint_signature",
                )
            if (
                positional_count < 1
                or (required_positional > 1 and not has_valid_helper_param)
                or positional_count > 2
                or any(d is None for d in node.args.kw_defaults)
            ):
                raise self._error(
                    node,
                    f"Entrypoint '{self.entrypoint}' must accept 1 positional argument (or `(rows, h)`).",
                    rule="invalid_entrypoint_signature",
                )

        prev_helper_param = self.helper_param_name
        self.scopes.append(set())
        try:
            self._validate_arguments(node.args, node)
            if has_valid_helper_param:
                self.helper_param_name = "h"
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self.helper_param_name = prev_helper_param
            self.scopes.pop()

    def visit(self, node: ast.AST) -> None:
        """Dispatch node validation safely."""
        method_name = f"visit_{type(node).__name__}"
        visitor = getattr(self, method_name, self._generic_visit)
        visitor(node)

    def _generic_visit(self, node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.visit(child)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if node.decorator_list:
            raise self._error(
                node,
                "Function decorators are not permitted.",
                rule="decorators_blocked",
            )
        self._bind_name(node.name, node)
        if node.returns is not None:
            self.visit(node.returns)
        self.scopes.append(set())
        try:
            self._validate_arguments(node.args, node)
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self.scopes.pop()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.scopes.append(set())
        try:
            self._validate_arguments(node.args, node)
            self.visit(node.body)
        finally:
            self.scopes.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        # Evaluate RHS before binding LHS targets.
        self.visit(node.value)
        for target in node.targets:
            self._validate_target(target)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Attribute):
            raise self._error(
                node.target,
                "Attribute mutation is not permitted.",
                rule="attribute_mutation_blocked",
            )
        if isinstance(node.target, ast.Name):
            if not self._is_bound(node.target.id):
                raise self._error(
                    node.target,
                    f"Variable '{node.target.id}' referenced before assignment.",
                    rule="unbound_name",
                )
            self._bind_name(node.target.id, node.target)
        else:
            self._validate_target(node.target)
        self.visit(node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        self._validate_target(node.target)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        self._validate_target(node.target)
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        *exprs: ast.AST,
    ) -> None:
        self.scopes.append(set())
        try:
            for idx, gen in enumerate(generators):
                if idx == 0:
                    # First generator iterable executes in outer scope.
                    outer = self.scopes.pop()
                    try:
                        self.visit(gen.iter)
                    finally:
                        self.scopes.append(outer)
                else:
                    self.visit(gen.iter)
                self._validate_target(gen.target)
                for cond in gen.ifs:
                    self.visit(cond)
            for expr in exprs:
                self.visit(expr)
        finally:
            self.scopes.pop()

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, node.elt)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, node.key, node.value)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if node.name is not None:
            self._bind_name(node.name, node)
        for stmt in node.body:
            self.visit(stmt)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Store):
            raise self._error(
                node,
                "Attribute assignment is not permitted.",
                rule="attribute_mutation_blocked",
            )
        if node.attr.startswith("_"):
            raise self._error(
                node,
                f"Access to private or dunder attribute '{node.attr}' is forbidden.",
                rule="dunder_or_private_attribute",
            )
        if node.attr in FORBIDDEN_ATTRIBUTES:
            raise self._error(
                node,
                f"Access to attribute '{node.attr}' is blocked by security policy.",
                rule="forbidden_attribute",
            )

        # If accessing an attribute directly on an imported module alias (or pre-imported sandbox_helpers),
        # verify the symbol is explicitly allowlisted on that module (blocks gadgets like uuid.os).
        if isinstance(node.value, ast.Name) and (
            node.value.id in self.module_aliases
            or node.value.id == SANDBOX_HELPER_MODULE
            or (self.helper_param_name is not None and node.value.id == self.helper_param_name)
        ):
            mod_name = (
                SANDBOX_HELPER_MODULE
                if (
                    node.value.id == SANDBOX_HELPER_MODULE
                    or (self.helper_param_name is not None and node.value.id == self.helper_param_name)
                )
                else self.module_aliases[node.value.id]
            )
            allowed_attrs = (
                SANDBOX_HELPER_FUNCTIONS
                if mod_name == SANDBOX_HELPER_MODULE
                else ALLOWED_MODULE_SYMBOLS[mod_name]
            )
            if node.attr not in allowed_attrs:
                raise self._error(
                    node,
                    f"Attribute '{node.attr}' is not allowlisted on module '{mod_name}'.",
                    rule="blocked_module_attribute",
                )
            return

        self.visit(node.value)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id.startswith("_"):
            raise self._error(
                node,
                f"Access to underscore-prefixed identifier '{node.id}' is forbidden.",
                rule="forbidden_underscore_identifier",
            )
        if node.id in FORBIDDEN_NAMES:
            raise self._error(
                node,
                f"Identifier '{node.id}' is blocked by security policy.",
                rule="forbidden_identifier",
            )
        if isinstance(node.ctx, ast.Load):
            if (
                node.id in self.module_aliases
                or node.id == SANDBOX_HELPER_MODULE
                or (self.helper_param_name is not None and node.id == self.helper_param_name)
            ):
                raise self._error(
                    node,
                    f"Module alias '{node.id}' cannot be referenced as a standalone value.",
                    rule="module_object_escape_blocked",
                )
            if (
                not self._is_bound(node.id)
                and node.id not in SAFE_BUILTINS
                and node.id not in SANDBOX_HELPER_FUNCTIONS
                and node.id not in PREIMPORTED_SAFE_SYMBOLS
            ):
                raise self._error(
                    node,
                    f"Identifier '{node.id}' is not defined or not in SAFE_BUILTINS.",
                    rule="disallowed_or_unbound_name",
                )

    def visit_Constant(self, node: ast.Constant) -> None:
        val_type = type(node.value)
        if val_type not in (str, int, float, bool, type(None)):
            raise self._error(
                node,
                f"Literal type '{val_type.__name__}' is not permitted.",
                rule="disallowed_constant_type",
            )


def validate_code(code: str, *, entrypoint: str = "transform") -> ASTValidationReport:
    """Validate untrusted Python mapping code against SyncForge's static AST gate.

    Raises ``ASTSecurityError`` or ``SanitizationError`` on any violation.
    """
    clean_entrypoint = sanitize_identifier(entrypoint, field_name="entrypoint")
    _precheck_source(code)

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise ASTSecurityError(
            f"Python syntax error: {exc.msg}",
            rule="syntax_error",
            lineno=exc.lineno,
            col_offset=exc.offset,
        ) from exc
    except (RecursionError, MemoryError, ValueError) as exc:
        raise ASTSecurityError(
            f"Code failed safe AST parsing ({type(exc).__name__}).",
            rule="ast_parse_failure",
        ) from exc

    node_count, max_depth = _measure_and_check_node_allowlist(tree)

    validator = _ZeroTrustASTValidator(entrypoint=clean_entrypoint)
    assert isinstance(tree, ast.Module)
    validator.validate_module(tree)

    return ASTValidationReport(
        entrypoint=clean_entrypoint,
        node_count=node_count,
        max_depth=max_depth,
        imported_modules=tuple(sorted(validator.imported_modules)),
    )
