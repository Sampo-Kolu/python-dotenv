# python-dotenv vs. the POSIX-compliant dotenv specification

This document records every discrepancy found between the behavior of
python-dotenv as forked from upstream (`theskumar/python-dotenv`, commit
`4fbc6ff`) and the [POSIX-compliant dotenv syntax
specification](https://github.com/php-xdg/dotenv-spec) at
[`dotenv-spec`](https://github.com/php-xdg/dotenv-spec).

The spec is normative and precise: it defines a tokenizer state machine
(`tokenization.md`), a parser (`parsing.md`), an evaluator
(`evaluation.md`), and an exporter (`exporting.md`), and mandates that
implementations "must act as if" they used those algorithms. Upstream
python-dotenv uses a permissive, line-oriented regex parser
(`src/dotenv/parser.py`) and a regex interpolation pass
(`src/dotenv/variables.py`), which diverge from the spec in almost every
stage. Each discrepancy below cites the spec section it violates and the
implementation site in this fork.

Legend: **[FIX]** = fixed in this fork; **[DEV]** = intentional,
documented deviation from strict conformance (kept for usability or
backwards compatibility, not exercised by the spec conformance suite).

## 1. File-level / encoding rules (`syntax.md`)

1.1 **[FIX] Newline handling.** The spec defines the newline as U+000A
only and states "no newline normalization shall occur" (`syntax.md`,
"The file encoding MUST be UTF-8"). A stray CR is an ordinary character
(e.g. part of an unquoted value). Upstream treats `\r\n`, `\n` and lone
`\r` all as line terminators everywhere
(`parser.py`: `_newline`, `_end_of_line`, etc.).
*Fix: tokenizer treats only LF as a control character; CR is a normal
character.*

1.2 **[FIX] Null characters.** The spec forbids NUL (U+0000) anywhere in
the file. Upstream silently accepts it.
*Fix: tokenizer raises a parse error on NUL.*

1.3 **[DEV] BOM stripping.** `Reader.__init__` removes a leading
`\ufeff`. Strictly, U+FEFF is not whitespace and not an identifier start,
so the state machine must reject it. Stripping the BOM is a
*decoding-layer* concern for UTF-8 files, so this fork keeps stripping
it. Not covered by the conformance suite, whose cases are given as
strings.

1.4 **[DEV] Files opened with universal newlines.** `DotEnv` opens files
in text mode, so Python normalizes CRLF to LF before the tokenizer ever
sees them, contradicting 1.1 at the *file* level. Kept because it is a
practical necessity on Windows and invisible to the conformance suite
(which feeds strings directly).

1.5 **[FIX] Files are decoded as UTF-8 by default.** The specification
states the file encoding MUST be UTF-8, but upstream opens the file with
`encoding=None`, i.e. Python's locale default, which on Windows is a
single-byte code page: a UTF-8 file with a non-ASCII value is
mis-decoded, and a byte order mark becomes `ï»¿` before the parser can
strip it. *Fix: `DotEnv`, its callers, and the CLI's `stream_file` read
UTF-8 unless the caller passes an explicit `encoding`; a leading
byte order mark is split off before parsing and put back by the writers,
so `set_key`/`unset_key` do not lose it.*

## 2. Structure: comments and assignment lists (`syntax.md`)

2.1 **[FIX] A file is a list of assignment expressions separated by any
whitespace/newlines, with comments anywhere a comment may start.**
Upstream parses strictly line-by-line: each "binding" starts on its own
line. Under the spec, `A=1 B=2` (two assignments on one line) is valid;
upstream parses `A` = `1 B=2`.
*Fix: implement the spec's assignment-list state (assignments separated
by any whitespace/newlines).*

2.2 **[FIX] `#` comment-start conditions.** The spec starts a comment at
`#` only when it is unescaped, unquoted, and is the first character of
the file or preceded by an unescaped space/tab/newline. Upstream instead
applies regexes: it strips `\s+#.*` from unquoted values and accepts
`#` as a "key-less binding" at line start. Consequences:

- `A=im\ #not-a-comment` — spec value is `im #not-a-comment` (the space
  is escaped, so `#` does not start a comment); upstream strips
  ` #not-a-comment`.
- `B="x"#tail` — spec value is `x#tail` (`#` follows `"`, not
  whitespace); upstream discards `#tail` (`_comment` regex).
*Fix: comment rules fall out of the state machine.*

2.3 **[FIX] Line continuation.** `\<LF>` is removed entirely in unquoted
and double-quoted strings (`syntax.md`, "Line continuation"). Upstream
has no line-continuation support at all; the backslash stays in the
value and the value terminates at the newline.

2.4 **[FIX] The specification contradicts itself on `A=im\ #not-a-comment`.**
`syntax.md` uses that exact input in its example block and states the
value is `im`, i.e. that the comment starts at `#` even though the
preceding space is escaped. The normative tokenizer state machine says
otherwise: `tokenization.md` puts an escaped character in the buffer and
returns to the value state, so the space is a buffered character and the
`#` that follows it is an ordinary value character (`#` is only special
in the *assignment list* and *comment* states, never in
`assignment_value`). This fork follows the state machine, giving
`im #not-a-comment`. The two readings cannot both hold; if the conformance
suite encodes the example rather than the machine, this is where this
implementation will disagree, and the state machine is the normative text
("the following state machine is normative").

## 3. Keys / identifiers (`syntax.md`, "Identifiers")

3.1 **[FIX] Key syntax.** The spec restricts keys to
`[a-zA-Z_][a-zA-Z0-9_]*`. Upstream accepts any run of characters other
than `=`, `#`, and whitespace (`_unquoted_key`), and additionally
supports single-quoted keys (`'KEY'=`), which the spec does not have.

3.2 **[FIX] Whitespace between key and `=`.** The spec forbids it
("whitespace is not allowed between the identifier and the equal sign");
upstream explicitly allows `KEY =value` (`_whitespace` after the key).

3.3 **[FIX] Key without a value.** `FOO` alone yields
`Binding(key="FOO", value=None)` upstream and `None` entries flow into
`dotenv_values()`. Under the spec, an identifier not followed by `=` is
a parse error (assignment name state: "anything else: parse error").
*Fix: parse error; `dotenv_values` never yields `None` values anymore.*

3.4 **[FIX] `export` prefix.** Upstream accepts an optional `export`
keyword before keys (`_export` regex), a bashism the spec (assignment
list state) rejects: after `export`, the state machine expects `=` and
errors on the space. *Fix: removed; `export FOO=1` is a parse error.*

## 4. Assignment values (`syntax.md`, tokenization state machine)

4.1 **[FIX] Value terminates at the first unescaped, unquoted
whitespace.** Upstream reads the rest of the line as the unquoted value
and then rstrips (`_unquoted_value` + `rstrip`), so `A=foo bar` yields
`foo bar`; the spec yields `foo` and then expects a new
assignment/comment (or errors on `bar`).

4.2 **[FIX] Concatenated quoted/unquoted segments.** `FOO=foo'bar'"baz"`
must evaluate to `foobarbaz` (`syntax.md`). Upstream's unquoted-value
regex swallows the whole remainder literally, quotes included.

4.3 **[FIX] Backslash escapes in unquoted values.** The spec removes the
backslash, preserving the literal value of the escaped character (`A=a\ b`
→ `a b`). Upstream never unescapes unquoted values (value keeps `a\ b`).

4.4 **[FIX] Unquoted value ends at `=`, quotes, `$`, etc. per state
machine** — upstream's `[^ \r\n]*` line model differs in many subtle
ways (e.g. nothing is escaped-aware); fixed by the state machine.

4.5 **[FIX] Single-quoted strings must be fully literal.** The spec:
single quotes preserve the literal value of *every* character, `\` has
no effect, and a `'` can never appear inside a single-quoted string.
Upstream decodes `\\` and `\'` inside single quotes
(`_single_quoted_value` + `_single_quote_escapes`), so `A='a\b'` yields
`ab` instead of `a\b`, and `A='it\'s'` yields `it's` instead of being a
parse error... (upstream even documents this in `set_key`).
*Fix: single quotes are literal; `\` inside them is a character.*

4.6 **[FIX] Double-quote escapes are POSIX, not Python.** The spec keeps
a backslash inside double-quoted strings unless it precedes `"`, `$`,
`` ` ``, `\`, or LF (the line-continuation case). Upstream decodes
Python `unicode-escape` sequences (`\n` → newline, `\t` → tab,
`\a`, `\b`, `\f`, `\v`...) via `decode_escapes`
(`_double_quote_escapes`). Under the spec, `A="a\nb"` is literally
`a\nb` (backslash + n). *Fix: POSIX rules.*

4.7 **[FIX] Unterminated quotes are parse errors.** EOF inside `'` or
`"` must error. Upstream's regexes fail to match and the line is logged
as a warning and *skipped* (see 6.1).

4.8 **[FIX] Trailing backslash at EOF** (`FOO=bar\`): the spec appends a
literal backslash and flushes. Upstream leaves it in the value; the
handling only coincides by accident and differs in quoted contexts.

4.9 **[FIX] Trailing whitespace after a closing quote is value text,
not comment.** Upstream strips `#...` right after a closing quote (see
2.2) and allows a comment right after `"`/`'` with only spaces between —
the spec agrees for whitespace-preceded `#` but not for e.g.
`A="x"#y` (4.1/2.2 cover this).

## 5. Parameter expansion (`syntax.md`, `evaluation.md`)

5.1 **[FIX] Simple `$NAME` expansions.** The spec expands both `$FOO`
and `${FOO}`. Upstream only recognizes the braced form
(`_posix_variable` in `variables.py`), so `A=$FOO` is the literal
`$FOO`.

5.2 **[FIX] Only `:-` operator supported.** The spec defines eight
operators: `-`, `:-`, `=`, `:=`, `+`, `:+`, `?`, `:?`, with
POSIX semantics, including the *side effect* that `=`/`:=` assign the
default into the local scope and `?`/`:?` raise a "missing required
value" error. Upstream supports only `${NAME:-default}`.

5.3 **[FIX] Nested expansions.** `${A:-${B:-c}}` is valid per the spec
(dollar state inside expansion value state). Upstream's flat regex
cannot express nesting.

5.4 **[FIX] Expansions in expansion values.** `${A:-$B}` /
`${A:-x$B}` must expand `$B` when the default is used. Upstream's
`default` group is captured raw and never re-expanded... (it happens to
be interpolated? No — it is used verbatim).
*Fix: expansion values are evaluated as expressions per the spec.*

5.5 **[FIX] Special and positional parameters must error.** `$$`, `$@`,
`$*`, `$#`, `$?`, `$!`, `$-`, `$0`–`$9`, `${1}` are parse errors in the
spec (dollar state / complex expansion start state). Upstream treats all
of them as literals.

5.6 **[FIX] `$` followed by anything else is a literal `$`.** The spec
reconsumes in the return state with a literal `$` appended (e.g.
`A=$ `, `A=$.`, `A=100$`). Upstream also keeps it literally, but with
different adjacency semantics because expansions are found post-hoc in
the joined string; the state machine fixes corner cases like `A=a$b`
(`b` is a valid expansion name upstream... `$b` would expand to "").
Under the spec `A=a$b` expands `b`.

5.7 **[FIX] Undefined expansions expand to empty string.** Upstream:
`env.get(name, default)` with `default=""` when absent — same result,
but only after 5.1–5.3 are fixed does it apply to all forms.

5.8 **[FIX] Unescaped shell reserved characters must be parse
errors.** `` ` `` (command substitution), `|`, `&`, `;`, `<`, `>`, `(`,
`)` inside unquoted values and expansion values, and `` ` `` inside
double quotes, are parse errors per the tokenizer ("unsupported command
expansion", "unescaped reserved shell character", "unsupported special
shell parameter"). Also `${#VAR}` and pattern-matching forms must fail
(complex expansion start/expansion states). Upstream stores them all
verbatim.

5.9 **[FIX] Expansion resolution order.** The spec's "resolving a name"
prefers the local scope first when override is true, and the
environment first when override is false. Upstream's
`resolve_variables` approximates this, but evaluates each line against
a snapshot taken line-by-line without the spec's "skip evaluation when
defined in env and not overriding" rule (see 6.3).

## 6. Parsing & evaluation semantics (`parsing.md`, `evaluation.md`)

6.1 **[FIX] Parse errors must be errors.** Every "Parse error" in the
state machine must produce a parse error for the input. Upstream's
`parse_binding` catches its internal `Error`, logs
"could not parse statement starting at line N", and *skips* the line;
`load_dotenv`/`dotenv_values` return partial data silently. The spec
conformance suite asserts `tokenize(input) === error`, so silent
recovery is not conformance-compatible.
*Fix: `tokenize`/`parse`/`evaluate` raise `ParseError` (with line
information in the message).*

6.2 **[FIX] Evaluation error taxonomy.** The spec distinguishes
evaluation errors from "Missing required value" errors (from `?`/`:?`).
*Fix: `EvaluationError`, plus `UndefinedVariable` for `?`/`:?` — that is
the name the conformance suite gives this error kind, while `evaluation.md`
only describes the outcome.*

6.3 **[FIX] Override semantics for assignments.** Per "Evaluating an
assignment", when the override flag is false and the variable is already
in the environment, the assignment's value expression must *not* be
evaluated at all (side effects of `:=` inside it must not happen) and
the local scope gets the *environment* value. Upstream always evaluates
the right-hand side and instead filters at export time.

6.4 **[FIX] `=` and `:=` assignment side effect** must update the local
scope (visible to later expansions in the same file). Upstream has
nothing analogous (no `=`/`:=` support).

6.5 **[FIX] Exporting algorithm.** `exporting.md`: set each key of the
evaluated map into the process environment if override is true or the
key is not already defined. Upstream's `set_as_environment_variables`
uses `if k in os.environ` — matching for `os.environ`, but combined with
6.3 it skips values *after* interpolation rather than skipping
evaluation; the new evaluator implements the spec directly.

6.6 **[DEV] `override` default differs between the evaluator and the
high-level API.** `evaluation.md` makes `override` false by default, and
`dotenv.variables.evaluate()` uses that default. `DotEnv` (and therefore
`load_dotenv`/`dotenv_values`/`get_key`) keeps upstream's
`override=True`: those functions have always preferred the file they read
over the ambient environment, and the difference is observable in
`dotenv_values()` on a file that references a name the process already
exports. Callers who want the spec's precedence pass `override=False`.

## 7. Writer-side behaviors (outside the spec's grammar)

The spec covers parsing/evaluating/exporting only; `set_key`,
`unset_key` and `dotenv list` are python-dotenv extensions. They must,
however, *round-trip* values through the spec-conformant parser:

7.1 **[FIX] `set_key` quoting must emit spec-safe values.** The old
scheme (`'value'` with `\\` and `\'` escapes) relied on the non-spec
single-quote escape decoding (4.5) and would corrupt values such as
`C:\path` or `it's` on re-read. *Fix: quote with double quotes,
escaping `\`, `"`, `$` and `` ` `` — the only characters that are
special inside double-quoted strings under the spec.*

7.2 **[FIX] Writer parses with the new parser.** Writers previously
re-emitted `Binding.original` text; the new AST nodes carry source
spans so `set_key`/`unset_key` can splice the original text while
erroring on genuinely broken files (6.1).

7.3 **[FIX] `export` removed from the writer too.** `set_key(export=True)`
and `dotenv --export set` prepended `export ` to the line they wrote.
Since the grammar rejects that prefix (3.4), those options produced files
this library cannot read, i.e. a writer that could invalidate its own
output. *Fix: both options are gone; the only assignment form is
`KEY=value`. `dotenv list --format export` is unaffected: it prints shell
commands rather than a dotenv document.*

## 8. Summary of public API impact

- `dotenv_values` / `load_dotenv` / `get_key` / `DotEnv.dict()` now
  raise `dotenv.parser.ParseError` (a `ValueError` subclass) on inputs
  that violate the grammar, instead of warning and skipping.
- Values are `str` only; `None` values from valueless keys disappear
  (3.3).
- `interpolate=False` is retained as an extension that skips the
  evaluation stage's expansion step (the conformance path always
  evaluates). **[DEV]**
- `export` support is removed from parsing (3.4) and from the writer
  (7.3): `set_key`'s `export` argument and the CLI's `--export` option are
  gone, because writing that prefix produced a file the parser rejects.
- Assignment names are POSIX portable names, so a document whose keys use
  other characters (e.g. `é=x`) is now a parse error rather than a binding.
- New importable surface for conformance testing:
  `dotenv.parser.tokenize`, `dotenv.parser.parse` and
  `dotenv.variables.evaluate(text, env, override)`.

## 9. Conformance suite

`tests/spec/` is generated from the spec repository's JSON fixtures by
[`dotenv-spec-converter`][converter]; the files are committed so that a
plain `pytest` run is a conformance run, and each module's docstring
records the spec revision it came from. Regenerate them with:

```console
$ dotenv-spec-convert <spec>/tests -o tests/spec \
    --library dotenv --marker dotenv_spec --spec-rev <revision>
```

The suite carries the `dotenv_spec` marker, so `pytest -m 'not dotenv_spec'`
runs only this project's own tests.

Two properties of the implementation exist to satisfy this suite and are
worth knowing about:

- A spec evaluation case with no `env` is rendered with an empty
  environment, because `evaluate()` reads `os.environ` by default, as the
  specification's definition of an environment variable requires. The
  generated tests therefore never depend on the machine that runs them.
- `UndefinedVariable` is named after the `error` string the fixtures use.
  `evaluation.md` itself only names the outcome ("immediately abort") and
  leaves the class to the implementation.

**Known failures.** `tests/test_cli.py` has four failures on Windows that
are present at the upstream base commit as well: they shell out to
`printenv`, which is not a Windows command. Everything else passes.

[converter]: https://github.com/Sampo-Kolu/dotenv-spec-converter
