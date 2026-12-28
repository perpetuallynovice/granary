"""The one-time load of the starting category list and merchant rules.

How it fits the app: the category list and the rules are edited in the app
(the Categories and Rules pages). This module fills them the FIRST time from
two plain CSV files kept in the git-ignored `data/` folder (they name real
merchants, so they are never committed):

- `data/categories.csv` with the columns `parent,category,meaning`
- `data/merchant_policies.csv` with the columns `pattern,category,review,note`
  (`review` is `yes` or `no`)

Run it from the repository root, with the virtual environment active:

    python -m finance.category_load

It is safe to run twice. The FIRST load (the category list is empty) also
removes the old spending rules, but keeps old `transfer` rules and old income
rules, and adds the income categories in use under the `Income` group. Later
runs only ADD what is missing, so edits made in the app are never undone.

Beginner concepts used below:

- A *CSV file* is plain text with one row per line and the columns separated
  by commas. `csv.DictReader` reads each row as a dict keyed by the header.
- A *write transaction* groups database changes so they all happen or none do.
"""

import argparse
import contextlib
import csv
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from finance import categories, category_jobs, db, group_colors, migrations, rules
from finance.records import TRANSFER_CATEGORY, UNCATEGORIZED_CATEGORY

DEFAULT_DATABASE_PATH = Path("data/finance.db")
DEFAULT_CATEGORIES_PATH = Path("data/categories.csv")
DEFAULT_RULES_PATH = Path("data/merchant_policies.csv")

CATEGORIES_HEADER = ["parent", "category", "meaning"]
RULES_HEADER = ["pattern", "category", "review", "note"]
YES_TEXT = "yes"
NO_TEXT = "no"

# The first data line of a CSV file is line 2 (line 1 is the header).
FIRST_DATA_LINE = 2

_INCOME_CATEGORIES_SQL = (
    "SELECT DISTINCT category FROM v_effective_transactions"
    " WHERE money_in_kind = 'income'"
)
_INSERT_CATEGORY_SQL = (
    "INSERT INTO categories (name, group_name, meaning) VALUES (?, ?, ?)"
)
_INSERT_RULE_SQL = (
    "INSERT INTO rules (pattern, category, account_id, place_id, needs_review,"
    " note) VALUES (?, ?, NULL, NULL, ?, ?)"
)


class LoadError(ValueError):
    """A starting file is missing or wrong. Nothing was changed."""


@dataclass(frozen=True)
class CategoryLine:
    """One line of the categories file.

    Attributes:
        line: The line number in the file (for messages).
        group_name: The `parent` column.
        name: The `category` column.
        meaning: The `meaning` column (empty text becomes None).
    """

    line: int
    group_name: str
    name: str
    meaning: str | None


@dataclass(frozen=True)
class RuleLine:
    """One line of the merchant rules file.

    Attributes:
        line: The line number in the file (for messages).
        pattern: The text to find.
        category: The category to give.
        review: The `review` column exactly as written.
        note: The `note` column (empty text becomes None).
    """

    line: int
    pattern: str
    category: str
    review: str
    note: str | None


@dataclass(frozen=True)
class LoadSummary:
    """What a load did.

    Attributes:
        first_load: True if the category list was empty before the load.
        categories_added: Categories from the file added to the list.
        income_categories_added: Income categories in use added under Income.
        rules_added: Merchant rules added.
        old_rules_removed: Old spending rules deleted (first load only).
        old_rules_kept: Old `transfer` and income rules kept (first load only).
        refused: One message per refused rule line, naming the file and line.
    """

    first_load: bool
    categories_added: int
    income_categories_added: int
    rules_added: int
    old_rules_removed: int
    old_rules_kept: int
    refused: list[str]


def _read_rows(path: Path, header: list[str]) -> list[dict[str, str]]:
    """Read a CSV file and check its header.

    Args:
        path: The file to read.
        header: The column names the first line must hold, in order.

    Returns:
        One dict per data line, keyed by the header.

    Raises:
        LoadError: If the file is missing or its header is wrong.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise LoadError(f"Could not read {path}: {error.strerror}.") from error
    reader = csv.DictReader(text.splitlines())
    if reader.fieldnames != header:
        found = ",".join(reader.fieldnames or [])
        raise LoadError(
            f"{path}: the header must be {','.join(header)} (found: {found or 'none'})."
        )
    return [
        {key: (value or "").strip() for key, value in row.items()} for row in reader
    ]


def _read_categories_file(path: Path) -> list[CategoryLine]:
    """Read the categories file.

    Args:
        path: The `categories.csv` file.

    Returns:
        One `CategoryLine` per data line.

    Raises:
        LoadError: If the file is missing or its header is wrong.
    """
    lines = []
    for index, row in enumerate(_read_rows(path, CATEGORIES_HEADER)):
        lines.append(
            CategoryLine(
                line=index + FIRST_DATA_LINE,
                group_name=row["parent"],
                name=row["category"],
                meaning=row["meaning"] or None,
            )
        )
    return lines


def _read_rules_file(path: Path) -> list[RuleLine]:
    """Read the merchant rules file.

    Args:
        path: The `merchant_policies.csv` file.

    Returns:
        One `RuleLine` per data line.

    Raises:
        LoadError: If the file is missing or its header is wrong.
    """
    lines = []
    for index, row in enumerate(_read_rows(path, RULES_HEADER)):
        lines.append(
            RuleLine(
                line=index + FIRST_DATA_LINE,
                pattern=row["pattern"],
                category=row["category"],
                review=row["review"],
                note=row["note"] or None,
            )
        )
    return lines


def _income_categories_in_use(
    connection: sqlite3.Connection, names_in_file: set[str]
) -> list[str]:
    """Find the income categories rows already use that the file does not list.

    Args:
        connection: An open connection from `db.connect()`.
        names_in_file: The lowercase category names the file adds.

    Returns:
        The income category names (not `transfer`, not `uncategorized`, not in
        the file), sorted.
    """
    skipped = {TRANSFER_CATEGORY, UNCATEGORIZED_CATEGORY, *names_in_file}
    found = []
    for row in connection.execute(_INCOME_CATEGORIES_SQL).fetchall():
        name = row["category"]
        if name.lower() not in skipped:
            found.append(name)
    return sorted(found)


def _add_income_categories(connection: sqlite3.Connection, names: list[str]) -> int:
    """Add income categories under the `Income` group.

    Args:
        connection: An open connection, inside a write transaction.
        names: The income category names to add (skipping any already listed).

    Returns:
        How many were added.
    """
    added = 0
    for name in names:
        if categories.is_listed(connection, name):
            continue
        connection.execute(_INSERT_CATEGORY_SQL, (name, categories.INCOME_GROUP, None))
        added += 1
    return added


def _remove_old_spending_rules(
    connection: sqlite3.Connection, income_names: list[str]
) -> tuple[int, int]:
    """Delete the old rules, except `transfer` and income ones.

    Args:
        connection: An open connection, inside a write transaction.
        income_names: The income categories in use (their rules are kept).

    Returns:
        `(removed, kept)` counts of old rules.
    """
    kept_categories = {TRANSFER_CATEGORY, *income_names}
    removed = 0
    kept = 0
    for row in connection.execute("SELECT rule_id, category FROM rules").fetchall():
        if row["category"] in kept_categories:
            kept += 1
            continue
        connection.execute("DELETE FROM rules WHERE rule_id = ?", (row["rule_id"],))
        removed += 1
    return removed, kept


def _add_missing_categories(
    connection: sqlite3.Connection, lines: list[CategoryLine]
) -> int:
    """Add each category from the file that is not in the list yet.

    A category already listed keeps its group and meaning, as edited in the
    app.

    Args:
        connection: An open connection, inside a write transaction.
        lines: The categories file's lines.

    Returns:
        How many were added.
    """
    added = 0
    listed = {name.lower() for name in categories.category_names(connection)}
    for line in lines:
        if line.name.lower() in listed:
            continue
        connection.execute(
            _INSERT_CATEGORY_SQL, (line.name, line.group_name, line.meaning)
        )
        listed.add(line.name.lower())
        added += 1
    return added


def _line_problem(
    connection: sqlite3.Connection, line: RuleLine, file_name: str
) -> str | None:
    """Check one rule line the way the Rules page would.

    Args:
        connection: An open connection from `db.connect()`.
        line: The rule line.
        file_name: The file's name, for the message.

    Returns:
        A message naming the file and line, or None if the line is fine.
    """
    if line.review.lower() not in (YES_TEXT, NO_TEXT):
        return f"{file_name} line {line.line}: review must be yes or no."
    problems = rules.find_rule_problems(connection, line.pattern, line.category, None)
    if problems:
        return f"{file_name} line {line.line}: {problems[0]}"
    return None


def _add_missing_rules(
    connection: sqlite3.Connection, lines: list[RuleLine], file_name: str
) -> tuple[int, list[str]]:
    """Add each merchant rule that is not already a general rule.

    Existing rules are never changed, so edits made in the app are kept. A
    line that fails the Rules page's checks is refused and the rest still load.

    Args:
        connection: An open connection, inside a write transaction.
        lines: The rules file's lines.
        file_name: The file's name, for refusal messages.

    Returns:
        `(added, refused)`: how many rules were added and one message per
        refused line.
    """
    added = 0
    refused = []
    for line in lines:
        if rules.general_rule_exists(connection, line.pattern):
            continue
        problem = _line_problem(connection, line, file_name)
        if problem is not None:
            refused.append(problem)
            continue
        needs_review = int(line.review.lower() == YES_TEXT)
        connection.execute(
            _INSERT_RULE_SQL, (line.pattern, line.category, needs_review, line.note)
        )
        added += 1
    return added, refused


def load_starting_data(
    connection: sqlite3.Connection, categories_path: Path, rules_path: Path
) -> LoadSummary:
    """Load the starting category list and merchant rules.

    Both files are read and checked first, so a bad file changes nothing. The
    changes then run in one write transaction, and the category jobs (monthly charges
    and shop memory) run afterwards.

    Args:
        connection: An open connection from `db.connect()`.
        categories_path: The `categories.csv` file.
        rules_path: The `merchant_policies.csv` file.

    Returns:
        What was added, removed, kept, and refused.

    Raises:
        LoadError: If a file is missing or has the wrong header.
    """
    category_lines = _read_categories_file(categories_path)
    rule_lines = _read_rules_file(rules_path)
    first_load = not categories.category_names(connection)

    income_added = 0
    removed = 0
    kept = 0
    with db.write_transaction(connection):
        if first_load:
            names_in_file = {line.name.lower() for line in category_lines}
            income_names = _income_categories_in_use(connection, names_in_file)
            income_added = _add_income_categories(connection, income_names)
            removed, kept = _remove_old_spending_rules(connection, income_names)
        categories_added = _add_missing_categories(connection, category_lines)
        group_colors.give_missing_numbers(connection)
        rules_added, refused = _add_missing_rules(
            connection, rule_lines, rules_path.name
        )

    # New rules and categories change which rows are still undecided, and which
    # shops have a category to remember.
    category_jobs.run_jobs(connection)
    return LoadSummary(
        first_load=first_load,
        categories_added=categories_added,
        income_categories_added=income_added,
        rules_added=rules_added,
        old_rules_removed=removed,
        old_rules_kept=kept,
        refused=refused,
    )


def _print_summary(summary: LoadSummary) -> None:
    """Print what the load did, in plain words.

    Args:
        summary: The result of `load_starting_data`.
    """
    kind = "First load" if summary.first_load else "Repeat load (nothing replaced)"
    print(kind)
    print(f"Categories added: {summary.categories_added}")
    print(f"Income categories added under Income: {summary.income_categories_added}")
    print(f"Rules added: {summary.rules_added}")
    print(f"Old rules removed: {summary.old_rules_removed}")
    print(f"Old transfer and income rules kept: {summary.old_rules_kept}")
    print(f"Rules refused: {len(summary.refused)}")
    for message in summary.refused:
        print(f"  {message}")


def main(argv: list[str] | None = None) -> int:
    """Run the command line: load the starting files into a database.

    Args:
        argv: The arguments (without the program name); None uses the real
            command line.

    Returns:
        0 on success; 1 if a file is missing or wrong, or an older version of the app
        made the database (nothing changed).
    """
    parser = argparse.ArgumentParser(
        description="Load the starting category list and merchant rules."
    )
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument(
        "categories", nargs="?", type=Path, default=DEFAULT_CATEGORIES_PATH
    )
    parser.add_argument("rules", nargs="?", type=Path, default=DEFAULT_RULES_PATH)
    arguments = parser.parse_args(argv)

    try:
        connection = db.open_or_create(arguments.database)
        # `closing` closes the connection at the end, also after an error.
        with contextlib.closing(connection):
            summary = load_starting_data(
                connection, arguments.categories, arguments.rules
            )
    except (LoadError, migrations.OldDatabaseError) as error:
        print(error, file=sys.stderr)
        return 1
    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
