"""Bounded arithmetic without Python eval or access to the host."""

from __future__ import annotations

import ast
import math
import operator
from fractions import Fraction

from pydantic import BaseModel, ConfigDict, Field

from deskpilot.adapters.base import ToolContext, ToolError, ToolSpec, VerifyResult
from deskpilot.adapters.registry import ToolRegistry
from deskpilot.policy.types import RiskClass


class CalculateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    expression: str = Field(min_length=1, max_length=120)


class CalculateResult(BaseModel):
    expression: str
    result: float


_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def calculate(expression: str) -> float:
    try:
        tree = ast.parse(expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 50:
            raise ValueError("expression too complex")

        def visit(node: ast.AST, depth: int = 0) -> float:
            if depth > 12:
                raise ValueError("expression too deep")
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                value = float(node.value)
            elif isinstance(node, ast.Name) and node.id == "pi":
                value = math.pi
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                v = visit(node.operand, depth + 1)
                value = v if isinstance(node.op, ast.UAdd) else -v
            elif isinstance(node, ast.BinOp) and type(node.op) in _OPS:
                value = _OPS[type(node.op)](
                    visit(node.left, depth + 1), visit(node.right, depth + 1)
                )
            else:
                raise ValueError("unsupported expression")
            if not math.isfinite(value) or abs(value) > 1e100:
                raise ValueError("result out of range")
            return value

        return visit(tree.body)
    except (SyntaxError, ValueError, OverflowError, ZeroDivisionError, RecursionError) as exc:
        raise ToolError("invalid_args", "invalid or out-of-range arithmetic expression") from exc


def _run(args: CalculateArgs, _ctx: ToolContext) -> CalculateResult:
    return CalculateResult(expression=args.expression, result=calculate(args.expression))


def _verify(args: CalculateArgs, result: CalculateResult, _ctx: ToolContext) -> VerifyResult:
    """Check with exact rational arithmetic, independently of the float evaluator."""
    try:
        tree = ast.parse(args.expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 50:
            raise ValueError("expression too complex")

        def exact(node: ast.AST, depth: int = 0) -> Fraction:
            if depth > 12:
                raise ValueError("expression too deep")
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                number = float(node.value)
                if not math.isfinite(number) or abs(number) > 1e100:
                    raise ValueError("out of range")
                value = Fraction.from_float(number)
            elif isinstance(node, ast.Name) and node.id == "pi":
                value = Fraction.from_float(math.pi)
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                value = exact(node.operand, depth + 1)
                if isinstance(node.op, ast.USub):
                    value = -value
            elif isinstance(node, ast.BinOp):
                left, right = exact(node.left, depth + 1), exact(node.right, depth + 1)
                if isinstance(node.op, ast.Add):
                    value = left + right
                elif isinstance(node.op, ast.Sub):
                    value = left - right
                elif isinstance(node.op, ast.Mult):
                    value = left * right
                elif isinstance(node.op, ast.Div):
                    value = left / right
                else:
                    raise ValueError("unsupported expression")
            else:
                raise ValueError("unsupported expression")
            # Round at every node, then apply the evaluator's float boundary.
            rounded = float(value)
            if not math.isfinite(rounded) or abs(rounded) > 1e100:
                raise ValueError("out of range")
            return Fraction.from_float(rounded)

        expected = float(exact(tree.body))
        ok = (
            result.expression == args.expression
            and math.isfinite(result.result)
            and result.result == expected
        )
    except (SyntaxError, ValueError, OverflowError, ZeroDivisionError, RecursionError):
        ok = False
    return VerifyResult(ok=ok, detail="arithmetic checked")


def register_calculator_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="math.calculate",
            description="Calculate bounded arithmetic with +, -, *, /, parentheses and pi.",
            args_model=CalculateArgs,
            result_model=CalculateResult,
            risk=RiskClass.READ,
            execute=_run,
            mock=_run,
            verify=_verify,
        )
    )
