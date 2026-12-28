"""Describe a database's layout as plain data, so that two layouts can be compared.

A *layout* is everything in a database that is not the user's rows: the tables with
their columns and rules, the indexes, triggers and views, and the few rows a new
database starts with. `layout_31.json` holds the description of layout 31 as the app
made it when it still ran 31 upgrade steps one after the other. It is never written
again.

What is compared, and what is not:

- SQLite itself is asked about columns, links between tables and indexes.
- What it cannot be asked about (the `CHECK` rules, triggers and views) is taken from
  the stored SQL text, as a row of words. So comments, line breaks and where a rule
  stands inside its table make no difference; every other letter does.
- The order of the triggers and of the indexes of a table counts too. SQLite runs the
  newest trigger first, and between two equally good indexes it may take the newest.
"""

import re
import sqlite3
from pathlib import Path

LAYOUT_FILE = Path(__file__).parent / "layout_31.json"

# One word of SQL: a comment, a text in quotes, a name or number, or a sign. The order
# matters: a comment sign inside quotes belongs to the text.
_WORD = re.compile(
    r"""
    (?P<comment> --[^\n]* | /\*.*?\*/ )
    | (?P<text> '(?:[^']|'')*' )
    | (?P<quoted> "[^"]*" )
    | (?P<word> \w+ )
    | (?P<sign> <> | <= | >= | != | == | \|\| | [^\s\w] )
    """,
    re.VERBOSE | re.DOTALL,
)

# Words that change how a table works and that no question to SQLite brings up.
_TELLING_WORDS = (
    "AUTOINCREMENT",
    "COLLATE",
    "CONFLICT",
    "DEFERRABLE",
    "DEFERRED",
    "GENERATED",
    "MATCH",
)


def sql_words(sql: str) -> list[str]:
    """Split SQL into its words, without comments and spacing.

    Args:
        sql: Any SQL text.

    Returns:
        The words and signs in their order. `"rules"` and `rules` are the same name.
    """
    words = []
    for found in _WORD.finditer(sql):
        if found.lastgroup == "comment":
            continue
        word = found.group()
        words.append(word.strip('"') if found.lastgroup == "quoted" else word)
    return words


def _check_rules(sql: str) -> list[str]:
    """Find every `CHECK` rule in the text of a `CREATE TABLE`, with its name.

    Args:
        sql: The text.

    Returns:
        Each rule as `name: words`, sorted. It does not matter whether a rule stands
        behind its column or at the end of the table.
    """
    words = sql_words(sql)
    rules = []
    for place, word in enumerate(words):
        if word.upper() != "CHECK":
            continue
        has_name = words[place - 2].upper() == "CONSTRAINT"
        name = words[place - 1] if has_name else "(no name)"
        rules.append(f"{name}: {' '.join(_inside_brackets(words, place + 1))}")
    return sorted(rules)


def _inside_brackets(words: list[str], start: int) -> list[str]:
    """Give the words from an opening bracket to the one that closes it."""
    depth = 0
    for place in range(start, len(words)):
        depth += {"(": 1, ")": -1}.get(words[place], 0)
        if depth == 0:
            return words[start : place + 1]
    raise ValueError("a bracket is never closed")


def _rows(connection: sqlite3.Connection, sql: str, *values: object) -> list[tuple]:
    """Run a query and give its rows as plain tuples."""
    return [tuple(row) for row in connection.execute(sql, values)]


def _columns(connection: sqlite3.Connection, table: str) -> list[dict]:
    """Describe the columns of a table, in their order."""
    names = ("name", "type", "not null", "default", "place in key", "hidden")
    rows = _rows(
        connection,
        'SELECT name, type, "notnull", dflt_value, pk, hidden'
        " FROM pragma_table_xinfo(?) ORDER BY cid",
        table,
    )
    return [dict(zip(names, row, strict=True)) for row in rows]


def _links(connection: sqlite3.Connection, table: str) -> list[str]:
    """Describe the foreign keys of a table: which column points where."""
    rows = _rows(
        connection,
        'SELECT "from", "table", "to", seq, on_update, on_delete, "match"'
        " FROM pragma_foreign_key_list(?)",
        table,
    )
    return sorted(" ".join(str(part) for part in row) for row in rows)


def _indexes(connection: sqlite3.Connection, table: str) -> list[dict]:
    """Describe the indexes of a table, in the order SQLite looks at them."""
    found = []
    for name, is_unique, origin, is_partial in _rows(
        connection,
        'SELECT name, "unique", origin, partial FROM pragma_index_list(?) ORDER BY seq',
        table,
    ):
        columns = _rows(
            connection,
            'SELECT name, "desc", coll, "key" FROM pragma_index_xinfo(?)'
            " ORDER BY seqno",
            name,
        )
        # An index SQLite made by itself has no text, or is not listed at all.
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = ? AND sql IS NOT NULL", (name,)
        ).fetchone()
        found.append(
            {
                # SQLite numbers those it makes by itself; the number says nothing.
                "name": "(by itself)" if origin != "c" else name,
                "unique": is_unique,
                "made by": origin,
                "partial": is_partial,
                "columns": [list(column) for column in columns],
                "words": " ".join(sql_words(sql[0])) if sql else "",
            }
        )
    return found


def _table(connection: sqlite3.Connection, name: str, sql: str) -> dict:
    """Describe one table."""
    without_row_number, is_strict = _rows(
        connection, "SELECT wr, strict FROM pragma_table_list(?)", name
    )[0]
    words = {word.upper() for word in sql_words(sql)}
    return {
        "columns": _columns(connection, name),
        "links": _links(connection, name),
        "rules": _check_rules(sql),
        "indexes": _indexes(connection, name),
        "triggers": [
            trigger
            for (trigger,) in _rows(
                connection,
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                " AND tbl_name = ? ORDER BY rowid",
                name,
            )
        ],
        "options": {"strict": is_strict, "without row number": without_row_number},
        "telling words": sorted(words & set(_TELLING_WORDS)),
    }


def describe(connection: sqlite3.Connection) -> dict:
    """Describe a whole layout.

    Args:
        connection: The database. Its rows are described too, so give an empty one.

    Returns:
        Plain data that can be written as JSON.
    """
    found: dict = {
        "number": connection.execute("PRAGMA user_version").fetchone()[0],
        "tables": {},
        "triggers": {},
        "views": {},
        "starting rows": {},
    }
    entries = _rows(
        connection,
        "SELECT type, name, sql FROM sqlite_master"
        " WHERE type <> 'index' AND name NOT LIKE 'sqlite_%' ORDER BY name",
    )
    for kind, name, sql in entries:
        if kind != "table":
            found[f"{kind}s"][name] = " ".join(sql_words(sql))
            continue
        found["tables"][name] = _table(connection, name, sql)
        # A table's name cannot be a `?`. This one comes from the database itself.
        rows = _rows(connection, f'SELECT * FROM "{name}"')
        if rows:
            found["starting rows"][name] = sorted((list(row) for row in rows), key=str)
    return found


def differences(before: object, after: object, where: str = "layout") -> list[str]:
    """Compare two descriptions.

    Args:
        before: From `describe`, or a part of it.
        after: The other one.
        where: Where in the description this part stands.

    Returns:
        One line for each difference; empty when the layouts are the same.
    """
    if isinstance(before, dict) and isinstance(after, dict):
        found = []
        for key in sorted(set(before) | set(after)):
            place = f"{where} > {key}"
            if key not in after:
                found.append(f"{place}: is missing")
            elif key not in before:
                found.append(f"{place}: is new")
            else:
                found += differences(before[key], after[key], place)
        return found
    return [] if before == after else [f"{where}: {before!r} is now {after!r}"]
