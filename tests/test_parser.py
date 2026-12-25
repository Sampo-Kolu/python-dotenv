"""Tokenizer and parser tests that the conformance suite cannot express.

`tests/spec` is generated from the specification's own JSON fixtures, so
it is the authority on which documents tokenize and evaluate the way the
grammar says. Its cases compare only token kinds and values, which leaves
four things to this module:

* source spans, an extension of the specification that the writers use
  when they splice a document;
* the AST that `parsing.md` describes, for which the suite ships no
  fixtures at all;
* the wording and position of `ParseError` messages;
* `expand=False`, the extension behind `interpolate=False`.
"""

import io

import pytest

from dotenv.parser import (
    Assignment,
    Characters,
    Expansion,
    ParseError,
    Token,
    parse,
    parse_stream,
    parse_tokens,
    tokenize,
)


def summary(text: str, expand: bool = True):
    """Return the `(kind, value)` pairs of `text`'s tokens."""
    return [
        (token.kind, token.value) for token in tokenize(text, expand=expand)
    ]


class TestTokenize:
    """The token stream: kinds, values and spans."""

    def test_empty_document_is_only_end_of_input(self):
        assert tokenize("") == [Token("EOF", "", 0, 0)]

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("a=b", [("Assign", "a"), ("Characters", "b"), ("EOF", "")]),
            ("a=", [("Assign", "a"), ("EOF", "")]),
            ("a='b'", [("Assign", "a"), ("Characters", "b"), ("EOF", "")]),
            ('a="b"', [("Assign", "a"), ("Characters", "b"), ("EOF", "")]),
            (
                "a=b\\ c",
                [("Assign", "a"), ("Characters", "b c"), ("EOF", "")],
            ),
            (
                "a=b\\\nc",
                [("Assign", "a"), ("Characters", "bc"), ("EOF", "")],
            ),
            (
                "a=b # comment",
                [("Assign", "a"), ("Characters", "b"), ("EOF", "")],
            ),
            (
                "a=b#not-a-comment",
                [
                    ("Assign", "a"),
                    ("Characters", "b#not-a-comment"),
                    ("EOF", ""),
                ],
            ),
            ("# only a comment\n", [("EOF", "")]),
            (
                "a=$b",
                [("Assign", "a"), ("SimpleExpansion", "b"), ("EOF", "")],
            ),
            (
                "a=${b:-c}",
                [
                    ("Assign", "a"),
                    ("StartExpansion", "b"),
                    ("ExpansionOperator", ":-"),
                    ("Characters", "c"),
                    ("EndExpansion", "}"),
                    ("EOF", ""),
                ],
            ),
        ],
    )
    def test_kinds_and_values(self, text, expected):
        assert summary(text) == expected

    def test_tokens_point_back_at_the_source(self):
        text = 'a="b\\"c"'

        assign, characters, end = tokenize(text)

        assert (assign.kind, assign.start, assign.end) == ("Assign", 0, 2)
        # A quoted value's token stops before the closing quote: the
        # grammar gives no token for the quotes themselves.
        assert text[characters.start : characters.end] == 'b\\"c'
        assert characters.value == 'b"c'
        assert (end.kind, end.start, end.end) == ("EOF", 8, 8)

    def test_an_empty_value_spans_nothing(self):
        assert tokenize("a=") == [
            Token("Assign", "a", 0, 2),
            Token("EOF", "", 2, 2),
        ]

    def test_offsets_count_characters_not_bytes(self):
        tokens = tokenize("a=b\u00e9\nc=d")

        assert [token.value for token in tokens] == [
            "a",
            "b\u00e9",
            "c",
            "d",
            "",
        ]
        assert tokens[2].start == 5

    def test_the_end_expansion_token_carries_the_brace(self):
        assert tokenize("a=${b-c}")[-2] == Token("EndExpansion", "}", 7, 8)


class TestParse:
    """The AST of `parsing.md`, for which the suite ships no fixtures."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("a=b", [Assignment("a", [Characters("b")])]),
            ("a=", [Assignment("a", [])]),
            ("a=''", [Assignment("a", [])]),
            ("a=$b", [Assignment("a", [Expansion("b", "-", [])])]),
            ("a=${b}", [Assignment("a", [Expansion("b", "-", [])])]),
            (
                "a=${b-c}",
                [Assignment("a", [Expansion("b", "-", [Characters("c")])])],
            ),
            ("a=${b-}", [Assignment("a", [Expansion("b", "-", [])])]),
            (
                "a=${a-$b}",
                [
                    Assignment(
                        "a",
                        [Expansion("a", "-", [Expansion("b", "-", [])])],
                    )
                ],
            ),
            (
                "a=x${b}y",
                [
                    Assignment(
                        "a",
                        [
                            Characters("x"),
                            Expansion("b", "-", []),
                            Characters("y"),
                        ],
                    )
                ],
            ),
            (
                "a=${a-b}c",
                [
                    Assignment(
                        "a",
                        [
                            Expansion("a", "-", [Characters("b")]),
                            Characters("c"),
                        ],
                    )
                ],
            ),
            (
                "a=${b-${c-d}}",
                [
                    Assignment(
                        "a",
                        [
                            Expansion(
                                "b",
                                "-",
                                [Expansion("c", "-", [Characters("d")])],
                            )
                        ],
                    )
                ],
            ),
            (
                "a=b\nc=d",
                [
                    Assignment("a", [Characters("b")]),
                    Assignment("c", [Characters("d")]),
                ],
            ),
            (
                # Whitespace, not the newline, is what separates
                # assignments.
                "A=1 B=2",
                [
                    Assignment("A", [Characters("1")]),
                    Assignment("B", [Characters("2")]),
                ],
            ),
            ("# comment\n", []),
        ],
    )
    def test_ast(self, text, expected):
        assert parse(text) == expected

    @pytest.mark.parametrize(
        "operator", ["-", ":-", "+", ":+", "=", ":=", "?", ":?"]
    )
    def test_every_expansion_operator(self, operator):
        (assignment,) = parse("a=${b%sx}" % operator)

        (expansion,) = assignment.value
        assert expansion.name == "b"
        assert expansion.operator == operator
        assert expansion.value == [Characters("x")]

    def test_simple_expansions_desugar_to_the_dash_operator(self):
        """`parsing.md` gives `$NAME` an operator of `-` and no value."""
        (assignment,) = parse("a=$b")

        (expansion,) = assignment.value
        assert (expansion.name, expansion.operator, expansion.value) == (
            "b",
            "-",
            [],
        )

    def test_an_escaped_dollar_is_not_an_expansion(self):
        (assignment,) = parse("a=\\${b}")

        assert assignment.value == [Characters("${b}")]

    def test_nodes_span_their_source(self):
        text = "# leading comment\na='b'\nc=\n"

        first, second = parse(text)

        assert text[first.src_start : first.src_end] == "a='b'"
        assert text[second.src_start : second.src_end] == "c="

    def test_a_node_span_covers_the_closing_quote(self):
        text = 'a="first\nsecond"'

        (assignment,) = parse(text)

        assert text[assignment.src_start : assignment.src_end] == text
        assert assignment.value == [Characters("first\nsecond")]

    def test_a_node_span_covers_a_line_continuation(self):
        text = "a=b\\\nc"

        (assignment,) = parse(text)

        assert text[assignment.src_start : assignment.src_end] == text
        assert assignment.value == [Characters("bc")]

    def test_expansion_nodes_span_the_braces(self):
        text = 'a="${b-c}"'

        (assignment,) = parse(text)
        (expansion,) = assignment.value

        assert text[expansion.src_start : expansion.src_end] == "${b-c}"

    def test_parse_tokens_is_the_second_half_of_parse(self):
        text = "a=b\nc=${d}"

        assert parse_tokens(tokenize(text)) == parse(text)

    def test_parse_tokens_without_the_tokenizer_records(self):
        """Spans fall back to token ends when no records are available."""
        tokens = tokenize("a='b'")

        (assignment,) = parse_tokens(tokens)

        # The closing quote belongs to no token, so it is not covered.
        assert assignment.src_end == tokens[1].end

    def test_parse_stream_reads_a_file_object(self):
        nodes = parse_stream(io.StringIO("a=b\nc=d\n"))

        assert nodes == [
            Assignment("a", [Characters("b")]),
            Assignment("c", [Characters("d")]),
        ]


class TestParseErrors:
    """The "Parse error" outcomes of the state machine, with positions."""

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            (
                "export a=b",
                "expected identifier or '=' after assignment name",
            ),
            ("'a'=b", 'unexpected "\'"'),
            ("1a=b", "unexpected '1'"),
            ("\u00e9=b", "unexpected '\u00e9'"),
            (
                " a = b",
                "expected identifier or '=' after assignment name",
            ),
            (
                "a= b",
                "expected identifier or '=' after assignment name",
            ),
            ("a", "expected identifier or '=' after assignment name"),
            ("a='b", "unterminated single-quoted string"),
            ('a="b', "unterminated double-quoted string"),
            ("a=${b", "unterminated expansion"),
            ("a=${b-c", "unterminated expansion"),
            ("a=`b`", "unsupported command expansion"),
            ("a=${a-`x`}", "unsupported command expansion"),
            ("a=b|c", "unescaped reserved shell character"),
            ("a=b;c", "unescaped reserved shell character"),
            ("a=$1", "unsupported special shell parameter"),
            ("a=$@", "unsupported special shell parameter"),
            ("a=b\x00", "null character in input"),
        ],
    )
    def test_message(self, text, message):
        with pytest.raises(ParseError, match=message):
            tokenize(text)

    @pytest.mark.parametrize("text", ["a=b|c", "a='b", "a=${b", "export a=b"])
    def test_parse_raises_what_tokenize_raises(self, text):
        with pytest.raises(ParseError):
            parse(text)

    def test_the_error_names_the_position(self):
        with pytest.raises(ParseError) as excinfo:
            tokenize("a=b\n\nc=|")

        assert str(excinfo.value).endswith("(line 3, character 3)")

    def test_a_parse_error_is_a_value_error(self):
        assert issubclass(ParseError, ValueError)


class TestExpandDisabled:
    """`expand=False`, the extension behind `interpolate=False`."""

    def test_dollar_never_starts_an_expansion(self):
        text = "a=$b\nc=${d:-e}\nf=$"

        assert [kind for kind, _ in summary(text)] == [
            "Assign",
            "SimpleExpansion",
            "Assign",
            "StartExpansion",
            "ExpansionOperator",
            "Characters",
            "EndExpansion",
            "Assign",
            "Characters",
            "EOF",
        ]
        assert [kind for kind, _ in summary(text, expand=False)] == [
            "Assign",
            "Characters",
            "Assign",
            "Characters",
            "Assign",
            "Characters",
            "EOF",
        ]

    def test_values_keep_their_expansions_as_text(self):
        assert parse("a=${d:-e}", expand=False) == [
            Assignment("a", [Characters("${d:-e}")])
        ]

    def test_escaping_is_still_applied(self):
        assert parse('a="b\\"c"', expand=False) == [
            Assignment("a", [Characters('b"c')])
        ]
