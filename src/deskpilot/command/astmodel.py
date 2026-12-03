"""Flat, immutable model of a PowerShell AST as produced by the parser."""

from pydantic import BaseModel, ConfigDict


class AstNode(BaseModel):
    """One AST node. Offsets are UTF-16 code units: never slice text by them."""

    model_config = ConfigDict(frozen=True)

    index: int
    parent: int | None
    type: str
    start: int
    end: int
    name: str | None = None  # command name / parameter name / variable name
    value: str | None = None  # constant value
    op: str | None = None  # invocation operator, token kind
    string_type: str | None = None  # BareWord / SingleQuoted / DoubleQuoted / ...
    splat: bool = False  # variable used as @name


class ParseResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    nodes: tuple[AstNode, ...]
    errors: tuple[str, ...]  # parse error ids


class ParseFailed(Exception):
    """Parsing was impossible (gate, timeout, missing exe, bad output). Callers deny."""
