"""Cheap compile() and pyflakes-style preflight checks before Docker sandbox startup."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from app.security.ast_guard import (
    ALLOWED_MODULE_SYMBOLS,
    PREIMPORTED_SAFE_SYMBOLS,
    SAFE_BUILTINS,
    SANDBOX_HELPER_FUNCTIONS,
    SANDBOX_HELPER_MODULE,
    sanitize_identifier,
)


class PreflightError(ValueError):
    """Structured preflight error raised before invoking Docker (zero raw customer data)."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        line: int | None = None,
    ) -> None:
        self.code = code
        self.line = line
        self.message = message[:240]
        loc = f" (line {line})" if line is not None else ""
        super().__init__(f"{self.message}{loc}")

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "line": self.line,
            "message": self.message,
        }


def run_compile_preflight(code: str, *, entrypoint: str = "transform") -> None:
    """Verify code compiles cleanly without SyntaxError, IndentationError, or TabError."""
    if not isinstance(code, str) or not code.strip():
        raise PreflightError("Generated code is empty.", code="empty_code", line=1)

    try:
        compile(code, "<preflight>", "exec")
    except IndentationError as exc:
        code_name = "tab_error" if isinstance(exc, TabError) else "indentation_error"
        raise PreflightError(
            f"{type(exc).__name__}: {exc.msg or 'unexpected indentation'}",
            code=code_name,
            line=exc.lineno,
        ) from exc
    except SyntaxError as exc:
        raise PreflightError(
            f"SyntaxError: {exc.msg or 'invalid syntax'}",
            code="syntax_error",
            line=exc.lineno,
        ) from exc

    sanitize_identifier(entrypoint, field_name="entrypoint")


@dataclass(frozen=True)
class _FunctionAnalysisResult:
    returns_count: int
    raises_count: int


def _collect_target_names(target: ast.AST, out: set[str]) -> None:
    if isinstance(target, ast.Name):
        out.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_target_names(elt, out)
    elif isinstance(target, ast.Starred):
        _collect_target_names(target.value, out)


def _collect_all_local_bindings(fn_node: ast.FunctionDef) -> set[str]:
    """Collect variables bound anywhere in the local scope of ``fn_node`` (excluding nested defs)."""
    bound: set[str] = set()
    for arg in [*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs]:
        bound.add(arg.arg)
    if fn_node.args.vararg:
        bound.add(fn_node.args.vararg.arg)
    if fn_node.args.kwarg:
        bound.add(fn_node.args.kwarg.arg)

    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            if isinstance(node, ast.FunctionDef):
                bound.add(node.name)
            continue
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                _collect_target_names(tgt, bound)
        elif isinstance(node, ast.AnnAssign):
            _collect_target_names(node.target, bound)
        elif isinstance(node, ast.AugAssign):
            _collect_target_names(node.target, bound)
        elif isinstance(node, ast.For):
            _collect_target_names(node.target, bound)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound.add(alias.asname or alias.name)
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                stack.append(child)
    return bound


def _check_function_pyflakes(
    fn_node: ast.FunctionDef,
    *,
    global_bound: set[str],
    helper_param_name: str | None,
) -> _FunctionAnalysisResult:
    """Walk statements in order to catch undefined names, UnboundLocalError, invalid h.<attr>, and missing returns."""
    local_assigned_anywhere = _collect_all_local_bindings(fn_node)
    scope: set[str] = set()
    for arg in [*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs]:
        scope.add(arg.arg)

    returns_count = 0
    raises_count = 0

    def _check_expr(expr: ast.AST, comp_scopes: list[set[str]]) -> None:
        if isinstance(expr, ast.Name):
            if not isinstance(expr.ctx, ast.Load):
                return
            name = expr.id
            in_comp = any(name in cs for cs in comp_scopes)
            if in_comp or name in scope:
                return
            if name in local_assigned_anywhere:
                raise PreflightError(
                    f"Local variable '{name}' referenced before assignment.",
                    code="unbound_local",
                    line=getattr(expr, "lineno", None),
                )
            if (
                name in global_bound
                or name in SAFE_BUILTINS
                or name in SANDBOX_HELPER_FUNCTIONS
                or name in PREIMPORTED_SAFE_SYMBOLS
                or name == SANDBOX_HELPER_MODULE
            ):
                return
            raise PreflightError(
                f"Undefined name '{name}'.",
                code="undefined_name",
                line=getattr(expr, "lineno", None),
            )
        if isinstance(expr, ast.Attribute):
            if (
                helper_param_name
                and isinstance(expr.value, ast.Name)
                and expr.value.id == helper_param_name
                and expr.attr not in SANDBOX_HELPER_FUNCTIONS
            ):
                raise PreflightError(
                    f"Unknown sandbox helper '{helper_param_name}.{expr.attr}'.",
                    code="invalid_helper_method",
                    line=getattr(expr, "lineno", None),
                )
            _check_expr(expr.value, comp_scopes)
            return
        if isinstance(expr, ast.Call):
            seen_kw: set[str] = set()
            for kw in expr.keywords:
                if kw.arg is not None:
                    if kw.arg in seen_kw:
                        raise PreflightError(
                            f"Duplicate keyword argument '{kw.arg}'.",
                            code="duplicate_kwarg",
                            line=getattr(kw, "lineno", None),
                        )
                    seen_kw.add(kw.arg)
            _check_expr(expr.func, comp_scopes)
            for a in expr.args:
                _check_expr(a, comp_scopes)
            for kw in expr.keywords:
                _check_expr(kw.value, comp_scopes)
            return
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            comp_local: set[str] = set()
            new_scopes = [*comp_scopes, comp_local]
            for idx, gen in enumerate(expr.generators):
                iter_scopes = comp_scopes if idx == 0 else new_scopes
                _check_expr(gen.iter, iter_scopes)
                _collect_target_names(gen.target, comp_local)
                for cond in gen.ifs:
                    _check_expr(cond, new_scopes)
            if isinstance(expr, ast.DictComp):
                _check_expr(expr.key, new_scopes)
                _check_expr(expr.value, new_scopes)
            else:
                _check_expr(expr.elt, new_scopes)
            return
        if isinstance(expr, ast.Lambda):
            lam_scope = {arg.arg for arg in [*expr.args.posonlyargs, *expr.args.args, *expr.args.kwonlyargs]}
            _check_expr(expr.body, [*comp_scopes, lam_scope])
            return
        for child in ast.iter_child_nodes(expr):
            _check_expr(child, comp_scopes)

    def _walk_stmts(stmts: list[ast.stmt]) -> None:
        nonlocal returns_count, raises_count
        for stmt in stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                raise PreflightError(
                    "Imports inside transform body are disallowed; use pre-imported helpers via `h.`.",
                    code="disallowed_import_in_body",
                    line=getattr(stmt, "lineno", None),
                )
            if isinstance(stmt, ast.Return):
                returns_count += 1
                if stmt.value is not None:
                    _check_expr(stmt.value, [])
                continue
            if isinstance(stmt, ast.Assign):
                _check_expr(stmt.value, [])
                for tgt in stmt.targets:
                    _collect_target_names(tgt, scope)
                continue
            if isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    _check_expr(stmt.value, [])
                _collect_target_names(stmt.target, scope)
                continue
            if isinstance(stmt, ast.AugAssign):
                if isinstance(stmt.target, ast.Name) and stmt.target.id not in scope:
                    raise PreflightError(
                        f"Local variable '{stmt.target.id}' referenced before assignment.",
                        code="unbound_local",
                        line=getattr(stmt, "lineno", None),
                    )
                _check_expr(stmt.value, [])
                _collect_target_names(stmt.target, scope)
                continue
            if isinstance(stmt, ast.For):
                _check_expr(stmt.iter, [])
                _collect_target_names(stmt.target, scope)
                _walk_stmts(stmt.body)
                _walk_stmts(stmt.orelse)
                continue
            if isinstance(stmt, ast.If):
                _check_expr(stmt.test, [])
                before_scope = set(scope)
                _walk_stmts(stmt.body)
                body_scope = set(scope)
                if stmt.orelse:
                    scope.clear()
                    scope.update(before_scope)
                    _walk_stmts(stmt.orelse)
                    scope.update(body_scope)
                continue
            if isinstance(stmt, ast.Try):
                _walk_stmts(stmt.body)
                for handler in stmt.handlers:
                    if handler.type is not None:
                        _check_expr(handler.type, [])
                    if handler.name:
                        scope.add(handler.name)
                    _walk_stmts(handler.body)
                _walk_stmts(stmt.orelse)
                _walk_stmts(stmt.finalbody)
                continue
            if isinstance(stmt, ast.Expr):
                _check_expr(stmt.value, [])
                continue
            if isinstance(stmt, ast.Raise):
                raises_count += 1
                if stmt.exc is not None:
                    _check_expr(stmt.exc, [])
                continue
            if isinstance(stmt, ast.FunctionDef):
                scope.add(stmt.name)
                nested_helper = "h" if (len(stmt.args.args) >= 2 and stmt.args.args[1].arg == "h") else None
                _check_function_pyflakes(stmt, global_bound=global_bound | scope, helper_param_name=nested_helper)
                continue

    _walk_stmts(fn_node.body)
    return _FunctionAnalysisResult(returns_count=returns_count, raises_count=raises_count)


def run_pyflakes_preflight(
    code: str,
    *,
    entrypoint: str = "transform",
    template_mode: bool = False,
) -> None:
    """Run static pyflakes-style checks on already AST-validated code before Docker startup."""
    tree = ast.parse(code, mode="exec")
    global_bound: set[str] = set()
    entrypoint_node: ast.FunctionDef | None = None

    for stmt in tree.body:
        if template_mode and isinstance(stmt, (ast.Import, ast.ImportFrom)):
            raise PreflightError(
                "Module-level imports are disallowed in template mode; use pre-imported helpers via `h.`.",
                code="disallowed_import_in_template",
                line=getattr(stmt, "lineno", None),
            )
        if isinstance(stmt, ast.FunctionDef):
            global_bound.add(stmt.name)
            if stmt.name == entrypoint:
                entrypoint_node = stmt
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                _collect_target_names(tgt, global_bound)
        elif isinstance(stmt, ast.AnnAssign):
            _collect_target_names(stmt.target, global_bound)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                global_bound.add(alias.asname or alias.name)
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                if stmt.module in ALLOWED_MODULE_SYMBOLS or stmt.module == SANDBOX_HELPER_MODULE:
                    global_bound.add(alias.asname or alias.name)

    if entrypoint_node is None:
        raise PreflightError(
            f"Missing entrypoint function '{entrypoint}'.",
            code="missing_entrypoint",
            line=1,
        )

    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            pos_args = [*stmt.args.posonlyargs, *stmt.args.args]
            h_param = "h" if (len(pos_args) >= 2 and pos_args[1].arg == "h") else None
            res = _check_function_pyflakes(stmt, global_bound=global_bound, helper_param_name=h_param)
            if stmt is entrypoint_node and res.returns_count == 0 and res.raises_count == 0:
                raise PreflightError(
                    f"Function '{entrypoint}' has no return statement.",
                    code="missing_return",
                    line=stmt.lineno,
                )
