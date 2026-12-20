import math

import pytest

from deskpilot.adapters.base import ToolError
from deskpilot.adapters.calculator import calculate
from deskpilot.router import RouteKind, route
from deskpilot.settings import Settings


def test_arithmetic_is_bounded():
    assert calculate("2*pi*6") == 12 * math.pi
    for expression in ("__import__('os')", "2**100", "1/0", "1e300", "[1]"):
        with pytest.raises(ToolError):
            calculate(expression)


def test_routes_only_unambiguous_calculations():
    settings = Settings()
    for goal in (
        "calculate 2 + 3",
        "find circumference of a circle with radius 6",
        "найди длину окружности радиусом 6",
    ):
        decision = route(goal, settings, "run")
        assert decision.kind is RouteKind.FAST_PATH
        assert decision.action.tool == "math.calculate"
    assert route("open Calculator and calculate 2+3", settings, "run").kind is RouteKind.MODEL


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows paths")
def test_fast_path_returns_answer(tmp_path):
    from deskpilot.agent import build_deps, run_goal

    settings = Settings(allowed_roots=(tmp_path,), language="en")
    deps = build_deps(
        settings,
        "calculate 2 + 3",
        chat_factory=lambda _: None,
        trace_path=tmp_path / "trace.jsonl",
    )
    result = run_goal("calculate 2 + 3", deps)
    assert result.summary == "5.0"
    assert result.model_calls == 0


def test_spoken_calculation():
    settings = Settings()
    for goal in (
        "просто посчитай длину окружности с радиусом шесть",
        "посчитай 2 умножить на 3",
    ):
        assert route(goal, settings, "run").kind is RouteKind.FAST_PATH


def test_spoken_other_digits():
    settings = Settings()
    goal = "посчитай два умножить на девять"
    decision = route(goal, settings, "run")
    assert decision.kind is RouteKind.FAST_PATH
    assert decision.action.args["expression"] == "2 * 9"


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("2+3*4", 14.0),
        ("(2+3)*4", 20.0),
        ("1/10+2/10", 0.30000000000000004),
        ("1e16+1-1e16", 0.0),
        ("1e100", 1e100),
        ("-pi", -math.pi),
    ],
)
def test_independent_verifier(expression, expected):
    from deskpilot.adapters.calculator import CalculateArgs, CalculateResult, _verify

    args = CalculateArgs(expression=expression)
    assert calculate(expression) == expected
    assert _verify(args, CalculateResult(expression=expression, result=expected), None).ok
    assert not _verify(
        args, CalculateResult(expression=expression, result=expected + 1e90), None
    ).ok


def test_verifier_rejects_unsafe_expression():
    from deskpilot.adapters.calculator import CalculateArgs, CalculateResult, _verify

    args = CalculateArgs(expression="__import__('os')")
    assert not _verify(args, CalculateResult(expression=args.expression, result=0), None).ok


def test_verifier_is_independent_and_exact(monkeypatch):
    import ast
    import operator

    from deskpilot.adapters.calculator import _OPS, CalculateArgs, CalculateResult, _verify

    args = CalculateArgs(expression="1-1")
    assert not _verify(args, CalculateResult(expression=args.expression, result=1e-13), None).ok
    monkeypatch.setitem(_OPS, ast.Sub, operator.add)
    assert not _verify(args, CalculateResult(expression=args.expression, result=2), None).ok
    near = CalculateArgs(expression="1e100+1")
    assert _verify(near, CalculateResult(expression=near.expression, result=1e100), None).ok
