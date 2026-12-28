"""The MCP server: four tools that let Claude suggest categories.

How it fits the app: the Claude app starts `python -m mcp_server` (see
`SETUP.md`) and calls these tools. Each tool does the same three things: open
the database, call ONE function in `finance/claude_suggestions.py`, and turn the
answer (a frozen dataclass) into a plain dict. There is no SQL and no money
logic here; what may be shown and what may be saved is decided in `finance/`.

Beginner concepts used below:

- *stdio*: the Claude app and this program talk through a pipe: Claude's
  messages arrive on this program's *standard input* and its answers leave on
  its *standard output*. So standard output is the conversation itself, and
  this file must NEVER print to it (even one stray `print` would corrupt the
  conversation). Messages for a person go to *standard error* instead, a
  separate pipe the Claude app writes to its own log file.
- A *tool* is a function the Claude app may call. The docstring of each tool
  below is the description Claude reads, so it is written for Claude.
- A *decorator* (`@server.tool()`) registers the function right below it.

The server never creates or migrates the database (the finance app does that
when it starts), never opens a network connection, and its only write is a
Claude suggestion.
"""

import argparse
import asyncio
import dataclasses
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from finance import claude_suggestions, db, migrations
from finance.app_name import MCP_SERVER_NAME
from finance.claude_suggestions import ClaudeSuggestionError
from mcp_server.instructions import INSTRUCTIONS

# The database lives in the project folder: this file is `<project>/mcp_server/
# server.py`, so two folders up is the project. Working it out from the file
# (not from the current folder) matters because the Claude app starts the
# server from a folder nobody knows.
PROJECT_FOLDER = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_PATH = PROJECT_FOLDER / "data" / "finance.db"

MISSING_DATABASE_MESSAGE = (
    "The finance database was not found at {path}. "
    "Open the finance app once so it can create it, then restart Claude."
)

EXIT_OK = 0
EXIT_PROBLEM = 1


# --- Talking to the person (standard error only) --------------------------------


def say(message: str) -> None:
    """Write a line for a person to standard error, never standard output.

    Args:
        message: The text to show.
    """
    sys.stderr.write(message + "\n")


# --- The four replies (one finance call each) ------------------------------------


def _call_finance(
    database_path: Path,
    function: Callable[..., Any],
    *arguments: Any,
) -> dict[str, Any]:
    """Open the database, call one finance function, and return plain data.

    A fresh connection is used for every call and closed afterwards, so a
    suggestion saved a moment ago is seen by the next call and the finance app
    can read the same database at the same time (WAL mode allows that).

    Args:
        database_path: The finance database file.
        function: A function from `finance/claude_suggestions.py` that takes
            a connection first.
        *arguments: The rest of its arguments.

    Returns:
        The function's dataclass turned into a dict of plain values.

    Raises:
        ToolError: With the finance message when the request is refused, so
            Claude sees a failed tool call that says what to do instead.
    """
    connection = db.connect(database_path)
    try:
        result = function(connection, *arguments)
    except ClaudeSuggestionError as refusal:
        raise ToolError(str(refusal)) from refusal
    finally:
        connection.close()
    return dataclasses.asdict(result)


def waiting_rows_reply(
    database_path: Path, page: int = 1, only_new: bool = True
) -> dict[str, Any]:
    """Build the reply of the `list_waiting_rows` tool."""
    return _call_finance(
        database_path, claude_suggestions.list_waiting_rows, page, only_new
    )


def row_context_reply(database_path: Path, row_id: str) -> dict[str, Any]:
    """Build the reply of the `get_row_context` tool."""
    return _call_finance(database_path, claude_suggestions.get_row_context, row_id)


def categories_reply(database_path: Path) -> dict[str, Any]:
    """Build the reply of the `list_categories` tool."""
    return _call_finance(database_path, claude_suggestions.list_category_entries)


def save_reply(
    database_path: Path,
    row_id: str,
    category: str,
    note: str,
    knows_merchant: bool,
    deciding_clue: str,
    how_decided: str,
) -> dict[str, Any]:
    """Build the reply of the `save_suggestion` tool."""
    return _call_finance(
        database_path,
        claude_suggestions.save_claude_suggestion,
        row_id,
        category,
        note,
        knows_merchant,
        deciding_clue,
        how_decided,
    )


# --- The server ------------------------------------------------------------------


def build_server(database_path: Path) -> MCPServer:
    """Build the MCP server with its four tools (it is not started here).

    Tests build one on a temporary database; `main` builds one and runs it.

    Args:
        database_path: The finance database file the tools read and write.

    Returns:
        The server, with `INSTRUCTIONS` for Claude and the tools registered.
    """
    # log_level WARNING keeps the library from logging every request. Nothing
    # in this server ever logs row data.
    server = MCPServer(MCP_SERVER_NAME, instructions=INSTRUCTIONS, log_level="WARNING")

    @server.tool()
    def list_waiting_rows(page: int = 1, only_new: bool = True) -> dict[str, Any]:
        """List the transactions still waiting for a category.

        Returns up to 40 rows per page, newest first, each with: row_id,
        description, amount (negative is money out), currency, country, notes
        (the household's own note), place_name and date. With only_new=true
        (the default) rows you already suggested for are left out, so after
        saving a page ask for page 1 again until the list is empty. Use
        only_new=false to see every waiting row.
        """
        return waiting_rows_reply(database_path, page, only_new)

    @server.tool()
    def get_row_context(row_id: str) -> dict[str, Any]:
        """Show already-categorized rows that help you judge one row.

        Returns three small groups, each row with its category: same_merchant
        (the 10 most recent rows from the same merchant), same_day (up to 20
        rows on the same date, largest first) and same_place (up to 20 rows at
        the same place within 7 days, nearest first; empty when the row has no
        place). Use it when the merchant's name alone is unclear.
        """
        return row_context_reply(database_path, row_id)

    @server.tool()
    def list_categories() -> dict[str, Any]:
        """List every category you may choose, with its group and meaning.

        Call this first. Use only these names when you save a suggestion.
        """
        return categories_reply(database_path)

    @server.tool()
    def save_suggestion(
        row_id: str,
        category: str,
        note: str,
        knows_merchant: bool,
        deciding_clue: str,
        how_decided: str,
    ) -> dict[str, Any]:
        """Save your suggested category for one waiting row.

        row_id comes from list_waiting_rows. category must be a name from
        list_categories. note is a few words on what the business is (at most
        200 characters). knows_merchant is true only if you recognise the
        merchant. deciding_clue is the ONE clue that decided: "name" (the
        merchant's name), "note" (the household's own note on the row), "place"
        (the place and date), or "surrounding_rows" (other rows that day or at
        that place). how_decided is one or two short sentences for the household,
        in plain words: what you found or did not find, or what you compared the
        row with (at most 300 characters). Never write an amount, an account or a
        person in note or how_decided. The suggestion is shown to the household,
        who decide; it never changes a choice they made by hand. Saving again for
        the same row replaces your earlier suggestion.
        """
        return save_reply(
            database_path,
            row_id,
            category,
            note,
            knows_merchant,
            deciding_clue,
            how_decided,
        )

    return server


# --- Starting up -----------------------------------------------------------------


def _database_problem(database_path: Path) -> str | None:
    """Check the database is there and up to date, without changing it.

    Args:
        database_path: The finance database file.

    Returns:
        A message for a person, or None when all is well. The server never
        creates the file and never changes its layout.
    """
    try:
        is_there = db.check_layout(database_path, migrations.LATEST_LAYOUT)
    except migrations.OldDatabaseError as refusal:
        return str(refusal)
    return None if is_there else MISSING_DATABASE_MESSAGE.format(path=database_path)


def _describe_setup(server: MCPServer, database_path: Path) -> None:
    """Write a short self-check to standard error (for `--check`).

    Shows the tool names, the first page of waiting rows (just the count and one
    example) and the number of categories. Nothing is sent anywhere.

    Args:
        server: The built server.
        database_path: The finance database file.
    """
    tools = asyncio.run(server.list_tools())
    say("Tools: " + ", ".join(tool.name for tool in tools))
    page = waiting_rows_reply(database_path)
    say(f"Waiting rows: {page['total_waiting']} ({len(page['rows'])} on page 1)")
    if page["rows"]:
        say(f"Example row: {page['rows'][0]}")
    say(f"Categories: {len(categories_reply(database_path)['categories'])}")


def _read_arguments(argv: list[str] | None) -> argparse.Namespace:
    """Read the command line.

    Args:
        argv: The arguments (None means the real command line).

    Returns:
        The parsed arguments: `database` and `check`.
    """
    parser = argparse.ArgumentParser(
        prog="python -m mcp_server",
        description="Local MCP server that lets the Claude app suggest categories.",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DATABASE_PATH,
        help="the finance database (default: data/finance.db in the project)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="check the setup from a terminal and exit (nothing is sent anywhere)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Start the server (or check the setup) and return an exit code.

    Args:
        argv: Command-line arguments; None uses the real ones.

    Returns:
        0 when all is well, 1 when the database is missing or out of date.
    """
    arguments = _read_arguments(argv)
    problem = _database_problem(arguments.database)
    if problem is not None:
        say(problem)
        return EXIT_PROBLEM

    server = build_server(arguments.database)
    if arguments.check:
        _describe_setup(server, arguments.database)
        return EXIT_OK

    # Talk to the Claude app over stdio until it closes the pipe.
    server.run("stdio")
    return EXIT_OK
