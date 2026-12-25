"""Read, write, and use POSIX-compliant `.env` files.

The public API is re-exported here: `load_dotenv` and `dotenv_values` for
reading, `set_key` and `unset_key` for writing, `find_dotenv` and
`get_key` for lookup. Parsing follows the POSIX-compliant dotenv
specification; see `docs/dotenv-spec-gaps.md` for the deviations.
"""

from typing import Any, Optional

from .main import (
    dotenv_values,
    find_dotenv,
    get_key,
    load_dotenv,
    set_key,
    unset_key,
)
from .parser import ParseError
from .variables import EvaluationError, MissingRequiredValueError


def load_ipython_extension(ipython: Any) -> None:
    """Register the %dotenv magic with an IPython shell."""
    from .ipython import load_ipython_extension

    load_ipython_extension(ipython)


def get_cli_string(
    path: Optional[str] = None,
    action: Optional[str] = None,
    key: Optional[str] = None,
    value: Optional[str] = None,
    quote: Optional[str] = None,
):
    """Returns a string suitable for running as a shell script.

    Useful for converting a arguments passed to a fabric task
    to be passed to a `local` or `run` command.
    """
    command = ["dotenv"]
    if quote:
        command.append(f"-q {quote}")
    if path:
        command.append(f"-f {path}")
    if action:
        command.append(action)
        if key:
            command.append(key)
            if value:
                if " " in value:
                    command.append(f'"{value}"')
                else:
                    command.append(value)

    return " ".join(command).strip()


__all__ = [
    "get_cli_string",
    "load_dotenv",
    "dotenv_values",
    "get_key",
    "set_key",
    "unset_key",
    "find_dotenv",
    "load_ipython_extension",
    "ParseError",
    "EvaluationError",
    "MissingRequiredValueError",
]
