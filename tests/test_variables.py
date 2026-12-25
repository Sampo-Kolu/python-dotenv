"""Tests for evaluation that the conformance suite cannot express.

`tests/spec` is generated from the specification's own fixtures and is
the authority on what each expansion operator substitutes; it evaluates
every case against an explicit environment with the default override
flag. That leaves the contract around the algorithm to this module:

* where the environment comes from when a caller does not pass one;
* the short circuit that skips a value expression entirely when the
  environment already defines the name being assigned;
* the errors: their type, their message, and what suppresses them;
* `evaluate_nodes`, which the suite never calls directly.
"""

import os

import pytest

from dotenv.parser import Assignment, Characters, Expansion, ParseError, parse
from dotenv.variables import (
    EvaluationError,
    UndefinedVariable,
    evaluate,
    evaluate_nodes,
)

NAME = "DOTENV_TEST_VARIABLE"


class TestEnvironmentSource:
    """Where `evaluate` takes the environment from."""

    def test_the_process_environment_is_the_default(self, monkeypatch):
        monkeypatch.setenv(NAME, "from-process")

        assert evaluate("A=${%s}" % NAME, override=False) == {
            "A": "from-process"
        }

    def test_an_empty_environment_closes_the_document_off(self, monkeypatch):
        monkeypatch.setenv(NAME, "from-process")

        assert evaluate("A=${%s-fallback}" % NAME, {}, False) == {
            "A": "fallback"
        }

    def test_a_name_defined_by_the_document_needs_no_environment(self):
        assert evaluate("A=x\nB=${A}", {}, False) == {"A": "x", "B": "x"}

    def test_evaluation_does_not_touch_the_process_environment(
        self, monkeypatch
    ):
        monkeypatch.delenv(NAME, raising=False)

        evaluate("%s=x\n%s=${%s:=y}" % (NAME, NAME + "2", NAME), {}, False)

        assert NAME not in os.environ
        assert NAME + "2" not in os.environ


class TestEnvironmentPrecedence:
    """The override flag and the short circuit of `evaluation.md`."""

    def test_the_environment_wins_unless_overriding(self):
        document = "A=file-value"

        assert evaluate(document, {"A": "env"}, False) == {"A": "env"}
        assert evaluate(document, {"A": "env"}, True) == {"A": "file-value"}

    def test_an_empty_environment_entry_still_wins(self):
        assert evaluate("A=file-value", {"A": ""}, False) == {"A": ""}

    def test_a_name_skipped_by_the_short_circuit_is_never_evaluated(self):
        """The value expression of an assignment is not evaluated at all."""
        assert evaluate("A=${MISSING?}", {"A": "env"}, False) == {"A": "env"}

    def test_overriding_evaluates_the_expression_the_environment_skipped(self):
        with pytest.raises(UndefinedVariable):
            evaluate("A=${MISSING?}", {"A": "env"}, True)

    def test_the_environment_comes_first_when_resolving_names(self):
        """Override only changes which value the file's own names take."""
        assert evaluate("A=${MISSING_NAME}", {}, True) == {"A": ""}

    def test_the_document_wins_over_itself(self):
        assert evaluate("A=first\nA=second", {}, False) == {"A": "second"}


class TestOperators:
    """The operator table, over the three states a name can be in.

    The suite checks the same table against the specification's own
    examples; this matrix is the compact version, so that a change to
    one branch has to fail twice to go unnoticed.
    """

    UNSET = {}
    EMPTY = {"b": ""}
    SET = {"b": "v"}

    @pytest.mark.parametrize(
        ("operator", "env", "expected"),
        [
            ("-", UNSET, {"a": "fallback"}),
            ("-", EMPTY, {"a": ""}),
            ("-", SET, {"a": "v"}),
            (":-", UNSET, {"a": "fallback"}),
            (":-", EMPTY, {"a": "fallback"}),
            (":-", SET, {"a": "v"}),
            ("+", UNSET, {"a": ""}),
            ("+", EMPTY, {"a": "fallback"}),
            ("+", SET, {"a": "fallback"}),
            (":+", UNSET, {"a": ""}),
            (":+", EMPTY, {"a": ""}),
            (":+", SET, {"a": "fallback"}),
            ("=", UNSET, {"a": "fallback", "b": "fallback"}),
            ("=", EMPTY, {"a": ""}),
            ("=", SET, {"a": "v"}),
            (":=", UNSET, {"a": "fallback", "b": "fallback"}),
            (":=", EMPTY, {"a": "fallback", "b": "fallback"}),
            (":=", SET, {"a": "v"}),
        ],
    )
    def test_substitution(self, operator, env, expected):
        assert evaluate("a=${b%sfallback}" % operator, env, False) == expected

    @pytest.mark.parametrize(
        ("operator", "env", "error"),
        [
            ("?", UNSET, "fallback"),
            ("?", EMPTY, None),
            ("?", SET, None),
            (":?", UNSET, "fallback"),
            (":?", EMPTY, "fallback"),
            (":?", SET, None),
        ],
    )
    def test_required_values(self, operator, env, error):
        text = "a=${b%sfallback}" % operator

        if error is None:
            assert evaluate(text, env, False) == {"a": env.get("b", "")}
        else:
            with pytest.raises(UndefinedVariable) as excinfo:
                evaluate(text, env, False)

            assert str(excinfo.value) == error

    def test_an_empty_operand_still_reports_the_default_message(self):
        with pytest.raises(UndefinedVariable) as excinfo:
            evaluate("a=${b?}", {}, False)

        assert str(excinfo.value) == "missing required value for 'b'"

    def test_a_message_is_used_verbatim(self):
        with pytest.raises(UndefinedVariable) as excinfo:
            evaluate("a=${b?the value of b is required}", {}, False)

        assert str(excinfo.value) == "the value of b is required"

    def test_a_message_is_itself_an_expression(self):
        with pytest.raises(UndefinedVariable) as excinfo:
            evaluate("a=${b?need ${c} for a}", {}, False)

        assert str(excinfo.value) == "need  for a"

    def test_a_required_value_inside_an_operand_propagates(self):
        with pytest.raises(UndefinedVariable) as excinfo:
            evaluate("a=${a-${b?}}", {}, False)

        assert str(excinfo.value) == "missing required value for 'b'"


class TestScopeUpdates:
    """What `=` and `:=` leave behind in the result."""

    def test_assignment_operators_define_the_name_they_expand(self):
        assert evaluate("a=${b:=q}\nc=${b}", {}, False) == {
            "a": "q",
            "b": "q",
            "c": "q",
        }

    def test_the_bare_form_ignores_an_empty_name(self):
        assert evaluate("a=${b=q}\nc=${b}", {"b": ""}, False) == {
            "a": "",
            "c": "",
        }

    def test_the_colon_form_replaces_an_empty_name(self):
        assert evaluate("a=${b:=q}", {"b": ""}, False) == {"a": "q", "b": "q"}

    def test_a_scope_update_loses_to_the_environment_on_the_next_read(self):
        """`:=` writes the local scope; resolving a name prefers the environment."""
        assert evaluate("a=${b:=q}\nc=${b}", {"b": ""}, False) == {
            "a": "q",
            "b": "q",
            "c": "",
        }

    def test_a_scope_update_wins_when_overriding(self):
        assert evaluate("a=${b:=q}\nc=${b}", {"b": ""}, True) == {
            "a": "q",
            "b": "q",
            "c": "q",
        }

    def test_an_assignment_operator_does_not_write_to_the_environment(self):
        env = {}

        evaluate("a=${b:=q}", env, False)

        assert env == {}


class TestValues:
    """The type of the result, which callers pass to `os.environ`."""

    def test_the_result_is_a_plain_dict_of_strings(self):
        result = evaluate("a=\nb=''\nc=\"${d-e}\"", {}, False)

        assert result == {"a": "", "b": "", "c": "e"}
        assert all(isinstance(key, str) for key in result)
        assert all(isinstance(value, str) for value in result.values())

    def test_an_empty_document_evaluates_to_nothing(self):
        assert evaluate("", {}, False) == {}

    def test_comments_are_not_assignments(self):
        assert evaluate("# nothing\n\n# to see\n", {}, False) == {}

    def test_the_document_order_is_the_result_order(self):
        assert list(evaluate("b=1\na=2\nc=3", {}, False)) == ["b", "a", "c"]


class TestEvaluationErrors:
    """The "Evaluation error" outcomes of `evaluation.md`."""

    def test_only_assignments_can_be_evaluated(self):
        with pytest.raises(EvaluationError, match="expected Assignment"):
            evaluate_nodes([Characters("x")], {}, False)

    def test_an_expansion_is_not_an_assignment_either(self):
        with pytest.raises(EvaluationError, match="expected Assignment"):
            evaluate_nodes([Expansion("a", "-", [])], {}, False)

    def test_an_unknown_operator_is_an_evaluation_error(self):
        nodes = [Assignment("a", [Expansion("b", "?!", [Characters("x")])])]

        with pytest.raises(EvaluationError, match="unknown expansion operator"):
            evaluate_nodes(nodes, {}, False)

    def test_evaluation_errors_are_not_parse_errors(self):
        assert not issubclass(EvaluationError, ParseError)

    def test_a_required_value_error_is_an_evaluation_error(self):
        assert issubclass(UndefinedVariable, EvaluationError)

    def test_grammar_errors_come_from_parsing_first(self):
        with pytest.raises(ParseError):
            evaluate("a=${", {}, False)


class TestEvaluateNodes:
    """`evaluate_nodes` is `evaluate` without the tokenizer."""

    def test_it_produces_what_evaluate_produces(self):
        text = "a=x\nb=${a-c}\nc=${d-e}${f}g"

        assert evaluate_nodes(parse(text), {}, False) == evaluate(
            text, {}, False
        )

    def test_it_takes_the_environment_as_a_keyword(self):
        assert evaluate_nodes(parse("a=${b-x}"), env={}, override=False) == {
            "a": "x"
        }
