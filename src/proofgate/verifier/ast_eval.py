"""Zero-eval Safe AST policy expression validator and evaluator."""

from __future__ import annotations

import ast
import operator
from decimal import Decimal, DecimalException, DivisionByZero, localcontext
from typing import Any

from proofgate.errors import (
    MissingFieldError,
    PolicySecurityError,
    PolicySyntaxError,
    VerificationEvaluationError,
)
from proofgate.graph.builder import to_decimal

MAX_EXPR_LENGTH = 512
MAX_AST_DEPTH = 20

ALLOWED_ROOT_NAMES = frozenset({"claim", "source", "line_items", "meta"})

MAX_DECIMAL_MAGNITUDE = Decimal("1e18")


def _bounded_decimal(value: Any) -> Decimal:
    d = value if isinstance(value, Decimal) else to_decimal(value)
    if not isinstance(d, Decimal):
        # to_decimal already declined it (text, exponent notation, out of range).
        raise ValueError(f"Not a plain bounded number: {str(value)[:40]!r}")
    if d.is_finite() and abs(d) > MAX_DECIMAL_MAGNITUDE:
        raise ValueError(f"Value exceeds max magnitude {MAX_DECIMAL_MAGNITUDE}: {d}")
    return d


def _bounded_decimals(*values: Any) -> tuple[Decimal, ...]:
    return tuple(_bounded_decimal(v) for v in values)

def _safe_within(actual: Any, expected: Any, tol: Any) -> bool:
    """Return True if actual is within tolerance of expected.

    Returns False (never crashes) for non-numeric, None, or out-of-range values.
    """
    try:
        with localcontext() as ctx:
            ctx.Emax, ctx.Emin = 999999, -999999
            a, e, t = _bounded_decimals(actual, expected, tol)
            return abs(a - e) <= t
    except (DecimalException, ValueError, TypeError):
        return False


def _safe_all_within(values: Any, expected: Any, tol: Any) -> bool:
    """Return True if every value in values is within tolerance of expected.

    Returns False (never crashes) for non-numeric, None, or out-of-range values.
    """
    try:
        with localcontext() as ctx:
            ctx.Emax, ctx.Emin = 999999, -999999
            e, t = _bounded_decimals(expected, tol)[0], _bounded_decimals(expected, tol)[1]
            return all(abs(_bounded_decimal(v) - e) <= t for v in values)
    except (DecimalException, ValueError, TypeError):
        return False


ALLOWED_FUNCTIONS: dict[str, Any] = {
    "abs": abs,
    "round": lambda val, ndigits=0: round(val, int(ndigits)),
    "min": lambda *args: min(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else min(args),
    "max": lambda *args: max(args[0]) if len(args) == 1 and isinstance(args[0], (list, tuple)) else max(args),
    "sum": lambda items: sum(items, Decimal("0")),
    "len": len,
    "Decimal": lambda val: _bounded_decimal(val),
    "within": _safe_within,
    "all_within": _safe_all_within,
}

BINARY_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}

UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

COMPARE_OPS: dict[type[ast.cmpop], Any] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda left, right: left in right,
    ast.NotIn: lambda left, right: left not in right,
}

ALLOWED_AST_NODES = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.Constant,
    ast.Name,
    ast.Attribute,
    ast.Subscript,
    ast.List,
    ast.Tuple,
    ast.Call,
    ast.Load,
    *BINARY_OPS.keys(),
    *UNARY_OPS.keys(),
    ast.And,
    ast.Or,
    *COMPARE_OPS.keys(),
)


class DictNamespace:
    """Read-only attribute wrapper over a dictionary with strict dunder protection."""

    def __init__(self, data: dict[str, Any], name: str = "object") -> None:
        self._data = data
        self._name = name

    def get_field(self, attr: str) -> Any:
        if attr.startswith("_"):
            raise PolicySecurityError(f"Access to private/dunder attribute '{attr}' is forbidden")
        if attr not in self._data:
            raise MissingFieldError(f"Missing field '{self._name}.{attr}'")
        return _wrap_value(self._data[attr], f"{self._name}.{attr}")


class CollectionProxy:
    """Read-only list wrapper supporting field projection (e.g. line_items.amount)."""

    def __init__(self, items: list[Any], name: str = "collection") -> None:
        self._items = items
        self._name = name

    def project(self, attr: str) -> list[Any]:
        if attr.startswith("_"):
            raise PolicySecurityError(f"Access to private/dunder attribute '{attr}' is forbidden")
        projected: list[Any] = []
        for idx, item in enumerate(self._items):
            if not isinstance(item, dict) or attr not in item:
                raise MissingFieldError(f"Missing field '{self._name}[{idx}].{attr}'")
            projected.append(_wrap_value(item[attr], f"{self._name}[{idx}].{attr}"))
        return projected

    def get_index(self, index: int) -> Any:
        try:
            item = self._items[index]
        except IndexError as exc:
            raise VerificationEvaluationError(f"Index {index} out of bounds on '{self._name}'") from exc
        return _wrap_value(item, f"{self._name}[{index}]")

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        for idx, item in enumerate(self._items):
            yield _wrap_value(item, f"{self._name}[{idx}]")


def _wrap_value(value: Any, path: str) -> Any:
    if isinstance(value, dict):
        return DictNamespace(value, path)
    if isinstance(value, list):
        return CollectionProxy(value, path)
    return to_decimal(value)


def _check_depth(node: ast.AST, depth: int = 1) -> None:
    if depth > MAX_AST_DEPTH:
        raise PolicySecurityError(f"AST expression exceeds max depth of {MAX_AST_DEPTH}")
    for child in ast.iter_child_nodes(node):
        _check_depth(child, depth + 1)


def _validate_ast(tree: ast.AST) -> None:
    _check_depth(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_AST_NODES):
            raise PolicySecurityError(f"Disallowed AST node '{type(node).__name__}'")

        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise PolicySecurityError(f"Private/dunder attribute access '{node.attr}' is forbidden")

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise PolicySecurityError("Only direct calls to whitelisted functions are allowed")
            if node.func.id not in ALLOWED_FUNCTIONS:
                raise PolicySecurityError(f"Call to unapproved function '{node.func.id}' is forbidden")
            if node.keywords:
                raise PolicySecurityError("Keyword arguments in policy calls are forbidden")
            for arg in node.args:
                if isinstance(arg, ast.Starred):
                    raise PolicySecurityError("Starred arguments are forbidden")

    # Validate Name loads separately so function calls don't fail root-name checks
    _validate_names(tree)


def _validate_names(node: ast.AST, *, is_call_func: bool = False) -> None:
    if isinstance(node, ast.Name):
        if is_call_func:
            if node.id not in ALLOWED_FUNCTIONS:
                raise PolicySecurityError(f"Unapproved function '{node.id}'")
        elif node.id not in ALLOWED_ROOT_NAMES:
            raise PolicySecurityError(f"Access to unknown identifier '{node.id}' is forbidden")
        return

    if isinstance(node, ast.Call):
        _validate_names(node.func, is_call_func=True)
        for arg in node.args:
            _validate_names(arg, is_call_func=False)
        return

    for child in ast.iter_child_nodes(node):
        _validate_names(child, is_call_func=False)


class SafeASTEvaluator:
    """Compile and evaluate safe boolean/numeric invariant expressions without eval()."""

    @staticmethod
    def compile(expr: str) -> ast.Expression:
        if not isinstance(expr, str) or not expr.strip():
            raise PolicySyntaxError("Policy expression must be a non-empty string")
        if len(expr) > MAX_EXPR_LENGTH:
            raise PolicySecurityError(f"Expression exceeds max length of {MAX_EXPR_LENGTH} chars")
        try:
            tree = ast.parse(expr, mode="eval")
        except SyntaxError as exc:
            raise PolicySyntaxError(f"Invalid invariant syntax: {exc.msg}") from exc
        _validate_ast(tree)
        return tree

    @classmethod
    def evaluate(cls, expr: str, context: dict[str, Any]) -> Any:
        tree = cls.compile(expr)
        env = {
            root: _wrap_value(context[root], root)
            for root in ALLOWED_ROOT_NAMES
            if root in context
        }
        return cls._eval_node(tree.body, env)

    @classmethod
    def _eval_node(cls, node: ast.AST, env: dict[str, Any]) -> Any:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return Decimal(str(node.value))
            if isinstance(node.value, (str, bool, type(None))):
                return node.value
            raise PolicySecurityError(f"Unsupported constant type '{type(node.value).__name__}'")

        if isinstance(node, ast.Name):
            if node.id not in env:
                raise VerificationEvaluationError(f"Context root '{node.id}' is unavailable")
            return env[node.id]

        if isinstance(node, ast.Attribute):
            target = cls._eval_node(node.value, env)
            if isinstance(target, DictNamespace):
                return target.get_field(node.attr)
            if isinstance(target, CollectionProxy):
                return target.project(node.attr)
            # Reached when AI output has a scalar where the policy expects an object:
            # a data error that must fail the rule, not a policy violation.
            raise VerificationEvaluationError(
                f"Attribute '{node.attr}' is unavailable on {type(target).__name__}"
            )

        if isinstance(node, ast.Subscript):
            target = cls._eval_node(node.value, env)
            idx = cls._eval_node(node.slice, env)
            if isinstance(target, DictNamespace) and isinstance(idx, str):
                return target.get_field(idx)
            if isinstance(target, CollectionProxy) and isinstance(idx, Decimal):
                return target.get_index(int(idx))
            raise VerificationEvaluationError("Unsupported subscript access")

        if isinstance(node, ast.List):
            return [cls._eval_node(el, env) for el in node.elts]

        if isinstance(node, ast.Tuple):
            return tuple(cls._eval_node(el, env) for el in node.elts)

        if isinstance(node, ast.UnaryOp):
            operand = cls._eval_node(node.operand, env)
            try:
                return UNARY_OPS[type(node.op)](operand)
            except (TypeError, DecimalException) as exc:
                raise VerificationEvaluationError(f"Invalid unary operand: {exc}") from exc

        if isinstance(node, ast.BinOp):
            left = cls._eval_node(node.left, env)
            right = cls._eval_node(node.right, env)
            try:
                with localcontext() as ctx:
                    ctx.Emax, ctx.Emin = 999999, -999999
                    return BINARY_OPS[type(node.op)](_bounded_decimal(left), _bounded_decimal(right))
            except (ZeroDivisionError, DivisionByZero) as exc:
                raise VerificationEvaluationError("Division by zero during invariant evaluation") from exc
            except (TypeError, DecimalException, ValueError) as exc:
                raise VerificationEvaluationError(f"Invalid arithmetic operands: {exc}") from exc

        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                for val_node in node.values:
                    if not cls._eval_node(val_node, env):
                        return False
                return True
            if isinstance(node.op, ast.Or):
                for val_node in node.values:
                    if cls._eval_node(val_node, env):
                        return True
                return False

        if isinstance(node, ast.Compare):
            left = cls._eval_node(node.left, env)
            for op, comp_node in zip(node.ops, node.comparators, strict=True):
                right = cls._eval_node(comp_node, env)
                try:
                    if not COMPARE_OPS[type(op)](left, right):
                        return False
                except (TypeError, DecimalException) as exc:
                    raise VerificationEvaluationError(
                        f"Invalid comparison operands: {exc}"
                    ) from exc
                left = right
            return True

        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            fn = ALLOWED_FUNCTIONS[node.func.id]
            args = [cls._eval_node(arg, env) for arg in node.args]
            try:
                return fn(*args)
            except (TypeError, ValueError, OverflowError, DecimalException) as exc:
                raise VerificationEvaluationError(f"Function '{node.func.id}' failed: {exc}") from exc

        raise PolicySecurityError(f"Unhandled AST node '{type(node).__name__}'")
