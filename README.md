# python-dotenv

[![Build Status][build_status_badge]][build_status_link]
[![PyPI version][pypi_badge]][pypi_link]

python-dotenv reads key-value pairs from a `.env` file and can set them as
environment variables. It helps in the development of applications following the
[12-factor](https://12factor.net/) principles.

- [Getting Started](#getting-started)
- [Other Use Cases](#other-use-cases)
  - [Load configuration without altering the environment](#load-configuration-without-altering-the-environment)
  - [Parse configuration as a stream](#parse-configuration-as-a-stream)
  - [Load .env files in IPython](#load-env-files-in-ipython)
- [Command-line Interface](#command-line-interface)
- [File format](#file-format)
  - [Multiline values](#multiline-values)
  - [Variable expansion](#variable-expansion)
- [Related Projects](#related-projects)
- [Acknowledgements](#acknowledgements)

## Getting Started

```shell
pip install python-dotenv
```

If your application takes its configuration from environment variables, like a
12-factor application, launching it in development is not very practical because
you have to set those environment variables yourself.

To help you with that, you can add python-dotenv to your application to make it
load the configuration from a `.env` file when it is present (e.g. in
development) while remaining configurable via the environment:

```python
from dotenv import load_dotenv

load_dotenv()  # reads variables from a .env file and sets them in os.environ

# Code of your application, which uses environment variables (e.g. from `os.environ` or
# `os.getenv`) as if they came from the actual environment.
```

By default, `load_dotenv()` will:

- Look for a `.env` file in the same directory as the Python script (or higher up the directory tree).
- Read each key-value pair and add it to `os.environ`.
- **Not override** existing environment variables (`override=False`). Pass `override=True` to override existing variables.

To configure the development environment, add a `.env` in the root directory of
your project:

```
.
├── .env
└── foo.py
```

The syntax of `.env` files supported by python-dotenv is similar to that of
Bash:

```bash
# Development settings
DOMAIN=example.org
ADMIN_EMAIL=admin@${DOMAIN}
ROOT_URL=${DOMAIN}/app
```

If you use variables in values, ensure they are surrounded with `{` and `}`,
like `${DOMAIN}`, as bare variables such as `$DOMAIN` are not expanded.

You will probably want to add `.env` to your `.gitignore`, especially if it
contains secrets like a password.

See the section "[File format](#file-format)" below for more information about what you can write in a `.env` file.

## Other Use Cases

### Load configuration without altering the environment

The function `dotenv_values` works more or less the same way as `load_dotenv`,
except it doesn't touch the environment, it just returns a `dict` with the
values parsed from the `.env` file.

```python
from dotenv import dotenv_values

config = dotenv_values(".env")  # config = {"USER": "foo", "EMAIL": "foo@example.org"}
```

This notably enables advanced configuration management:

```python
import os
from dotenv import dotenv_values

config = {
    **dotenv_values(".env.shared"),  # load shared development variables
    **dotenv_values(".env.secret"),  # load sensitive variables
    **os.environ,  # override loaded values with environment variables
}
```

### Parse configuration as a stream

`load_dotenv` and `dotenv_values` accept [streams][python_streams] via their
`stream` argument. It is thus possible to load the variables from sources other
than the filesystem (e.g. the network).

```python
from io import StringIO

from dotenv import load_dotenv

config = StringIO("USER=foo\nEMAIL=foo@example.org")
load_dotenv(stream=config)
```

### Load .env files in IPython

You can use dotenv in IPython. By default, it will use `find_dotenv` to search for a
`.env` file:

```python
%load_ext dotenv
%dotenv
```

You can also specify a path:

```python
%dotenv relative/or/absolute/path/to/.env
%dotenv ~/path/to/.env
```

Optional flags:

- `-o` to override existing variables.
- `-v` for increased verbosity.

### Disable load_dotenv

Set `PYTHON_DOTENV_DISABLED=1` to disable `load_dotenv()` from loading .env
files or streams. Useful when you can't modify third-party package calls or in
production.

## Command-line Interface

A CLI interface `dotenv` is also included, which helps you manipulate the `.env`
file without manually opening it.

```shell
$ pip install "python-dotenv[cli]"
$ dotenv set USER foo
$ dotenv set EMAIL foo@example.org
$ dotenv list
USER=foo
EMAIL=foo@example.org
$ dotenv list --format=json
{
  "USER": "foo",
  "EMAIL": "foo@example.org"
}
$ dotenv run -- python foo.py
```

Run `dotenv --help` for more information about the options and subcommands.

## File format

This project implements the [POSIX-compliant dotenv format][dotenv-spec]: a
subset of Bash's assignment syntax defined by a formal grammar and a
language-agnostic conformance suite, which this repository's test suite runs.
Where this library still departs from the specification,
[docs/dotenv-spec-gaps.md](docs/dotenv-spec-gaps.md) lists and explains every
deviation. Reading from FIFOs (named pipes) on Unix systems is also supported.

Keys are unquoted POSIX portable names: a letter or an underscore followed by
letters, digits or underscores. Values can be unquoted, single- or
double-quoted. A key must be followed immediately by its equal sign, and an
unquoted value ends at the first unescaped space, tab or newline, so
`KEY = value` and `KEY= value` are parse errors: write `KEY=value`, and escape
the spaces of a value that needs them (`KEY=a\ b`). Indentation before a key is
fine. A `#` starts a comment when it is the first non-blank character of a
line, or when it follows a value that whitespace has already ended.

Allowed escape sequences:

- in unquoted values: a backslash before any character yields that character,
  and a backslash before a newline removes the newline
- in double-quoted values: `\\`, `\"`, `\$`, `` \` ``, and a backslash before a
  newline, which removes the newline
- in single-quoted values: none. A `'` always ends the string.

Any other escape keeps its backslash, so `"a\nb"` is the four characters
`a\nb` rather than a newline.

A document that does not follow this grammar is rejected: parsing raises
`dotenv.ParseError` (a `ValueError`) that names the line and character at
fault, rather than skipping the offending line.

### Multiline values

A quoted value may contain literal newlines, which is how a value spans several
lines. Single and double quotes behave the same here:

```bash
FOO="first line
second line"
```

A backslash before a newline does the opposite: it removes the newline, which
is how a long value is split over more than one line of the file:

```bash
FOO=first\
second
```

This assigns `firstsecond`. Note that an unquoted value ends at the first
unescaped space, tab or newline, so spaces inside one have to be escaped as
`\ `:

```bash
FOO=first\ second
```

This assigns `first second`.

### Shell features that are not part of the format

Command substitution is deliberately excluded, so a backtick is a parse error in
an unquoted value and in a double-quoted one, where only `` \` `` is an escape.
Inside single quotes it is an ordinary character, because nothing is special
there. The shell's reserved characters (`|`, `&`, `;`, `<`, `>`, `(` and `)`) are
also parse errors unless they are quoted, because a dotenv file is data, not a
script.

### Variable without a value

Every assignment needs an equal sign. `FOO` on its own is a parse error, and
`FOO=` assigns the empty string.

### Variable expansion

Values are evaluated with POSIX parameter expansion. The supported forms are
`${FOO}`, `$FOO`, and the operators `-`, `:-`, `+`, `:+`, `=`, `:=`, `?` and
`:?`, as in `${FOO:-default}`; `${FOO:+alternate}`; `${FOO:=default}`; and
`${FOO:?message}`, which raises `dotenv.UndefinedVariable` when `FOO` is
unset or empty. Expansions nest, so `${A:-${B:-c}}` works as it does in a
shell. `${FOO=default}` and `${FOO:=default}` also add the name to the file's
own scope, which later assignments see.

An assignment's value is resolved against the process environment and the
assignments above it. Which one wins is the override flag's job:

- With `load_dotenv(override=True)` or `dotenv_values()`, the file's value
  takes precedence over the environment.
- With `load_dotenv(override=False)`, a name that already exists in the
  environment shadows the file's assignment. The shadowed value is not
  evaluated at all, so a `${FOO?}` or `${FOO:=x}` inside it has no effect.

`load_dotenv` and `dotenv_values` additionally accept `interpolate=False`,
which returns values with quotes and escapes processed but `$` left untouched.
That is a library extension: the specification always evaluates expansions.

## Related Projects

- [environs](https://github.com/sloria/environs)
- [Honcho](https://github.com/nickstenning/honcho)
- [dump-env](https://github.com/sobolevn/dump-env)
- [dynaconf](https://github.com/dynaconf/dynaconf)
- [parse_it](https://github.com/naorlivne/parse_it)
- [django-dotenv](https://github.com/jpadilla/django-dotenv)
- [django-environ](https://github.com/joke2k/django-environ)
- [python-decouple](https://github.com/HBNetwork/python-decouple)
- [django-configuration](https://github.com/jezdez/django-configurations)

## Acknowledgements

This project is currently maintained by [Saurabh Kumar][saurabh-homepage] and
[Bertrand Bonnefoy-Claudet][gh-bbc2] and would not have been possible without
the support of these [awesome people][contributors].

[gh-bbc2]: https://github.com/bbc2
[dotenv-spec]: https://github.com/php-xdg/dotenv-spec
[saurabh-homepage]: https://saurabh-kumar.com
[pypi_link]: https://badge.fury.io/py/python-dotenv
[pypi_badge]: https://badge.fury.io/py/python-dotenv.svg
[python_streams]: https://docs.python.org/3/library/io.html
[contributors]: https://github.com/theskumar/python-dotenv/graphs/contributors
[build_status_link]: https://github.com/theskumar/python-dotenv/actions/workflows/test.yml
[build_status_badge]: https://github.com/theskumar/python-dotenv/actions/workflows/test.yml/badge.svg
