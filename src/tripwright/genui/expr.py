"""Pure deterministic recursive-descent arithmetic parser and integer-cent evaluator.

Compiles human-readable PageDoc v1 formula strings into a 12-operator pure JSON-AST
that evaluates identically (cent-for-cent, zero eval, zero floating-point drift) in
both Python and the embedded <12 KB browser/miniapp JS runtime.
"""
from __future__ import annotations

import re
from typing import Any

MAX_AST_DEPTH = 24
MAX_SAFE_INT = 9_007_199_254_740_991  # 2**53 - 1: exact parity with JS safe integers
MAX_EXPR_CHARS = 1024

OPERATORS: frozenset[str] = frozenset({
    "add", "sub", "mul", "roundDiv", "ceilDiv",
    "min", "max", "if", "eq", "gte", "and", "or",
})

ALLOWED_FUNCTIONS: frozenset[str] = frozenset({
    "min", "max", "sum", "round", "clamp", "if_else", "ceil_div", "round_div",
})

_FORBIDDEN_IDENTIFIERS: frozenset[str] = frozenset({
    "eval", "exec", "import", "lambda", "for", "in", "def", "class", "return",
    "yield", "await", "async", "global", "nonlocal", "with", "try", "except",
    "raise", "del", "assert", "pass", "break", "continue", "while", "from",
    "as", "is", "constructor", "prototype", "window", "document", "globalThis",
    "Function", "process", "require", "this", "super", "new", "delete", "typeof",
    "void", "null", "undefined", "None", "builtins", "globals", "locals", "open",
})

_LEAF_KEYS: frozenset[str] = frozenset({"$const", "$var", "$fare", "$control", "$formula", "$assumption"})

JSON_AST_SPEC: dict[str, Any] = {
    "version": "1.0",
    "unit": "integer_minor_cents",
    "maxDepth": MAX_AST_DEPTH,
    "maxSafeBits": 53,
    "divByZeroResult": 0,
    "operators": sorted(OPERATORS),
    "leafNodes": ["$const", "$var", "$fare", "$control", "$formula", "$assumption"],
    "roundDivMode": "half_away_from_zero",
    "ceilDivMode": "mathematical_ceil",
}


class FormulaError(ValueError):
    """Base error for formula parsing, validation, or evaluation."""


class FormulaSyntaxError(FormulaError):
    """Raised when a formula contains disallowed tokens, syntax, or calls."""


class FormulaDepthError(FormulaError):
    """Raised when parser nesting or AST depth exceeds MAX_AST_DEPTH."""


class FormulaEvalError(FormulaError):
    """Raised on invalid AST nodes, missing variables, cycles, or integer overflow."""


_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<NUMBER>[0-9]+)"
    r"|(?P<OP>==|!=|>=|<=|[+\-*/(),<>])"
    r"|(?P<IDENT>[A-Za-z][A-Za-z0-9_]*)"
    r"|(?P<BAD>.)"
    r")"
)


def _tokenize(expr: str) -> list[tuple[str, str]]:
    if not isinstance(expr, str):
        raise FormulaSyntaxError("Formula must be a string")
    text = expr.strip()
    if not text:
        raise FormulaSyntaxError("Formula must not be empty")
    if len(text) > MAX_EXPR_CHARS:
        raise FormulaSyntaxError(f"Formula exceeds maximum length ({MAX_EXPR_CHARS} chars)")
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if match is None:
            raise FormulaSyntaxError(f"Unexpected token at offset {pos}")
        pos = match.end()
        kind = match.lastgroup
        value = match.group(kind) if kind else ""
        if kind == "BAD":
            raise FormulaSyntaxError(f"Disallowed character {value!r} in formula")
        if kind == "NUMBER":
            if pos < len(text) and (text[pos] == "." or text[pos].isalpha() or text[pos] == "_"):
                raise FormulaSyntaxError("Decimal floats and suffixed numbers are disallowed; use integer cents")
            tokens.append(("NUMBER", value))
        elif kind == "IDENT":
            if value in ("and", "or", "not"):
                tokens.append(("KW", value))
            elif value in ("true", "True"):
                tokens.append(("BOOL", "1"))
            elif value in ("false", "False"):
                tokens.append(("BOOL", "0"))
            elif value in _FORBIDDEN_IDENTIFIERS:
                raise FormulaSyntaxError(f"Disallowed identifier {value!r}")
            else:
                tokens.append(("IDENT", value))
        else:
            tokens.append(("OP", value))
    return tokens


def _checked_int(value: int) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    if not isinstance(value, int):
        raise FormulaEvalError(f"Expected integer, got {type(value).__name__}")
    if abs(value) > MAX_SAFE_INT:
        raise FormulaEvalError(f"Integer overflow: |{value}| exceeds safe bound {MAX_SAFE_INT}")
    return value


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]], allowed_vars: set[str] | None, symbol_roles: dict[str, str] | None):
        self.tokens = tokens
        self.pos = 0
        self.depth = 0
        self.allowed_vars = allowed_vars
        self.symbol_roles = symbol_roles or {}

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_AST_DEPTH:
            raise FormulaDepthError(f"Formula nesting exceeds maximum depth {MAX_AST_DEPTH}")

    def _leave(self) -> None:
        self.depth -= 1

    def parse(self) -> dict[str, Any]:
        node = self._or()
        if self._peek() is not None:
            raise FormulaSyntaxError(f"Unexpected trailing token {self._peek()[1]!r}")
        if ast_depth(node) > MAX_AST_DEPTH:
            raise FormulaDepthError(f"Compiled AST depth exceeds maximum {MAX_AST_DEPTH}")
        return node

    def _or(self) -> dict[str, Any]:
        items = [self._and()]
        while self._peek() == ("KW", "or"):
            self._take()
            items.append(self._and())
        return items[0] if len(items) == 1 else {"op": "or", "args": items}

    def _and(self) -> dict[str, Any]:
        items = [self._not()]
        while self._peek() == ("KW", "and"):
            self._take()
            items.append(self._not())
        return items[0] if len(items) == 1 else {"op": "and", "args": items}

    def _not(self) -> dict[str, Any]:
        if self._peek() == ("KW", "not"):
            self._take()
            self._enter()
            try:
                operand = self._not()
            finally:
                self._leave()
            return {"op": "if", "args": [operand, {"$const": 0}, {"$const": 1}]}
        return self._cmp()

    def _cmp(self) -> dict[str, Any]:
        left = self._add()
        tok = self._peek()
        if tok and tok[0] == "OP" and tok[1] in ("==", "!=", ">=", "<=", ">", "<"):
            op = self._take()[1]
            right = self._add()
            if self._peek() and self._peek()[0] == "OP" and self._peek()[1] in ("==", "!=", ">=", "<=", ">", "<"):
                raise FormulaSyntaxError("Chained comparisons are not supported; combine with 'and'")
            if op == "==":
                return {"op": "eq", "args": [left, right]}
            if op == "!=":
                return {"op": "if", "args": [{"op": "eq", "args": [left, right]}, {"$const": 0}, {"$const": 1}]}
            if op == ">=":
                return {"op": "gte", "args": [left, right]}
            if op == "<=":
                return {"op": "gte", "args": [right, left]}
            if op == ">":
                return {"op": "if", "args": [{"op": "gte", "args": [right, left]}, {"$const": 0}, {"$const": 1}]}
            return {"op": "if", "args": [{"op": "gte", "args": [left, right]}, {"$const": 0}, {"$const": 1}]}
        return left

    def _add(self) -> dict[str, Any]:
        node = self._mul()
        while (tok := self._peek()) in (("OP", "+"), ("OP", "-")):
            op = self._take()[1]
            right = self._mul()
            if op == "+":
                if node.get("op") == "add":
                    node = {"op": "add", "args": [*node["args"], right]}
                else:
                    node = {"op": "add", "args": [node, right]}
            else:
                node = {"op": "sub", "args": [node, right]}
        return node

    def _mul(self) -> dict[str, Any]:
        node = self._unary()
        while (tok := self._peek()) in (("OP", "*"), ("OP", "/")):
            op = self._take()[1]
            right = self._unary()
            if op == "*":
                if node.get("op") == "mul":
                    node = {"op": "mul", "args": [*node["args"], right]}
                else:
                    node = {"op": "mul", "args": [node, right]}
            else:
                node = {"op": "roundDiv", "args": [node, right]}
        return node

    def _unary(self) -> dict[str, Any]:
        tok = self._peek()
        if tok in (("OP", "+"), ("OP", "-")):
            op = self._take()[1]
            self._enter()
            try:
                inner = self._unary()
            finally:
                self._leave()
            if op == "+":
                return inner
            if "$const" in inner:
                return {"$const": _checked_int(-inner["$const"])}
            return {"op": "sub", "args": [{"$const": 0}, inner]}
        return self._primary()

    def _primary(self) -> dict[str, Any]:
        tok = self._peek()
        if tok is None:
            raise FormulaSyntaxError("Unexpected end of formula")
        kind, value = tok
        if kind == "NUMBER":
            self._take()
            return {"$const": _checked_int(int(value))}
        if kind == "BOOL":
            self._take()
            return {"$const": int(value)}
        if tok == ("OP", "("):
            self._take()
            self._enter()
            try:
                node = self._or()
                if self._peek() != ("OP", ")"):
                    raise FormulaSyntaxError("Expected closing ')'")
                self._take()
                return node
            finally:
                self._leave()
        if kind == "IDENT":
            self._take()
            if self._peek() == ("OP", "("):
                return self._call(value)
            if self.allowed_vars is not None and value not in self.allowed_vars:
                raise FormulaSyntaxError(f"Unknown variable {value!r}")
            role = self.symbol_roles.get(value)
            if role in ("$fare", "$control", "$formula", "$assumption"):
                return {role: value}
            return {"$var": value}
        raise FormulaSyntaxError(f"Unexpected token {value!r}")

    def _call(self, name: str) -> dict[str, Any]:
        if name not in ALLOWED_FUNCTIONS:
            raise FormulaSyntaxError(f"Function {name!r} is not allowed")
        self._take()  # '('
        self._enter()
        try:
            args: list[dict[str, Any]] = []
            if self._peek() != ("OP", ")"):
                args.append(self._or())
                while self._peek() == ("OP", ","):
                    self._take()
                    args.append(self._or())
            if self._peek() != ("OP", ")"):
                raise FormulaSyntaxError(f"Expected ')' after arguments to {name}()")
            self._take()
        finally:
            self._leave()

        if name in ("min", "max"):
            if len(args) < 2:
                raise FormulaSyntaxError(f"{name}() requires at least 2 arguments")
            return {"op": name, "args": args}
        if name == "sum":
            if len(args) < 1:
                raise FormulaSyntaxError("sum() requires at least 1 argument")
            return args[0] if len(args) == 1 else {"op": "add", "args": args}
        if name == "round":
            if len(args) != 1:
                raise FormulaSyntaxError("round() requires exactly 1 argument")
            if args[0].get("op") == "roundDiv":
                return args[0]
            return {"op": "roundDiv", "args": [args[0], {"$const": 1}]}
        if name == "round_div":
            if len(args) != 2:
                raise FormulaSyntaxError("round_div() requires exactly 2 arguments")
            return {"op": "roundDiv", "args": args}
        if name == "ceil_div":
            if len(args) != 2:
                raise FormulaSyntaxError("ceil_div() requires exactly 2 arguments")
            return {"op": "ceilDiv", "args": args}
        if name == "clamp":
            if len(args) != 3:
                raise FormulaSyntaxError("clamp() requires exactly 3 arguments: clamp(x, lo, hi)")
            return {"op": "min", "args": [{"op": "max", "args": [args[0], args[1]]}, args[2]]}
        if name == "if_else":
            if len(args) != 3:
                raise FormulaSyntaxError("if_else() requires exactly 3 arguments: if_else(cond, then_val, else_val)")
            return {"op": "if", "args": args}
        raise FormulaSyntaxError(f"Unhandled function {name!r}")


def parse_formula(
    expr: str,
    *,
    allowed_vars: set[str] | None = None,
    symbol_roles: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse a human-readable arithmetic string into a pure 12-operator JSON-AST."""
    tokens = _tokenize(expr)
    return _Parser(tokens, allowed_vars=allowed_vars, symbol_roles=symbol_roles).parse()


def ast_depth(node: dict[str, Any]) -> int:
    """Return the nesting depth of a compiled JSON-AST node (leaf = 1)."""
    if not isinstance(node, dict):
        return 1
    args = node.get("args")
    if isinstance(args, list) and args:
        return 1 + max(ast_depth(child) for child in args)
    return 1


def ast_variables(node: dict[str, Any]) -> set[str]:
    """Collect all variable/symbol names referenced in an AST."""
    found: set[str] = set()
    if not isinstance(node, dict):
        return found
    for key in ("$var", "$fare", "$control", "$formula", "$assumption"):
        if key in node and isinstance(node[key], str):
            found.add(node[key])
    for child in node.get("args") or ():
        if isinstance(child, dict):
            found.update(ast_variables(child))
    return found


def ast_constants(node: dict[str, Any]) -> list[int]:
    """Collect all integer constant literals in an AST."""
    found: list[int] = []
    if not isinstance(node, dict):
        return found
    if "$const" in node and isinstance(node["$const"], int) and not isinstance(node["$const"], bool):
        found.append(node["$const"])
    for child in node.get("args") or ():
        if isinstance(child, dict):
            found.extend(ast_constants(child))
    return found


def bind_ast(node: dict[str, Any], symbol_roles: dict[str, str]) -> dict[str, Any]:
    """Rebind generic `$var` leaves to typed three-plane leaves (`$fare`, `$control`, `$assumption`, `$formula`)."""
    if "$var" in node:
        name = node["$var"]
        role = symbol_roles.get(name)
        return {role: name} if role in ("$fare", "$control", "$formula", "$assumption") else dict(node)
    if "op" in node:
        return {"op": node["op"], "args": [bind_ast(child, symbol_roles) for child in node.get("args", [])]}
    return dict(node)


def _round_div(a: int, b: int) -> int:
    if b == 0:
        return 0
    neg = (a < 0) ^ (b < 0)
    qa, qb = abs(a), abs(b)
    q, r = divmod(qa, qb)
    res = q + 1 if r * 2 >= qb else q
    return _checked_int(-res if neg else res)


def _ceil_div(a: int, b: int) -> int:
    if b == 0:
        return 0
    qa, qb = abs(a), abs(b)
    if (a >= 0) == (b > 0):
        return _checked_int((qa + qb - 1) // qb)
    return _checked_int(-(qa // qb))


def eval_ast(
    node: dict[str, Any],
    env: dict[str, int | bool],
    *,
    formulas: dict[str, dict[str, Any]] | None = None,
    max_depth: int = MAX_AST_DEPTH,
    _depth: int = 1,
    _seen: frozenset[str] = frozenset(),
) -> int:
    """Evaluate a compiled 12-operator JSON-AST strictly in integer cents (zero eval, zero float)."""
    if _depth > max_depth:
        raise FormulaDepthError(f"AST evaluation depth exceeds maximum {max_depth}")
    if not isinstance(node, dict):
        raise FormulaEvalError(f"AST node must be a dict, got {type(node).__name__}")

    if "$const" in node:
        return _checked_int(node["$const"])

    for leaf in ("$var", "$fare", "$control", "$assumption"):
        if leaf in node:
            name = node[leaf]
            if not isinstance(name, str) or name not in env:
                raise FormulaEvalError(f"Missing variable {name!r} ({leaf})")
            return _checked_int(env[name])

    if "$formula" in node:
        fname = node["$formula"]
        if not isinstance(fname, str):
            raise FormulaEvalError("Invalid $formula reference")
        if fname in env:
            return _checked_int(env[fname])
        if formulas is None or fname not in formulas:
            raise FormulaEvalError(f"Unknown formula reference {fname!r}")
        if fname in _seen:
            raise FormulaEvalError(f"Cyclic formula reference involving {fname!r}")
        return eval_ast(formulas[fname], env, formulas=formulas, max_depth=max_depth,
                        _depth=_depth + 1, _seen=_seen | {fname})

    op = node.get("op")
    if op not in OPERATORS:
        raise FormulaEvalError(f"Unsupported operator {op!r}")
    args = node.get("args")
    if not isinstance(args, list) or not args:
        raise FormulaEvalError(f"Operator {op!r} requires a non-empty args list")

    def ev(child: dict[str, Any]) -> int:
        return eval_ast(child, env, formulas=formulas, max_depth=max_depth, _depth=_depth + 1, _seen=_seen)

    if op == "if":
        if len(args) != 3:
            raise FormulaEvalError("'if' requires 3 args")
        return ev(args[1]) if ev(args[0]) != 0 else ev(args[2])
    if op == "and":
        for child in args:
            if ev(child) == 0:
                return 0
        return 1
    if op == "or":
        for child in args:
            if ev(child) != 0:
                return 1
        return 0

    vals = [ev(child) for child in args]
    if op == "add":
        acc = 0
        for v in vals:
            acc = _checked_int(acc + v)
        return acc
    if op == "sub":
        if len(vals) != 2:
            raise FormulaEvalError("'sub' requires 2 args")
        return _checked_int(vals[0] - vals[1])
    if op == "mul":
        acc = 1
        for v in vals:
            acc = _checked_int(acc * v)
        return acc
    if op == "roundDiv":
        if len(vals) != 2:
            raise FormulaEvalError("'roundDiv' requires 2 args")
        return _round_div(vals[0], vals[1])
    if op == "ceilDiv":
        if len(vals) != 2:
            raise FormulaEvalError("'ceilDiv' requires 2 args")
        return _ceil_div(vals[0], vals[1])
    if op == "min":
        return min(vals)
    if op == "max":
        return max(vals)
    if op == "eq":
        if len(vals) != 2:
            raise FormulaEvalError("'eq' requires 2 args")
        return 1 if vals[0] == vals[1] else 0
    if op == "gte":
        if len(vals) != 2:
            raise FormulaEvalError("'gte' requires 2 args")
        return 1 if vals[0] >= vals[1] else 0
    raise FormulaEvalError(f"Unhandled operator {op!r}")
