"""Tokenizer and parser for the POSIX-compliant dotenv syntax.

This module implements the algorithms from the POSIX-compliant dotenv
specification (`dotenv-spec`): `tokenization.md` defines a state machine
that turns a document into a token sequence, and `parsing.md` defines the
algorithm that turns the token sequence into an AST of assignment nodes.
The implementation behaves as if it executed those algorithms literally;
state names, token kinds, and control flow mirror the specification
directly to keep it auditable against the normative text.

Discrepancies between the previous (regex-based) implementation and the
specification are catalogued in `docs/dotenv-spec-gaps.md`.

Typical usage:

```python
>>> from dotenv.parser import parse, tokenize
>>> [tok.kind for tok in tokenize("FOO=bar")]
['Assign', 'Characters', 'EOF']
>>> [node.name for node in parse("FOO=bar BAZ=qux")]
['FOO', 'BAZ']
```
"""

from __future__ import annotations

from typing import (
    IO,
    List,
    NamedTuple,
    NoReturn,
    Optional,
    Sequence,
    Set,
)

__all__ = [
    "Assignment",
    "Characters",
    "Expansion",
    "Node",
    "ParseError",
    "Token",
    "parse",
    "parse_stream",
    "tokenize",
]


class ParseError(ValueError):
    """Raised when the input violates the POSIX-compliant dotenv grammar.

    Every "Parse error" outcome of the specification's state machine and
    parsing algorithm raises this exception. It subclasses `ValueError`
    so existing callers that guard against malformed input continue to
    work.
    """


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


class Token(NamedTuple):
    """A single token produced by `tokenize`.

    Attributes:
        kind: One of `Assign`, `Characters`, `SimpleExpansion`,
            `StartExpansion`, `ExpansionOperator`, `EndExpansion`, `EOF`.
        value: The token's value as defined by the state machine (the
            assignment name, the literal text, the expansion name or
            operator, the closing brace of an expansion, or the empty
            string for `EOF`).
        start: Offset of the first character of the source text that
            produced this token. An extension over the specification,
            used for source splicing by the writers and raw views.
        end: Offset just past the last character of the source text that
            produced this token.
    """

    kind: str
    value: str
    start: int = 0
    end: int = 0


# Token kinds, as named by the specification.
ASSIGN = "Assign"
CHARACTERS = "Characters"
SIMPLE_EXPANSION = "SimpleExpansion"
START_EXPANSION = "StartExpansion"
EXPANSION_OPERATOR = "ExpansionOperator"
END_EXPANSION = "EndExpansion"
EOF = "EOF"

# ---------------------------------------------------------------------------
# Character classes (syntax.md / tokenization.md "Definitions")
# ---------------------------------------------------------------------------

_ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz"
_ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ASCII_ALPHA = _ASCII_LOWER + _ASCII_UPPER
_ASCII_DIGIT = "0123456789"
_IDENT_START = _ASCII_ALPHA + "_"
_IDENT_CHARS = _ASCII_ALPHA + _ASCII_DIGIT + "_"
_WHITESPACE = " \t"
_LINEFEED = "\n"
# "unsupported special shell parameter": digits (@ positional parameters are
# digits too), and the special parameters `@ * # ? $ ! -`.
_SPECIAL_PARAMS = _ASCII_DIGIT + "@*#?$!-"
# "unescaped reserved shell character" in unquoted contexts.
_RESERVED_CHARS = "|&;<>()"
# Characters that a backslash escapes to itself in double-quoted and
# expansion-value contexts (the character *after* the backslash).
_DOUBLE_QUOTE_ESCAPED = '"$`\\'


def _in_class(char: Optional[str], chars: str) -> bool:
    """Test a character against one of the specification's char classes.

    This is a helper for the state machine's char-class rules; it exists
    because Python considers the empty string a substring of every
    string, so a plain `char in chars` test would wrongly match the
    end-of-input sentinel.

    Args:
        char: The current input character, or `None` at end of input.
        chars: The class members, as a string of single characters.

    Returns:
        Whether `char` is a member of the class; always `False` at end of
        input, since end of input is never a character-class match.
    """
    return char is not None and char in chars


def _shown(char: Optional[str]) -> str:
    """Render a character for a parse error message.

    Args:
        char: The current input character, or `None` at end of input.

    Returns:
        A quoted rendering of the character, or `end of input`.
    """
    return "end of input" if char is None else repr(char)


# Tokenizer states (tokenization.md "State machine").
_ASSIGNMENT_LIST = 0
_COMMENT = 1
_ASSIGNMENT_NAME = 2
_ASSIGNMENT_VALUE = 3
_ASSIGNMENT_VALUE_ESCAPE = 4
_SINGLE_QUOTED = 5
_DOUBLE_QUOTED = 6
_DOUBLE_QUOTED_ESCAPE = 7
_DOLLAR = 8
_SIMPLE_EXPANSION = 9
_COMPLEX_EXPANSION_START = 10
_COMPLEX_EXPANSION = 11
_EXPANSION_OPERATOR = 12
_EXPANSION_VALUE = 13
_EXPANSION_VALUE_ESCAPE = 14


class _Tokenizer:
    """State machine from `tokenization.md`, implemented literally.

    Attributes:
        _text: The document to tokenize (Unicode string, per the spec the
            file must be UTF-8 and free of NUL characters).
        _expand: When `False`, `$` never starts a parameter expansion and
            is treated as a literal character. This implements the
            library's non-spec `interpolate=False` extension; it must not
            be used for conformance testing.
        value_ends: Offsets just past the last character of each
            assignment's value, in source order, as recorded while
            tokenizing. The specification's tokens carry no spans, so this
            is extra information for the writers: it covers characters
            that belong to the value's syntax but to no token (a value's
            closing quote, or a value that is entirely empty). It is
            aligned one-to-one with the assignments a parse of the same
            token stream produces, which `parse` uses to fill in each
            node's `src_end`.
    """

    def __init__(self, text: str, expand: bool = True) -> None:
        self._text = text
        self._n = len(text)
        if "\x00" in text:
            # syntax.md: "The file MUST NOT contain null characters".
            self._error(text.index("\x00"), "null character in input")
        self._expand = expand
        self._i = 0
        self._tokens: List[Token] = []
        self._buffer: List[str] = []
        self._buffer_start = 0
        self._buffer_end = 0
        self._return_stack: List[int] = []
        self._dollar_stack: List[int] = []
        self._quoting_level = 0
        self._state = _ASSIGNMENT_LIST
        self.value_ends: List[int] = []

    # -- Helpers on the spec's shared state --------------------------------

    def _error(self, position: int, message: str) -> NoReturn:
        """Raise a `ParseError` annotated with position information."""
        line = self._text.count(_LINEFEED, 0, position) + 1
        line_start = self._text.rfind(_LINEFEED, 0, position) + 1
        raise ParseError(
            f"{message} (line {line}, character {position - line_start + 1})"
        )

    def _append(self, char: str, position: int) -> None:
        """Append to the temporary buffer, tracking its source span."""
        if not self._buffer:
            self._buffer_start = position
        self._buffer.append(char)
        self._buffer_end = position + 1

    def _flush(self, kind: str = CHARACTERS, end: Optional[int] = None) -> None:
        """Flush the temporary buffer, emitting a token of `kind`.

        Args:
            kind: The token kind to flush as; defaults to `Characters`.
            end: Override for the token's end offset; defaults to the
                offset just after the last buffered character.
        """
        if not self._buffer:
            return
        start = self._buffer_start
        if kind in (SIMPLE_EXPANSION, START_EXPANSION) and self._dollar_stack:
            # Expansion tokens begin at the `$` that started them, which is
            # before the buffered name characters (syntax.md).
            start = self._dollar_stack[-1]
        self._tokens.append(
            Token(
                kind,
                "".join(self._buffer),
                start,
                end if end is not None else self._buffer_end,
            )
        )
        self._buffer = []

    def _emit(self, kind: str, value: str, start: int, end: int) -> None:
        self._tokens.append(Token(kind, value, start, end))

    def _end_value(self, position: int) -> None:
        """Record where the current assignment's value ends.

        Called from the two transitions that end a value: flushing on
        whitespace or a linefeed, and end of input. Each assignment
        triggers exactly one call, since the state machine leaves the
        assignment value state every time it does.

        Args:
            position: Offset just past the value's last character, i.e.
                the offset of the terminator that ended it, or the length
                of the input at end of input.
        """
        self.value_ends.append(position)

    def _push_return(self, state: int) -> None:
        self._return_stack.append(state)

    def _pop_return(self) -> int:
        if not self._return_stack:
            self._error(self._i, "internal state error: empty return stack")
        return self._return_stack.pop()

    # -- The loop -----------------------------------------------------------

    def run(self) -> List[Token]:
        """Run the state machine to completion and return the tokens.

        Returns:
            The list of emitted tokens, ending with an `EOF` token.

        Raises:
            ParseError: If the state machine reaches a "Parse error"
                outcome or the input contains a null character.
        """
        # Every step either consumes a character or reconsumes it once in a
        # state popped from the return stack, so a correct run takes at most
        # a small multiple of the input length. The bound below is not part
        # of the specification; it converts a hypothetical state-machine bug
        # (a step that neither consumes nor changes state) into an explicit
        # error instead of an infinite loop.
        budget = 10 * (self._n + 1)
        while True:
            if budget <= 0:  # pragma: no cover -- defensive
                self._error(
                    self._i, "internal error: state machine made no progress"
                )
            budget -= 1
            position = self._i
            state = self._state
            consume = True

            if position >= self._n:
                # End of input has its own step: it is not a character, and
                # treating it as one is what lets a sentinel leak into the
                # character classes below.
                if self._step_eof(position):
                    return self._tokens
                continue

            char = self._text[position]

            if state == _ASSIGNMENT_LIST:
                if _in_class(char, _WHITESPACE) or char == _LINEFEED:
                    self._state = _ASSIGNMENT_LIST
                elif char == "#":
                    self._state = _COMMENT
                elif _in_class(char, _IDENT_START):
                    self._append(char, position)
                    self._state = _ASSIGNMENT_NAME
                else:
                    self._error(
                        position, f"parse error: unexpected {_shown(char)}"
                    )

            elif state == _COMMENT:
                if char == _LINEFEED:
                    self._state = _ASSIGNMENT_LIST
                # anything else: ignore the character

            elif state == _ASSIGNMENT_NAME:
                if _in_class(char, _IDENT_CHARS):
                    self._append(char, position)
                elif char == "=":
                    self._flush(ASSIGN)
                    # The `=` belongs to the assignment for source-splicing
                    # purposes; set_key/unset_key replace the whole binding.
                    if self._tokens and self._tokens[-1].kind == ASSIGN:
                        kind, value, start, _ = self._tokens[-1]
                        self._tokens[-1] = Token(
                            kind, value, start, position + 1
                        )
                    self._state = _ASSIGNMENT_VALUE
                else:
                    self._error(
                        position,
                        "parse error: expected identifier or '=' after "
                        f"assignment name, got {_shown(char)}",
                    )

            elif state == _ASSIGNMENT_VALUE:
                if _in_class(char, _WHITESPACE) or char == _LINEFEED:
                    self._flush()
                    self._end_value(position)
                    self._state = _ASSIGNMENT_LIST
                elif char == "\\":
                    self._state = _ASSIGNMENT_VALUE_ESCAPE
                elif char == "'":
                    self._push_return(state)
                    self._state = _SINGLE_QUOTED
                elif char == '"':
                    self._quoting_level += 1
                    self._push_return(state)
                    self._state = _DOUBLE_QUOTED
                elif char == "$":
                    self._push_return(state)
                    self._dollar_stack.append(position)
                    self._state = _DOLLAR
                elif char == "`":
                    self._error(
                        position,
                        "parse error: unsupported command expansion",
                    )
                elif _in_class(char, _RESERVED_CHARS):
                    self._error(
                        position,
                        "parse error: unescaped reserved shell character",
                    )
                else:
                    self._append(char, position)

            elif state == _ASSIGNMENT_VALUE_ESCAPE:
                if char == _LINEFEED:
                    # Line continuation: backslash and newline are ignored.
                    self._state = _ASSIGNMENT_VALUE
                else:
                    self._append(char, position)
                    self._state = _ASSIGNMENT_VALUE

            elif state == _SINGLE_QUOTED:
                if char == "'":
                    self._state = self._pop_return()
                else:
                    self._append(char, position)

            elif state == _DOUBLE_QUOTED:
                if char == "`":
                    self._error(
                        position,
                        "parse error: unsupported command expansion",
                    )
                elif char == '"':
                    self._quoting_level -= 1
                    self._state = self._pop_return()
                elif char == "\\":
                    self._state = _DOUBLE_QUOTED_ESCAPE
                elif char == "$":
                    self._push_return(state)
                    self._dollar_stack.append(position)
                    self._state = _DOLLAR
                else:
                    self._append(char, position)

            elif state == _DOUBLE_QUOTED_ESCAPE:
                if char == _LINEFEED:
                    # Line continuation: backslash and newline are ignored.
                    self._state = _DOUBLE_QUOTED
                elif _in_class(char, _DOUBLE_QUOTE_ESCAPED):
                    self._append(char, position)
                    self._state = _DOUBLE_QUOTED
                else:
                    self._append("\\", position - 1)
                    self._append(char, position)
                    self._state = _DOUBLE_QUOTED

            elif state == _DOLLAR:
                consume = self._step_dollar(position, char)

            elif state == _SIMPLE_EXPANSION:
                if _in_class(char, _IDENT_CHARS):
                    self._append(char, position)
                else:
                    self._flush(SIMPLE_EXPANSION)
                    if self._dollar_stack:
                        self._dollar_stack.pop()
                    self._state = self._pop_return()
                    consume = False  # reconsume

            elif state == _COMPLEX_EXPANSION_START:
                if _in_class(char, _IDENT_START):
                    self._append(char, position)
                    self._state = _COMPLEX_EXPANSION
                elif _in_class(char, _SPECIAL_PARAMS):
                    self._error(
                        position,
                        "parse error: unsupported special shell parameter",
                    )
                else:
                    self._error(
                        position, f"parse error: unexpected {_shown(char)}"
                    )

            elif state == _COMPLEX_EXPANSION:
                if _in_class(char, _IDENT_CHARS):
                    self._append(char, position)
                elif char == "}":
                    self._flush(SIMPLE_EXPANSION, end=position + 1)
                    if self._dollar_stack:
                        self._dollar_stack.pop()
                    self._state = self._pop_return()
                elif char == ":":
                    self._flush(START_EXPANSION)
                    self._append(char, position)
                    self._state = _EXPANSION_OPERATOR
                elif _in_class(char, "?=+-"):
                    self._flush(START_EXPANSION)
                    self._emit(EXPANSION_OPERATOR, char, position, position + 1)
                    self._state = _EXPANSION_VALUE
                else:
                    self._error(
                        position,
                        "parse error: expected '=', '?', '+', '-', ':' or '}'"
                        f" in expansion, got {_shown(char)}",
                    )

            elif state == _EXPANSION_OPERATOR:
                if _in_class(char, "?=+-"):
                    self._append(char, position)
                    self._flush(EXPANSION_OPERATOR)
                    self._state = _EXPANSION_VALUE
                else:
                    self._error(
                        position,
                        f"parse error: unexpected {_shown(char)} after ':'",
                    )

            elif state == _EXPANSION_VALUE:
                if char == "`":
                    self._error(
                        position,
                        "parse error: unsupported command expansion",
                    )
                elif char == "}":
                    self._flush()
                    # The specification does not state this token's value, but
                    # its conformance suite expects the closing brace, as for
                    # every other single-character token.
                    self._emit(END_EXPANSION, "}", position, position + 1)
                    if self._dollar_stack:
                        self._dollar_stack.pop()
                    self._state = self._pop_return()
                elif char == "\\":
                    self._state = _EXPANSION_VALUE_ESCAPE
                elif char == "$":
                    self._push_return(state)
                    self._dollar_stack.append(position)
                    self._state = _DOLLAR
                elif char == '"':
                    self._quoting_level += 1
                    self._push_return(state)
                    self._state = _DOUBLE_QUOTED
                elif char == "'":
                    if self._quoting_level != 0:
                        self._append(char, position)
                    else:
                        self._push_return(state)
                        self._state = _SINGLE_QUOTED
                else:
                    self._append(char, position)

            elif state == _EXPANSION_VALUE_ESCAPE:
                if char == _LINEFEED:
                    self._state = _EXPANSION_VALUE
                elif _in_class(char, _DOUBLE_QUOTE_ESCAPED):
                    self._append(char, position)
                    self._state = _EXPANSION_VALUE
                else:
                    if self._quoting_level != 0:
                        self._append("\\", position - 1)
                    self._append(char, position)
                    self._state = _EXPANSION_VALUE

            else:  # pragma: no cover -- defensive
                raise AssertionError(f"unknown state {state}")

            if consume:
                self._i += 1

    def _step_eof(self, position: int) -> bool:
        """Run one iteration of a state against the end of the input.

        Args:
            position: Index just past the last input character.

        Returns:
            Whether the token stream is complete. `False` means the state
            was resolved by popping back to another state, which is then
            asked the same question, exactly as the specification's
            "as if the line ended here" rules require.

        Raises:
            ParseError: If the input ends in a state that requires more
                input, such as an unterminated quote or expansion.
        """
        state = self._state

        if state in (_ASSIGNMENT_LIST, _COMMENT):
            self._emit(EOF, "", position, position)
            return True

        if state == _ASSIGNMENT_VALUE:
            self._flush()
            self._end_value(position)
            self._emit(EOF, "", position, position)
            return True

        if state == _ASSIGNMENT_VALUE_ESCAPE:
            self._append("\\", position - 1)
            self._flush()
            self._end_value(position)
            self._emit(EOF, "", position, position)
            return True

        if state == _DOLLAR:
            # A trailing '$' is a literal; the return state then sees the
            # end of input on the next pass.
            self._append("$", position - 1)
            if self._dollar_stack:
                self._dollar_stack.pop()
            self._state = self._pop_return()
            return False

        if state == _SIMPLE_EXPANSION:
            self._flush(SIMPLE_EXPANSION)
            if self._dollar_stack:
                self._dollar_stack.pop()
            self._state = self._pop_return()
            return False

        if state == _ASSIGNMENT_NAME:
            self._error(
                position,
                "parse error: expected identifier or '=' after assignment "
                "name, got end of input",
            )

        if state == _SINGLE_QUOTED:
            self._error(
                position,
                "parse error: unterminated single-quoted string",
            )

        if state in (_DOUBLE_QUOTED, _DOUBLE_QUOTED_ESCAPE):
            self._error(
                position,
                "parse error: unterminated double-quoted string",
            )

        if state in (_EXPANSION_VALUE, _EXPANSION_VALUE_ESCAPE):
            self._error(position, "parse error: unterminated expansion")

        if state in (_COMPLEX_EXPANSION_START, _COMPLEX_EXPANSION):
            self._error(position, "parse error: unterminated expansion")

        self._error(
            position,
            "parse error: unexpected end of input in assignment",
        )

    def _step_dollar(self, position: int, char: str) -> bool:
        """Run one iteration of the dollar state.

        Args:
            position: Index of the current input character.
            char: The current input character.

        Returns:
            Whether the main loop should consume the current character.
            Returns `False` to reconsume it in the return state.
        """
        if self._expand:
            if _in_class(char, _SPECIAL_PARAMS):
                self._error(
                    position,
                    "parse error: unsupported special shell parameter",
                )
            elif char == "(":
                self._error(
                    position,
                    "parse error: unsupported command or arithmetic expansion",
                )
            elif _in_class(char, _IDENT_START):
                self._flush()
                self._append(char, position)
                self._state = _SIMPLE_EXPANSION
                return True
            elif char == "{":
                self._flush()
                self._state = _COMPLEX_EXPANSION_START
                return True
        # anything else: literal '$', reconsume in the return state.
        self._append("$", position - 1)
        if self._dollar_stack:
            self._dollar_stack.pop()
        self._state = self._pop_return()
        return False


def tokenize(text: str, *, expand: bool = True) -> List[Token]:
    """Tokenize a dotenv document (tokenization.md).

    Args:
        text: The document text.
        expand: Library extension; when `False`, `$` is always literal.
            Conformance testing must leave this `True`.

    Returns:
        The token sequence, ending with an `EOF` token.

    Raises:
        ParseError: If `text` violates the grammar.
    """
    return _Tokenizer(text, expand=expand).run()


# ---------------------------------------------------------------------------
# AST nodes (parsing.md)
# ---------------------------------------------------------------------------


class Node:
    """Base class for AST nodes; the `kind` attribute names the node."""

    kind = ""
    src_start: int
    src_end: int


class Characters(Node):
    """A run of literal characters (quotes removed, escapes resolved).

    Attributes:
        value: The literal text.
        src_start: Offset of the first source character of this segment.
        src_end: Offset just past the last source character.
    """

    kind = CHARACTERS

    def __init__(
        self, value: str, src_start: int = 0, src_end: int = 0
    ) -> None:
        """Initialize a literal segment.

        Args:
            value: The segment's text, with escapes resolved.
            src_start: Offset of the segment's first source character.
            src_end: Offset just past its last source character.
        """
        self.value = value
        self.src_start = src_start
        self.src_end = src_end

    def __eq__(self, other: object) -> bool:
        """Return whether `other` is a segment with the same text.

        Source offsets are ignored: they describe where a segment came
        from, not what it is.
        """
        if not isinstance(other, Characters):
            return NotImplemented
        return self.value == other.value

    def __repr__(self) -> str:
        """Return a debugging representation of the segment."""
        return f"Characters(value={self.value!r})"


class Expansion(Node):
    """A parameter expansion.

    Attributes:
        name: The expanded identifier.
        operator: One of `-`, `:-`, `=`, `:=`, `+`, `:+`, `?`, `:?`.
            Simple expansions (`$NAME` / `${NAME}`) desugar to `-`.
        value: The AST of the operator's right-hand side (empty for
            simple expansions).
        src_start: Offset of the `$` that started the expansion.
        src_end: Offset just past the expansion's last source character.
    """

    kind = "Expansion"

    def __init__(
        self,
        name: str,
        operator: str,
        value: List[Node],
        src_start: int = 0,
        src_end: int = 0,
    ) -> None:
        """Initialize a parameter expansion.

        Args:
            name: The identifier being expanded.
            operator: The expansion operator, one of `-`, `:-`, `=`, `:=`,
                `+`, `:+`, `?`, `:?`.
            value: AST of the operator's right-hand side.
            src_start: Offset of the `$` that started the expansion.
            src_end: Offset just past the expansion's last character.
        """
        self.name = name
        self.operator = operator
        self.value = value
        self.src_start = src_start
        self.src_end = src_end

    def __eq__(self, other: object) -> bool:
        """Return whether `other` is an equivalent expansion.

        Source offsets are ignored, as they say nothing about meaning.
        """
        if not isinstance(other, Expansion):
            return NotImplemented
        return (
            self.name == other.name
            and self.operator == other.operator
            and self.value == other.value
        )

    def __repr__(self) -> str:
        """Return a debugging representation of the expansion."""
        return (
            f"Expansion(name={self.name!r}, operator={self.operator!r}, "
            f"value={self.value!r})"
        )


class Assignment(Node):
    """A complete assignment expression.

    Attributes:
        name: The assigned identifier.
        value: The AST of the assignment value.
        src_start: Offset of the first character of the assignment name.
        src_end: Offset just past the assignment value's last source
            character (or just past the `=` for an empty value).
    """

    kind = "Assignment"

    def __init__(
        self,
        name: str,
        value: List[Node],
        src_start: int = 0,
        src_end: int = 0,
    ) -> None:
        """Initialize an assignment.

        Args:
            name: The assigned identifier.
            value: AST of the assignment value.
            src_start: Offset of the first character of the name.
            src_end: Offset just past the value's last character.
        """
        self.name = name
        self.value = value
        self.src_start = src_start
        self.src_end = src_end

    def __eq__(self, other: object) -> bool:
        """Return whether `other` assigns the same name to the same value.

        Source offsets are ignored, as they say nothing about meaning.
        """
        if not isinstance(other, Assignment):
            return NotImplemented
        return self.name == other.name and self.value == other.value

    def __repr__(self) -> str:
        """Return a debugging representation of the assignment."""
        return f"Assignment(name={self.name!r}, value={self.value!r})"


# ---------------------------------------------------------------------------
# Parsing algorithm (parsing.md)
# ---------------------------------------------------------------------------


class _Parser:
    """Parsing algorithm from `parsing.md`, over a token list."""

    def __init__(
        self,
        tokens: List[Token],
        value_ends: Optional[Sequence[int]] = None,
    ) -> None:
        self._tokens = tokens
        self._pos = -1
        self._value_ends = list(value_ends) if value_ends is not None else []
        self._assignments = 0

    def _next(self) -> Token:
        self._pos += 1
        if self._pos >= len(self._tokens):
            raise ParseError("parse error: unexpected end of token stream")
        return self._tokens[self._pos]

    def _error(self, token: Token, context: str) -> NoReturn:
        raise ParseError(
            f"parse error: unexpected {token.kind} token{context} "
            f"(at token #{self._pos})"
        )

    def parse(self) -> List[Assignment]:
        """Parse an assignment list and return its nodes."""
        node_list: List[Assignment] = []
        current = self._next()
        while True:
            if current.kind == EOF:
                return node_list
            if current.kind != ASSIGN:
                self._error(current, " in assignment list")
            assignment, current = self._parse_assignment(current)
            node_list.append(assignment)

    def _parse_assignment(self, current: Token) -> tuple[Assignment, Token]:
        node = Assignment(current.value, [], current.start, current.end)
        value, terminator = self._parse_value(stop={EOF, ASSIGN})
        node.value = value
        node.src_end = self._value_end(current.end)
        self._assignments += 1
        return node, terminator

    def _value_end(self, lower_bound: int) -> int:
        """Offset just past the value of the assignment just parsed.

        Args:
            lower_bound: Offset to fall back to when no record is
                available; the end of the `Assign` token, i.e. just past
                the '='.

        Returns:
            The offset just past the assignment's value. The tokenizer's
            records are preferred: the specification's tokens carry no
            spans, so only they can point past a value's closing quote, or
            past the terminators of an empty value. Without them, the end
            of the value's last token is used.
        """
        if self._assignments < len(self._value_ends):
            return self._value_ends[self._assignments]
        if self._pos > 0:
            last = self._tokens[self._pos - 1]
            if last.kind not in (EOF, ASSIGN):
                # The terminator token belongs to the next assignment (or
                # is EOF), so the token before it ends the value.
                return max(last.end, lower_bound)
        return lower_bound

    def _parse_value(self, stop: Set[str]) -> tuple[List[Node], Token]:
        node_list: List[Node] = []
        while True:
            token = self._next()
            if token.kind in stop:
                return node_list, token
            node = self._parse_value_part(token)
            node_list.append(node)

    def _parse_value_part(self, token: Token) -> Node:
        if token.kind == CHARACTERS:
            return Characters(token.value, token.start, token.end)
        if token.kind == SIMPLE_EXPANSION:
            return Expansion(token.value, "-", [], token.start, token.end)
        if token.kind == START_EXPANSION:
            operator = self._parse_expansion_operator()
            value, end_token = self._parse_value(stop={END_EXPANSION})
            return Expansion(
                token.value, operator, value, token.start, end_token.end
            )
        self._error(token, " in assignment value")

    def _parse_expansion_operator(self) -> str:
        token = self._next()
        if token.kind != EXPANSION_OPERATOR:
            self._error(token, " where an expansion operator was expected")
        return token.value


def parse_tokens(
    tokens: List[Token], value_ends: "Optional[Sequence[int]]" = None
) -> List[Assignment]:
    """Parse a token sequence into assignment nodes (parsing.md).

    Args:
        tokens: Tokens from `tokenize`.
        value_ends: The tokenizer's `value_ends` records, when available;
            they give each node an exact `src_end` in the source text.

    Returns:
        One `Assignment` node per assignment expression.

    Raises:
        ParseError: If the token sequence violates the grammar.
    """
    return _Parser(tokens, value_ends).parse()


def parse(text: str, *, expand: bool = True) -> List[Assignment]:
    """Tokenize and parse a dotenv document in one step.

    Args:
        text: The document text.
        expand: Library extension; see `tokenize`.

    Returns:
        One `Assignment` node per assignment expression, each with source
        offsets into `text`.

    Raises:
        ParseError: If `text` violates the grammar.
    """
    tokenizer = _Tokenizer(text, expand=expand)
    return _Parser(tokenizer.run(), tokenizer.value_ends).parse()


def parse_stream(stream: IO[str]) -> List[Assignment]:
    """Parse a dotenv document read from a text stream.

    Args:
        stream: Open text stream containing a dotenv document.

    Returns:
        One `Assignment` node per assignment expression.

    Raises:
        ParseError: If the document violates the grammar.
    """
    return parse(stream.read())
