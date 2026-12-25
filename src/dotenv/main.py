"""Main user-facing API for reading and writing .env files.

Parsing and evaluation follow the POSIX-compliant dotenv specification
(`dotenv-spec`); see `dotenv.parser` and `dotenv.variables`.
"""

import io
import logging
import os
import pathlib
import stat
import sys
import tempfile
from collections import OrderedDict
from contextlib import contextmanager
from typing import (
    IO,
    Dict,
    Generator,
    Iterator,
    List,
    Optional,
    Tuple,
    Union,
)

from .parser import Assignment, Characters, parse
from .variables import evaluate_nodes

# A type alias for a string path to be used for the paths in this file.
# These paths may flow to `open()` and `os.replace()`.
StrPath = Union[str, "os.PathLike[str]"]

logger = logging.getLogger(__name__)

_BOM = "\ufeff"  # a byte order mark is tolerated at the start of a file


def _split_bom(text: str) -> Tuple[str, str]:
    """Split a leading byte order mark off `text`.

    A byte order mark is not part of the dotenv grammar, but dropping it
    silently is what a UTF-8 decoder does, so writers keep it in front of
    the file they rewrite instead of losing it.

    Args:
        text: Raw text of a dotenv document.

    Returns:
        A `(bom, rest)` pair, where `bom` is the byte order mark (or an
        empty string) and `rest` is the text to parse.
    """
    if text.startswith(_BOM):
        return _BOM, text[len(_BOM) :]
    return "", text


def _load_dotenv_disabled() -> bool:
    """Return whether loading dotenv files has been disabled."""
    if "PYTHON_DOTENV_DISABLED" not in os.environ:
        return False
    value = os.environ["PYTHON_DOTENV_DISABLED"].casefold()
    return value in {"1", "true", "t", "yes", "y"}


def _source_value(text: str, node: Assignment) -> str:
    """Render an assignment's value with escapes resolved.

    Literal segments contribute their decoded text; expansions (if any
    survived tokenization, i.e. when `expand` was true) contribute their
    original source text, so this is the value prior to interpolation.

    Args:
        text: The source document the node was parsed from.
        node: The assignment node to render.

    Returns:
        The value string, before parameter expansion.
    """
    parts: List[str] = []
    for segment in node.value:
        if segment.kind == "Characters":
            assert isinstance(segment, Characters)
            parts.append(segment.value)
        else:
            parts.append(text[segment.src_start : segment.src_end])
    return "".join(parts)


def _binding_range(text: str, node: Assignment) -> Tuple[int, int]:
    """Compute the source range to replace/delete for one assignment.

    The range covers the assignment itself and, when the remainder of
    the physical line is blank or a comment, the rest of that line
    (including its linefeed), matching the whole-line semantics the
    writers have always had. When another assignment shares the line,
    only the value's own range is covered.

    Args:
        text: The source document.
        node: The assignment node.

    Returns:
        A `(start, end)` slice range into `text`.
    """
    start = node.src_start
    end = node.src_end
    j = end
    while j < len(text) and text[j] in " \t":
        j += 1
    if j >= len(text):
        end = len(text)
    elif text[j] == "\n":
        end = j + 1
    elif text[j] == "#":
        newline = text.find("\n", j)
        end = len(text) if newline == -1 else newline + 1
    return start, end


class DotEnv:
    """Read a dotenv document and turn it into environment variables."""

    def __init__(
        self,
        dotenv_path: Optional[StrPath],
        stream: Optional[IO[str]] = None,
        verbose: bool = False,
        encoding: Optional[str] = None,
        interpolate: bool = True,
        override: bool = True,
    ) -> None:
        """Initialize a reader for a dotenv document.

        Args:
            dotenv_path: Path to the dotenv file, or `None` to read from
                `stream`.
            stream: Text stream holding the document, used when
                `dotenv_path` is `None`.
            verbose: Whether to log a warning when the file is missing or
                a key is not found.
            encoding: Encoding used to read the file; defaults to
                UTF-8, the only encoding the specification allows.
            interpolate: Whether to evaluate parameter expansions; when
                false, values are returned as written.
            override: Whether values in the document take precedence over
                environment variables of the same name, both when
                resolving expansions and when exporting. The
                specification's own default is `False`; this class keeps
                upstream's `True` because `dotenv_values` has always
                preferred the file it reads.
        """
        self.dotenv_path: Optional[StrPath] = dotenv_path
        if isinstance(dotenv_path, str):
            self.dotenv_path = os.path.expanduser(dotenv_path)
        elif dotenv_path is not None:
            self.dotenv_path = pathlib.Path(dotenv_path).expanduser()
        self.stream: Optional[IO[str]] = stream
        self._dict: Optional[Dict[str, Optional[str]]] = None
        self.verbose: bool = verbose
        # The specification requires UTF-8 (`syntax.md`), so that is what a
        # document is decoded with unless the caller says otherwise. Going
        # through the locale codec instead would turn a leading byte order
        # mark into mojibake before the parser ever sees it.
        self.encoding: str = encoding or "utf-8"
        self.interpolate: bool = interpolate
        self.override: bool = override

    @contextmanager
    def _get_stream(self) -> Generator[IO[str], None, None]:
        if self.dotenv_path and _is_file_or_fifo(self.dotenv_path):
            with open(self.dotenv_path, encoding=self.encoding) as stream:
                yield stream
        elif self.stream is not None:
            yield self.stream
        else:
            if self.verbose:
                logger.info(
                    "python-dotenv could not find configuration file %s.",
                    self.dotenv_path or ".env",
                )
            yield io.StringIO("")

    def read(self) -> str:
        """Return the full text of the dotenv document.

        A leading byte order mark is dropped. Strictly, U+FEFF is neither
        whitespace nor an identifier start, so the state machine would
        reject it, but stripping it belongs to the decoding layer for
        UTF-8 files; see `docs/dotenv-spec-gaps.md`, 1.3.
        """
        with self._get_stream() as stream:
            text = stream.read()
        return _split_bom(text)[1]

    def dict(self) -> Dict[str, Optional[str]]:
        """Return dotenv as dict.

        Values are evaluated per the specification: parameter
        expansions are resolved against the process environment and
        earlier assignments, honouring the override flag. When
        `interpolate` is false, values are returned with escapes
        resolved but expansions left as literal text (a library
        extension outside the specification).

        Raises:
            dotenv.parser.ParseError: If the document violates the
                POSIX-compliant dotenv grammar.
        """
        if self._dict is not None:
            return self._dict

        text = self.read()
        nodes = parse(text, expand=self.interpolate)

        if self.interpolate:
            self._dict = OrderedDict(
                evaluate_nodes(nodes, os.environ, override=self.override)
            )
        else:
            self._dict = OrderedDict(
                (node.name, _source_value(text, node)) for node in nodes
            )

        return self._dict

    def parse(self) -> Iterator[Tuple[str, Optional[str]]]:
        """Yield (key, value) pairs before parameter interpolation.

        Raises:
            dotenv.parser.ParseError: If the document violates the
                POSIX-compliant dotenv grammar.
        """
        text = self.read()
        for node in parse(text):
            if node.name:
                yield node.name, _source_value(text, node)

    def set_as_environment_variables(self) -> bool:
        """Load the current dotenv as system environment variable.

        Follows the exporting algorithm from the specification: each key
        of the evaluated local scope is written to the process
        environment when the override flag is set or the variable is not
        already defined.
        """
        data = self.dict()
        if not data:
            return False

        for k, v in data.items():
            if self.override or k not in os.environ:
                if v is not None:
                    os.environ[k] = v

        return True

    def get(self, key: str) -> Optional[str]:
        """Return the value of `key`, or `None` when it is not defined.

        Args:
            key: Name to look up in the evaluated document.

        Returns:
            The evaluated value, or `None` if the document does not assign
            the name. When `verbose`, a missing key is also logged.
        """
        data = self.dict()

        if key in data:
            return data[key]

        if self.verbose:
            logger.warning("Key %s not found in %s.", key, self.dotenv_path)

        return None


def get_key(
    dotenv_path: StrPath,
    key_to_get: str,
    encoding: Optional[str] = "utf-8",
) -> Optional[str]:
    """Get the value of a given key from the given .env.

    Returns `None` if the key isn't found or doesn't have a value.
    """
    return DotEnv(dotenv_path, verbose=True, encoding=encoding).get(key_to_get)


def _discard_temp_file(path: pathlib.Path) -> None:
    """Delete `rewrite`'s temporary file, ignoring any failure to do so.

    This runs while another exception is propagating, so it must not raise:
    that error is the one worth reporting. On Windows, a file whose mode has
    no owner-write bit carries the read-only attribute and can't be unlinked,
    so the mode is reset before a second attempt.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        try:
            path.chmod(stat.S_IWRITE | stat.S_IREAD)
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "python-dotenv could not remove the temporary file %s", path
            )


@contextmanager
def rewrite(
    path: StrPath,
    encoding: Optional[str],
    follow_symlinks: bool = False,
) -> Generator[Tuple[IO[str], IO[str]], None, None]:
    """Rewrite a file in place through a temporary file.

    Yields the open source file (which may be empty if `path` does not
    exist) and the temporary destination. The destination replaces
    `path` only when the body of the `with` block completes without
    raising, so a failure leaves the original file untouched; the
    original file's mode is carried over to the replacement.

    Args:
        path: The file to rewrite.
        encoding: Encoding used for both the source and the replacement.
        follow_symlinks: Whether to rewrite the file a symlink points at
            instead of the symlink itself.

    Yields:
        A `(source, destination)` pair of open text files.
    """
    if follow_symlinks:
        path = os.path.realpath(path)

    try:
        source: IO[str] = open(path, encoding=encoding)
        try:
            path_stat = os.lstat(path)
            original_mode: Optional[int] = (
                stat.S_IMODE(path_stat.st_mode)
                if stat.S_ISREG(path_stat.st_mode)
                else None
            )
        except BaseException:
            source.close()
            raise
    except FileNotFoundError:
        source = io.StringIO("")
        original_mode = None

    try:
        temp_file = tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            delete=False,
            prefix=".tmp_",
            dir=os.path.dirname(os.path.abspath(path)),
        )
    except OSError as err:
        source.close()
        # Report the target path, not the name of the temporary file.
        err.filename = os.fspath(path)
        raise

    with temp_file as dest:
        dest_path = pathlib.Path(dest.name)
        error = None

        try:
            with source:
                yield (source, dest)
        except BaseException as err:
            error = err

    if error is None:
        try:
            if original_mode is not None:
                os.chmod(dest_path, original_mode)

            os.replace(dest_path, path)
        except BaseException:
            _discard_temp_file(dest_path)
            raise
    else:
        _discard_temp_file(dest_path)
        raise error from None


def _quote_value(value_to_set: str) -> str:
    """Render a value as a spec-conformant double-quoted string.

    Inside double-quoted strings, only backslash, double quote, dollar
    sign and backtick are special (syntax.md); escaping those four makes
    the value survive a round-trip through the spec-conformant parser.

    Args:
        value_to_set: The raw value to encode.

    Returns:
        The value wrapped in double quotes with the necessary escapes.
    """
    escaped = (
        value_to_set.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return f'"{escaped}"'


def set_key(
    dotenv_path: StrPath,
    key_to_set: str,
    value_to_set: str,
    quote_mode: str = "always",
    encoding: Optional[str] = "utf-8",
    follow_symlinks: bool = False,
) -> Tuple[Optional[bool], str, str]:
    """Adds or updates a key/value to the given .env file.

    The target .env file is created if it doesn't exist.

    The value is written as a double-quoted string whenever it is quoted,
    because that is the only form of the specification's grammar that can
    represent an arbitrary value and survive a round trip through the
    parser: single quotes have no escape mechanism at all, so a value
    containing `'` cannot be written with them.

    This function doesn't follow symlinks by default, to avoid accidentally
    modifying a file at a potentially untrusted path. If you don't need this
    protection and need symlinks to be followed, use `follow_symlinks`.

    Args:
        dotenv_path: Path of the file to write.
        key_to_set: Name of the assignment to add or update.
        value_to_set: Raw value to write; it is escaped as needed.
        quote_mode: One of `always`, `auto` or `never`. `never` writes the
            value verbatim, which is only valid for text that is not
            special to the grammar.
        encoding: Encoding used to read and write the file.
        follow_symlinks: Whether to write through a symbolic link.

    Returns:
        A `(success, key, value)` tuple.

    Raises:
        ValueError: If `quote_mode` is not one of the accepted values.
        dotenv.parser.ParseError: If the existing file violates the
            POSIX-compliant dotenv grammar.
    """
    if isinstance(dotenv_path, str):
        dotenv_path = os.path.expanduser(dotenv_path)
    else:
        dotenv_path = pathlib.Path(dotenv_path).expanduser()
    if quote_mode not in ("always", "auto", "never"):
        raise ValueError(f"Unknown quote_mode: {quote_mode}")

    quote = quote_mode == "always" or (
        quote_mode == "auto" and not value_to_set.isalnum()
    )

    if quote:
        value_out = _quote_value(value_to_set)
    else:
        value_out = value_to_set
    line_out = f"{key_to_set}={value_out}\n"

    with rewrite(
        dotenv_path, encoding=encoding, follow_symlinks=follow_symlinks
    ) as (
        source,
        dest,
    ):
        bom, text = _split_bom(source.read())
        replaced = False
        pieces: List[str] = []
        cursor = 0
        for node in parse(text):
            if node.name == key_to_set:
                start, end = _binding_range(text, node)
                pieces.append(text[cursor:start])
                pieces.append(line_out)
                cursor = end
                replaced = True
        if not replaced:
            pieces.append(text)
            if text and not text.endswith("\n"):
                pieces.append("\n")
            pieces.append(line_out)
        else:
            pieces.append(text[cursor:])
        dest.write(bom + "".join(pieces))

    return True, key_to_set, value_to_set


def unset_key(
    dotenv_path: StrPath,
    key_to_unset: str,
    quote_mode: str = "always",
    encoding: Optional[str] = "utf-8",
    follow_symlinks: bool = False,
) -> Tuple[Optional[bool], str]:
    """Removes a given key from the given `.env` file.

    If the .env path given doesn't exist, fails.
    If the given key doesn't exist in the .env, fails.

    This function doesn't follow symlinks by default, to avoid accidentally
    modifying a file at a potentially untrusted path. If you don't need this
    protection and need symlinks to be followed, use `follow_symlinks`.

    Raises:
        dotenv.parser.ParseError: If the existing file violates the
            POSIX-compliant dotenv grammar.
    """
    if isinstance(dotenv_path, str):
        dotenv_path = os.path.expanduser(dotenv_path)
    else:
        dotenv_path = pathlib.Path(dotenv_path).expanduser()
    if not os.path.exists(dotenv_path):
        logger.warning("Can't delete from %s - it doesn't exist.", dotenv_path)
        return None, key_to_unset

    removed = False
    with rewrite(
        dotenv_path, encoding=encoding, follow_symlinks=follow_symlinks
    ) as (
        source,
        dest,
    ):
        bom, text = _split_bom(source.read())
        pieces: List[str] = []
        cursor = 0
        for node in parse(text):
            if node.name == key_to_unset:
                start, end = _binding_range(text, node)
                pieces.append(text[cursor:start])
                cursor = end
                removed = True
        pieces.append(text[cursor:])
        dest.write(bom + "".join(pieces))

    if not removed:
        logger.warning(
            "Key %s not removed from %s - key doesn't exist.",
            key_to_unset,
            dotenv_path,
        )
        return None, key_to_unset

    return removed, key_to_unset


def _walk_to_root(path: str) -> Iterator[str]:
    """Yield directories starting from the given directory up to the root."""
    if not os.path.exists(path):
        raise IOError("Starting path not found")

    if os.path.isfile(path):
        path = os.path.dirname(path)

    last_dir = None
    current_dir = os.path.abspath(path)
    while last_dir != current_dir:
        yield current_dir
        parent_dir = os.path.abspath(os.path.join(current_dir, os.path.pardir))
        last_dir, current_dir = current_dir, parent_dir


def find_dotenv(
    filename: str = ".env",
    raise_error_if_not_found: bool = False,
    usecwd: bool = False,
) -> str:
    """Search in increasingly higher folders for the given file.

    A leading `~` in `filename` is expanded to the user's home directory, and
    an absolute `filename` is returned as is if it exists.

    Returns path to the file if found, or an empty string otherwise
    """
    filename = os.path.expanduser(filename)

    def _is_interactive():
        """Decide whether this is running in a REPL or IPython notebook."""
        if hasattr(sys, "ps1") or hasattr(sys, "ps2"):
            return True
        try:
            main = __import__("__main__", None, None, fromlist=["__file__"])
        except ModuleNotFoundError:
            return False
        return not hasattr(main, "__file__")

    def _is_debugger():
        return sys.gettrace() is not None

    if (
        usecwd
        or _is_interactive()
        or _is_debugger()
        or getattr(sys, "frozen", False)
    ):
        # Should work without __file__, e.g. in REPL or IPython notebook.
        path = os.getcwd()
    else:
        # will work for .py files
        frame = sys._getframe()
        current_file = __file__

        while frame.f_code.co_filename == current_file or not os.path.exists(
            frame.f_code.co_filename
        ):
            assert frame.f_back is not None
            frame = frame.f_back
        frame_filename = frame.f_code.co_filename
        path = os.path.dirname(os.path.abspath(frame_filename))

    for dirname in _walk_to_root(path):
        check_path = os.path.join(dirname, filename)
        if _is_file_or_fifo(check_path):
            return check_path

    if raise_error_if_not_found:
        raise IOError("File not found")

    return ""


def load_dotenv(
    dotenv_path: Optional[StrPath] = None,
    stream: Optional[IO[str]] = None,
    verbose: bool = False,
    override: bool = False,
    interpolate: bool = True,
    encoding: Optional[str] = "utf-8",
) -> bool:
    """Parse a .env file and then load all the variables found as environment variables.

    Parameters:
        dotenv_path: Absolute or relative path to .env file. A leading `~` is
            expanded to the user's home directory.
        stream: Text stream (such as `io.StringIO`) with .env content, used if
            `dotenv_path` is `None`.
        verbose: Whether to output a warning the .env file is missing.
        override: Whether to override the system environment variables with the variables
            from the `.env` file.
        interpolate: Whether to expand variables using POSIX parameter expansion.
        encoding: Encoding to be used to read the file.

    Returns:
        Bool: True if at least one environment variable is set else False

    If both `dotenv_path` and `stream` are `None`, `find_dotenv()` is used to find the
    .env file with its default parameters. If you need to change the default parameters
    of `find_dotenv()`, you can explicitly call `find_dotenv()` and pass the result
    to this function as `dotenv_path`.

    If the environment variable `PYTHON_DOTENV_DISABLED` is set to a truthy value,
    .env loading is disabled.

    Raises:
        dotenv.parser.ParseError: If the file violates the
            POSIX-compliant dotenv grammar.
    """
    if _load_dotenv_disabled():
        logger.debug(
            "python-dotenv: .env loading disabled by PYTHON_DOTENV_DISABLED environment variable"
        )
        return False

    if dotenv_path is None and stream is None:
        dotenv_path = find_dotenv()

    dotenv = DotEnv(
        dotenv_path=dotenv_path,
        stream=stream,
        verbose=verbose,
        interpolate=interpolate,
        override=override,
        encoding=encoding,
    )
    return dotenv.set_as_environment_variables()


def dotenv_values(
    dotenv_path: Optional[StrPath] = None,
    stream: Optional[IO[str]] = None,
    verbose: bool = False,
    interpolate: bool = True,
    encoding: Optional[str] = "utf-8",
) -> Dict[str, Optional[str]]:
    """Parse a .env file and return its content as a dict.

    Parameters:
        dotenv_path: Absolute or relative path to the .env file. A leading `~` is
            expanded to the user's home directory.
        stream: `StringIO` object with .env content, used if `dotenv_path` is `None`.
        verbose: Whether to output a warning if the .env file is missing.
        interpolate: Whether to expand variables using POSIX parameter expansion.
        encoding: Encoding to be used to read the file.

    Returns:
        A dict of string values; every syntactically valid assignment in
        a POSIX-compliant dotenv file has a value, so values are never
        `None`.

    If both `dotenv_path` and `stream` are `None`, `find_dotenv()` is used to find the
    .env file.

    Raises:
        dotenv.parser.ParseError: If the file violates the
            POSIX-compliant dotenv grammar.
    """
    if dotenv_path is None and stream is None:
        dotenv_path = find_dotenv()

    return DotEnv(
        dotenv_path=dotenv_path,
        stream=stream,
        verbose=verbose,
        interpolate=interpolate,
        override=True,
        encoding=encoding,
    ).dict()


def _is_file_or_fifo(path: StrPath) -> bool:
    """Return True if `path` exists and is either a regular file or a FIFO."""
    if os.path.isfile(path):
        return True

    try:
        st = os.stat(path)
    except (FileNotFoundError, OSError):
        return False

    return stat.S_ISFIFO(st.st_mode)
