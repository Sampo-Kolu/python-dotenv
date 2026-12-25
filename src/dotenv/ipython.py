"""IPython integration for python-dotenv.

Defines the `%dotenv` line magic, which loads a dotenv file into the
interpreter's environment. The module is imported lazily by
`dotenv.load_ipython_extension`, so IPython is only required when the
magic is actually used.
"""

from IPython.core.magic import Magics, line_magic, magics_class  # type: ignore
from IPython.core.magic_arguments import (  # type: ignore
    argument,
    magic_arguments,
    parse_argstring,
)

from .main import find_dotenv, load_dotenv


@magics_class
class IPythonDotEnv(Magics):
    """IPython magic that loads a dotenv file into the current session."""

    @magic_arguments()
    @argument(
        "-o",
        "--override",
        action="store_true",
        help="Indicate to override existing variables",
    )
    @argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Indicate function calls to be verbose",
    )
    @argument(
        "dotenv_path",
        nargs="?",
        type=str,
        default=".env",
        help="Search in increasingly higher folders for the `dotenv_path`",
    )
    @line_magic
    def dotenv(self, line):
        """Load a dotenv file into the session's environment.

        Args:
            line: The raw argument line typed by the user, parsed by
                `parse_argstring` into the magic's arguments.
        """
        args = parse_argstring(self.dotenv, line)
        # Locate the .env file
        dotenv_path = args.dotenv_path
        try:
            dotenv_path = find_dotenv(dotenv_path, True, True)
        except IOError:
            print("cannot find .env file")
            return

        # Load the .env file
        load_dotenv(dotenv_path, verbose=args.verbose, override=args.override)


def load_ipython_extension(ipython):
    """Register the %dotenv magic."""
    ipython.register_magics(IPythonDotEnv)
