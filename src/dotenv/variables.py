"""Evaluation of dotenv assignment lists.

This module implements the evaluation algorithm from the POSIX-compliant
dotenv specification (`evaluation.md`). It walks the assignment nodes
produced by `dotenv.parser` against an environment mapping and an
override flag, producing the local scope (a mapping of names to values).

The entry point is `evaluate`, which matches the specification's
`evaluate(input, env, override)` signature used by the conformance
tests:

```python
>>> from dotenv.variables import evaluate
>>> evaluate("FOO=bar BAZ=${FOO}", env={}, override=False)
{'FOO': 'bar', 'BAZ': 'bar'}
```
"""

from __future__ import annotations

import os
from typing import Dict, List, Mapping, Optional

from .parser import Assignment, Characters, Expansion, Node, parse

__all__ = [
    "EvaluationError",
    "UndefinedVariable",
    "evaluate",
    "evaluate_nodes",
]


class EvaluationError(Exception):
    """Raised when evaluation of a parsed document fails.

    Corresponds to the "Evaluation error" outcomes of `evaluation.md`.
    """


class UndefinedVariable(EvaluationError):
    """Raised by the `?` and `:?` operators for a missing value.

    This is the `UndefinedVariable` error kind of the specification's
    conformance suite, which corresponds to the "Missing required value
    error" outcome of `evaluation.md`.
    """


def evaluate(
    text: str,
    env: Optional[Mapping[str, str]] = None,
    override: bool = False,
) -> Dict[str, str]:
    """Parse and evaluate a dotenv document (the full spec pipeline).

    This mirrors the conformance tests' `evaluate(input, env, override)`
    contract.

    Args:
        text: The document text.
        env: The environment to resolve names against, as defined by
            `evaluation.md`: an entry counts as defined when a real
            process environment would return a value for it. Defaults
            to `os.environ`; pass `{}` to evaluate in a closed,
            reproducible environment, which is what the conformance
            tests do.
        override: The override flag; defaults to `False`, per
            `evaluation.md`.

    Returns:
        The local scope: a dict mapping each assigned name to its
        evaluated string value.

    Raises:
        dotenv.parser.ParseError: If the document violates the grammar.
        EvaluationError: If evaluation fails.
        UndefinedVariable: If a `?` or `:?` expansion finds the
            variable unset (or empty, for `:?`).
    """
    environment = os.environ if env is None else env
    return evaluate_nodes(parse(text), environment, override)


def evaluate_nodes(
    nodes: List[Assignment],
    env: Mapping[str, str],
    override: bool = False,
) -> Dict[str, str]:
    """Evaluate parsed assignment nodes ("Evaluating an assignment list").

    Args:
        nodes: Assignment nodes from `dotenv.parser`.
        env: The environment mapping consulted when resolving names.
        override: The override flag from the specification.

    Returns:
        The local scope as a dict.

    Raises:
        EvaluationError: If a node is not an assignment or an unknown
            expansion operator is found.
        UndefinedVariable: For `?` and `:?` failures.
    """
    local_scope: Dict[str, str] = {}
    for node in nodes:
        if node.kind != "Assignment":
            raise EvaluationError(
                f"evaluation error: expected Assignment, got {node.kind}"
            )
        _evaluate_assignment(node, env, override, local_scope)
    return local_scope


def _evaluate_assignment(
    node: Assignment,
    env: Mapping[str, str],
    override: bool,
    local_scope: Dict[str, str],
) -> None:
    """Evaluate one assignment ("Evaluating an assignment")."""
    name = node.name
    if not override and name in env:
        # The specification skips evaluation entirely when the variable
        # is defined in the environment and override is false; side
        # effects inside the value (e.g. `:=`) must not occur.
        value = env[name]
    else:
        value = _evaluate_expression(node.value, env, override, local_scope)
    local_scope[name] = value


def _evaluate_expression(
    nodes: List[Node],
    env: Mapping[str, str],
    override: bool,
    local_scope: Dict[str, str],
) -> str:
    """Evaluate a node list to a string ("Evaluating an expression")."""
    result: List[str] = []
    for node in nodes:
        if node.kind == "Characters":
            assert isinstance(node, Characters)
            result.append(node.value)
        elif node.kind == "Expansion":
            assert isinstance(node, Expansion)
            result.append(_evaluate_expansion(node, env, override, local_scope))
        else:
            raise EvaluationError(
                f"evaluation error: unexpected node kind {node.kind!r}"
            )
    return "".join(result)


def _evaluate_expansion(
    node: Expansion,
    env: Mapping[str, str],
    override: bool,
    local_scope: Dict[str, str],
) -> str:
    """Evaluate one expansion node ("Evaluating an expansion")."""
    name = node.name
    operator = node.operator
    value = _resolve_name(name, env, override, local_scope)

    def default() -> str:
        return _evaluate_expression(node.value, env, override, local_scope)

    if operator == "-":
        if value is None:
            value = default()
    elif operator == ":-":
        if value is None or value == "":
            value = default()
    elif operator == "+":
        value = "" if value is None else default()
    elif operator == ":+":
        value = "" if value is None or value == "" else default()
    elif operator == "=":
        if value is None:
            value = default()
            local_scope[name] = value
    elif operator == ":=":
        if value is None or value == "":
            value = default()
            local_scope[name] = value
    elif operator in ("?", ":?"):
        if value is None or (operator == ":?" and value == ""):
            message = default()
            if not message:
                message = f"missing required value for '{name}'"
            raise UndefinedVariable(message)
    else:
        raise EvaluationError(
            f"evaluation error: unknown expansion operator {operator!r}"
        )
    return value


def _resolve_name(
    name: str,
    env: Mapping[str, str],
    override: bool,
    local_scope: Dict[str, str],
) -> Optional[str]:
    """Resolve a name ("Resolving a name").

    Returns:
        The resolved value, or `None` when the name is undefined (the
        specification's "undefined" marker).
    """
    if override:
        if name in local_scope:
            return local_scope[name]
        if name in env:
            return env[name]
        return None
    if name in env:
        return env[name]
    if name in local_scope:
        return local_scope[name]
    return None
