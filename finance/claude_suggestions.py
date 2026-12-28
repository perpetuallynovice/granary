"""The logic behind the local MCP server: what Claude may see and save.

How it fits the app: the user can open the Claude app and ask it to categorize the
rows waiting on the Review page. The Claude app talks to a small program in
`mcp_server/` that offers four "tools" (listing waiting rows, showing context
for one row, listing categories, saving a suggestion). That program holds no
SQL and no money logic: every tool opens a database connection, calls ONE
function from this module, and turns the result into plain text and numbers.
All the real work is here, so it can be tested without Claude.

Beginner concepts used below:

- *MCP* (Model Context Protocol) is a standard way for the Claude app to call
  functions in a program on your own computer. An *MCP server* is that
  program, and a *tool* is one function it offers. The Claude app starts the
  server itself, only while the user is using it, and talks to it over *stdio*
  (the program's standard input and output), never over the network.
- Whatever a tool returns is sent to Anthropic as part of the conversation, so
  the constitution (PRIVACY) allows only these fields: description, amount,
  currency, country, notes, place name and date, plus a row id Claude needs to
  save a suggestion. Never account names, people, balances or investments.
  That is why every reply is a *frozen dataclass* (a small record whose fields
  cannot be changed after it is made) whose fields ARE the allowed fields:
  nothing else can leave by accident.
- A row is *settled by Claude* when Claude says it knows the merchant and
  nothing above it (a hand choice, a transfer, a rule, shop memory) decided the
  row. The view `v_effective_transactions` (`views.sql`) works that out on every
  read; this module never stores it.
- *Context* for an unclear row comes from three limited groups of rows that
  are already categorized: the same merchant, the same day, and the same place
  (within a week). They are limited in size so no long history is sent.

Claude may write only one thing: a row in `category_suggestions` with the
source `claude`. It never writes `overrides`, `transactions`, rules or
categories. Amounts leave as text made from whole cents (`money.format_cents`),
never as a float and never converted.
"""

import datetime
import re
import sqlite3
from dataclasses import dataclass

from finance import categories, db, money, queries, records, recurring
from finance.records import format_row_id

# --- Constants ----------------------------------------------------------------

# How many waiting rows one page of `list_waiting_rows` holds. Small enough
# that a reply stays short, big enough that a session needs few calls.
WAITING_PAGE_SIZE = 40

# How many already-categorized rows each context group returns at most.
SAME_MERCHANT_LIMIT = 10
SAME_DAY_LIMIT = 20
SAME_PLACE_LIMIT = 20

# "Same place" only looks this many days either side of the row, so a home
# city that holds years of rows never sends years of history.
SAME_PLACE_WINDOW_DAYS = 7

# The longest note Claude may save (the database enforces the same limit).
NOTE_MAX_CHARACTERS = 200
# And the longest text on how it decided (the database checks it too).
HOW_DECIDED_MAX_CHARACTERS = 300

# What gives an amount away in a text: a currency sign, a number with two decimals
# (`12.50`, `12,50`), or a number beside a currency's name. It may also catch a date
# such as "12.05"; then Claude is asked to word it differently, which does no harm.
# A *regular expression* is a pattern for text: `\d` is a digit, `|` means "or", and
# `\b` is the edge of a word. `(?i:...)` ignores capitals, which the short codes must
# not do: "TRY" is the Turkish lira, but "try" is an ordinary word.
_CURRENCY_NAME = (
    r"(?:NOK|SEK|DKK|ISK|PLN|CZK|HUF|TRY|JPY|CAD|AUD|NZD"
    r"|(?i:eur|usd|chf|gbp|euros?|dollars?|cents?|pounds?|pence|francs?|franken"
    r"|kr|kroner|kronor|yen))"
)
_AMOUNT_PATTERN = re.compile(
    r"[€$£¥]"
    r"|\d[.,]\d{2}(?!\d)"
    rf"|\d\s*{_CURRENCY_NAME}\b"
    rf"|\b{_CURRENCY_NAME}\s*\d"
)

# The `source` text of a Claude row in `category_suggestions`. It must match
# `views.sql` and `schema.sql` (a test checks it).
CLAUDE_SOURCE = "claude"

# The clue that decided a suggestion, as stored. They must match `schema.sql`
# and `views.sql`.
DECIDING_CLUES = ("name", "note", "place", "surrounding_rows")

# How each clue reads on the Review page.
CLUE_LABELS = {
    "name": "the name",
    "note": "my note",
    "place": "the place",
    "surrounding_rows": "surrounding rows",
}


class ClaudeSuggestionError(ValueError):
    """Claude's request was refused and nothing was changed.

    The message is written for Claude to read (it appears as a failed tool
    call), so it explains what to do instead. It never holds an account name,
    a person or an amount.
    """


# --- What may leave (frozen dataclasses) ---------------------------------------


@dataclass(frozen=True)
class WaitingRow:
    """One row waiting for review, with exactly the allowed fields.

    Attributes:
        row_id: An opaque id such as `812` (a whole row) or `812-31` (a piece).
        description: The bank's description.
        amount: Text such as `-14.50` (money out is negative), in the row's own
            currency.
        currency: The currency code, such as `NZD`.
        country: The row's place's country (or the place itself when it has no
            parent), or empty text.
        notes: the user's note on the row, or empty text.
        place_name: The row's place, or empty text.
        date: The row's date as `YYYY-MM-DD`.
    """

    row_id: str
    description: str
    amount: str
    currency: str
    country: str
    notes: str
    place_name: str
    date: str


@dataclass(frozen=True)
class ContextRow(WaitingRow):
    """An already-categorized row shown as context: a `WaitingRow` plus category.

    It "inherits" from `WaitingRow`: it has every field listed there (in the
    same order), and adds one more at the end.

    Attributes:
        category: The category the row already has.
    """

    category: str


@dataclass(frozen=True)
class RowContext:
    """The three context groups for one row.

    Attributes:
        row_id: The id that was asked about.
        same_merchant: Categorized rows from the same merchant, newest first.
        same_day: Categorized rows on the same date, largest amount first.
        same_place: Categorized rows at the same place within a week, nearest
            date first.
    """

    row_id: str
    same_merchant: tuple[ContextRow, ...]
    same_day: tuple[ContextRow, ...]
    same_place: tuple[ContextRow, ...]


@dataclass(frozen=True)
class WaitingPage:
    """One page of waiting rows.

    Attributes:
        total_waiting: How many rows wait in all.
        total_listed: How many of them this listing covers (fewer than
            `total_waiting` when rows that already have a Claude suggestion are
            left out).
        page: The page number that was asked for.
        page_count: How many pages there are (at least 1).
        rows: The rows on this page.
        message: Empty unless nothing is listed, when it says why.
    """

    total_waiting: int
    total_listed: int
    page: int
    page_count: int
    rows: tuple[WaitingRow, ...]
    message: str


@dataclass(frozen=True)
class CategoryEntry:
    """One category Claude may choose.

    Attributes:
        name: The category name.
        group: The group it belongs to.
        meaning: What the category means, or empty text.
    """

    name: str
    group: str
    meaning: str


@dataclass(frozen=True)
class CategoryList:
    """The reply to "list the categories" (a tool's reply is one object).

    Attributes:
        categories: Every category Claude may choose, by group then name.
    """

    categories: tuple[CategoryEntry, ...]


@dataclass(frozen=True)
class SavedSuggestion:
    """The reply to a save.

    Attributes:
        row_id: The row the suggestion was saved for.
        category: The saved category.
        settled: True when the row now counts under Claude's category and
            leaves the Waiting list (read back from the view after saving).
        message: A short confirmation.
    """

    row_id: str
    category: str
    settled: bool
    message: str


# --- Row ids -------------------------------------------------------------------


def parse_row_id(row_id: str) -> tuple[int, int | None]:
    """Read a row id Claude sent back (see `records.parse_row_id`).

    Args:
        row_id: Text such as `123` or `123-45`.

    Returns:
        `(transaction_id, split_id)`; the second is None for a whole row.

    Raises:
        ClaudeSuggestionError: If the text is not a row id, worded for Claude.
    """
    try:
        return records.parse_row_id(row_id)
    except ValueError:
        message = f"'{row_id}' is not a row id from the list."
        raise ClaudeSuggestionError(message) from None


# --- Reading rows (the fields query) -------------------------------------------

# The ONE place rows are read for Claude. It names every column it wants, never
# `SELECT *`, and it never asks for an account, an owner, `paid_by`,
# `funded_by` or `for_whom`: what is not selected cannot leak. The row's place
# is joined twice: `p` is the place itself and `parent` is the place above it
# (a country above a city), which gives the `country` field.
_FIELDS_SQL = (
    "SELECT v.transaction_id, v.split_id, v.piece_number, v.txn_date,"
    " v.description, v.amount_cents, v.currency, v.notes, v.place_id,"
    " v.place_name, parent.name AS parent_place_name, v.category,"
    " v.needs_review, v.category_source, v.claude_category"
    " FROM v_effective_transactions AS v"
    " LEFT JOIN places AS p ON p.place_id = v.place_id"
    " LEFT JOIN places AS parent ON parent.place_id = p.parent_id"
)

# The same order the Review page uses, so Claude sees rows as the user does.
_ORDER_SQL = queries.REVIEW_ORDER_SQL

_WAITING_ROWS_SQL = _FIELDS_SQL + " WHERE v.needs_review = 1" + _ORDER_SQL

# Rows that already have a category the user (or a rule, or Claude) settled. A row
# whose category is `transfer` or `uncategorized` tells Claude nothing.
_CATEGORIZED_ROWS_SQL = (
    _FIELDS_SQL + " WHERE v.needs_review = 0 AND v.category NOT IN (?, ?)" + _ORDER_SQL
)

# `IS ?` (not `= ?`) so that a missing piece id (NULL) matches a whole row.
_ONE_ROW_SQL = (
    _FIELDS_SQL + " WHERE v.transaction_id = ? AND v.split_id IS ?" + _ORDER_SQL
)


def _country_of(row: sqlite3.Row) -> str:
    """Work out the `country` field of a row.

    Args:
        row: A row from the fields query.

    Returns:
        The parent place's name when the row's place sits under another place,
        else the place's own name, else empty text.
    """
    if row["parent_place_name"] is not None:
        return row["parent_place_name"]
    return row["place_name"] or ""


def _field_values(row: sqlite3.Row) -> dict[str, str]:
    """Turn one query row into the eight allowed fields, all as text.

    This and `_waiting_row` / `_context_row` are the only places an amount is
    written out, and it is written from whole cents with `money.format_cents`
    (integer math), in the row's own currency and never converted.

    Args:
        row: A row from the fields query.

    Returns:
        A dict with exactly `row_id`, `description`, `amount`, `currency`,
        `country`, `notes`, `place_name` and `date`.
    """
    return {
        "row_id": format_row_id(row["transaction_id"], row["split_id"]),
        "description": row["description"],
        "amount": money.format_cents(row["amount_cents"]),
        "currency": row["currency"],
        "country": _country_of(row),
        "notes": row["notes"] or "",
        "place_name": row["place_name"] or "",
        "date": row["txn_date"],
    }


def _waiting_row(row: sqlite3.Row) -> WaitingRow:
    """Build the `WaitingRow` Claude sees from one query row."""
    return WaitingRow(**_field_values(row))


def _context_row(row: sqlite3.Row) -> ContextRow:
    """Build the `ContextRow` Claude sees (the eight fields plus category)."""
    return ContextRow(**_field_values(row), category=row["category"])


# --- Listing waiting rows ------------------------------------------------------

NO_ROWS_WAITING_MESSAGE = "No rows are waiting for review."
ALL_ROWS_SUGGESTED_MESSAGE = (
    "Every waiting row already has a Claude suggestion. "
    "Ask with only_new=false to see them."
)


def _page_count(listed_count: int) -> int:
    """Say how many pages a listing has (always at least one).

    Args:
        listed_count: How many rows the listing covers.

    Returns:
        The number of pages of `WAITING_PAGE_SIZE` rows, but never below 1.
    """
    # Whole pages, plus one more for any rows left over.
    pages, leftover_rows = divmod(listed_count, WAITING_PAGE_SIZE)
    if leftover_rows > 0:
        pages += 1
    return max(pages, 1)


def _empty_message(
    total_waiting: int, total_listed: int, page: int, page_count: int
) -> str:
    """Choose the message for a page that holds no rows.

    Args:
        total_waiting: How many rows wait in all.
        total_listed: How many of them are listed (only new ones, or all).
        page: The page that was asked for.
        page_count: How many pages exist.

    Returns:
        A sentence for Claude, or empty text when the page has rows.
    """
    if total_waiting == 0:
        return NO_ROWS_WAITING_MESSAGE
    if total_listed == 0:
        return ALL_ROWS_SUGGESTED_MESSAGE
    if page < 1 or page > page_count:
        return f"Page {page} does not exist. Ask for a page from 1 to {page_count}."
    return ""


def list_waiting_rows(
    connection: sqlite3.Connection, page: int = 1, only_new: bool = True
) -> WaitingPage:
    """List the rows waiting on the Review page, one page at a time.

    Args:
        connection: An open connection from `db.connect()`.
        page: Which page to return, starting at 1.
        only_new: When True (the default), leave out rows that already have a
            Claude suggestion, so after Claude saves a page it asks for page 1
            again and the list shrinks until it is empty.

    Returns:
        The page. A page below 1 or above `page_count` has no rows and a
        message naming the valid range (no exception is raised).
    """
    # Read every waiting row once (a few hundred at most), then drop the ones
    # Claude already looked at when only new rows were asked for.
    waiting = connection.execute(_WAITING_ROWS_SQL).fetchall()
    listed = []
    for row in waiting:
        if only_new and row["claude_category"] is not None:
            continue
        listed.append(row)

    # Cut out the requested page; a page outside the range holds no rows.
    page_count = _page_count(len(listed))
    first_index = (page - 1) * WAITING_PAGE_SIZE
    in_range = 1 <= page <= page_count
    page_rows = (
        listed[first_index : first_index + WAITING_PAGE_SIZE] if in_range else []
    )

    # Explain an empty answer in words, so Claude knows why nothing came back.
    return WaitingPage(
        total_waiting=len(waiting),
        total_listed=len(listed),
        page=page,
        page_count=page_count,
        rows=tuple(_waiting_row(row) for row in page_rows),
        message=_empty_message(len(waiting), len(listed), page, page_count),
    )


# --- The category list ---------------------------------------------------------


def list_category_entries(connection: sqlite3.Connection) -> CategoryList:
    """List every category Claude may choose, with its group and meaning.

    `transfer` and `uncategorized` are built in and are not in the category
    list, so Claude is never offered them.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The categories ordered by group, then name.
    """
    entries = []
    for item in categories.list_categories(connection).to_dict("records"):
        meaning = item["meaning"] if isinstance(item["meaning"], str) else ""
        entries.append(CategoryEntry(item["name"], item["group_name"], meaning))
    return CategoryList(categories=tuple(entries))


# --- Which rows may take a suggestion -------------------------------------------


def _split_parent_exists(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a transaction was broken into pieces.

    A split receipt's parent is not in the view (only its pieces are), so a
    row id that names one needs its own explanation.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row's id.

    Returns:
        True when the transaction has at least one piece.
    """
    found = connection.execute(
        "SELECT 1 FROM transaction_splits WHERE parent_transaction_id = ? LIMIT 1",
        (transaction_id,),
    ).fetchone()
    return found is not None


def _refusal_for(row: sqlite3.Row, row_id: str) -> str | None:
    """Say why a found row cannot take a suggestion, or None when it can.

    A row can take one when it is waiting for review, or when Claude itself
    already settled it (so Claude can replace its own earlier suggestion).

    Args:
        row: The row from the fields query.
        row_id: The id Claude asked about (used in the message).

    Returns:
        A message for Claude, or None.
    """
    source = row["category_source"]
    if source == "hand":
        return (
            f"The category of row {row_id} was chosen by hand, "
            "so it cannot take a suggestion."
        )
    if source == "transfer":
        return (
            f"Row {row_id} is a transfer between the household's own accounts. "
            "Transfers never take a category."
        )
    if row["needs_review"] == 1 or source == CLAUDE_SOURCE:
        return None
    return f"Row {row_id} is not waiting for review, so it cannot take a suggestion."


def _find_row_for_suggestion(
    connection: sqlite3.Connection, row_id: str
) -> sqlite3.Row:
    """Find the row an id names and check it may take a suggestion.

    Args:
        connection: An open connection from `db.connect()`.
        row_id: Text such as `812` or `812-31`.

    Returns:
        The row from the fields query.

    Raises:
        ClaudeSuggestionError: If the id is malformed, names no row, names a
            receipt that was split (its pieces take suggestions instead), or
            names a row that cannot take one.
    """
    transaction_id, split_id = parse_row_id(row_id)
    row = connection.execute(_ONE_ROW_SQL, (transaction_id, split_id)).fetchone()
    if row is None:
        if split_id is None and _split_parent_exists(connection, transaction_id):
            raise ClaudeSuggestionError(
                f"Row {row_id} was broken up into pieces. "
                "Suggest for its pieces instead (their ids are in the list)."
            )
        raise ClaudeSuggestionError(f"No waiting row has the id {row_id}.")
    refusal = _refusal_for(row, row_id)
    if refusal is not None:
        raise ClaudeSuggestionError(refusal)
    return row


# --- Context for one row -------------------------------------------------------


def _same_merchant_rows(
    asked: sqlite3.Row, candidates: list[sqlite3.Row]
) -> list[sqlite3.Row]:
    """Pick the categorized rows from the same merchant, newest first.

    Args:
        asked: The row Claude asked about.
        candidates: Every categorized row, newest first.

    Returns:
        At most `SAME_MERCHANT_LIMIT` rows. Empty when the description has no
        letters to build a merchant name from.
    """
    asked_key = recurring.merchant_key(asked["description"])
    if asked_key == "":
        return []
    found = []
    for row in candidates:
        if recurring.merchant_key(row["description"]) == asked_key:
            found.append(row)
    return found[:SAME_MERCHANT_LIMIT]


def _same_day_rows(
    asked: sqlite3.Row, candidates: list[sqlite3.Row]
) -> list[sqlite3.Row]:
    """Pick the categorized rows from the same day, biggest amounts first.

    Args:
        asked: The row Claude asked about.
        candidates: Every categorized row.

    Returns:
        At most `SAME_DAY_LIMIT` rows.
    """
    found = []
    for row in candidates:
        if row["txn_date"] == asked["txn_date"]:
            found.append(row)
    found.sort(key=lambda row: abs(row["amount_cents"]), reverse=True)
    return found[:SAME_DAY_LIMIT]


def _days_apart(first_date: str, second_date: str) -> int:
    """Count the days between two `YYYY-MM-DD` dates (never negative).

    Args:
        first_date: One date as text.
        second_date: The other date as text.

    Returns:
        The number of days between them.
    """
    first = datetime.date.fromisoformat(first_date)
    second = datetime.date.fromisoformat(second_date)
    return abs((first - second).days)


def _same_place_rows(
    asked: sqlite3.Row, candidates: list[sqlite3.Row]
) -> list[sqlite3.Row]:
    """Pick the categorized rows at the same place within a week, nearest first.

    Args:
        asked: The row Claude asked about.
        candidates: Every categorized row.

    Returns:
        At most `SAME_PLACE_LIMIT` rows within `SAME_PLACE_WINDOW_DAYS` days of
        the row. Empty when the row has no place.
    """
    if asked["place_id"] is None:
        return []
    found = []
    for row in candidates:
        if row["place_id"] != asked["place_id"]:
            continue
        gap = _days_apart(row["txn_date"], asked["txn_date"])
        if gap <= SAME_PLACE_WINDOW_DAYS:
            found.append((gap, row))
    found.sort(key=lambda pair: pair[0])
    return [row for _, row in found[:SAME_PLACE_LIMIT]]


def get_row_context(connection: sqlite3.Connection, row_id: str) -> RowContext:
    """Show Claude already-categorized rows that help it judge one row.

    Only three small groups are returned (the same merchant, the same day, the
    same place within a week), never the wider history: that keeps what is sent
    to Anthropic small. A row can appear in more than one group. Transfers,
    waiting rows, `uncategorized` rows and the row itself are never included.

    Args:
        connection: An open connection from `db.connect()`.
        row_id: A waiting row (or one Claude settled), such as `812`.

    Returns:
        The three groups.

    Raises:
        ClaudeSuggestionError: If the row cannot take a suggestion (see
            `_find_row_for_suggestion`).
    """
    asked = _find_row_for_suggestion(connection, row_id)
    rows = connection.execute(
        _CATEGORIZED_ROWS_SQL, categories.SPECIAL_CATEGORIES
    ).fetchall()

    # The row itself may be categorized (settled by Claude); leave it out.
    candidates = []
    for row in rows:
        is_asked = (row["transaction_id"], row["split_id"]) == (
            asked["transaction_id"],
            asked["split_id"],
        )
        if not is_asked:
            candidates.append(row)

    return RowContext(
        row_id=row_id,
        same_merchant=tuple(
            _context_row(row) for row in _same_merchant_rows(asked, candidates)
        ),
        same_day=tuple(_context_row(row) for row in _same_day_rows(asked, candidates)),
        same_place=tuple(
            _context_row(row) for row in _same_place_rows(asked, candidates)
        ),
    )


# --- Saving a suggestion -------------------------------------------------------

_DELETE_CLAUDE_SQL = (
    "DELETE FROM category_suggestions"
    " WHERE source = ? AND transaction_id = ? AND split_id IS ?"
)

_INSERT_CLAUDE_SQL = (
    "INSERT INTO category_suggestions (transaction_id, split_id, category,"
    " source, note, knows_merchant, deciding_clue, saved_at, how_decided)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _check_how_decided(note: str, how_decided: str) -> None:
    """Refuse a missing or too long text, and an amount in either text.

    Args:
        note: The trimmed note.
        how_decided: The trimmed text on how Claude decided.

    Raises:
        ClaudeSuggestionError: With a message saying what to do instead.
    """
    if how_decided == "":
        raise ClaudeSuggestionError(
            "Say in a sentence how you decided, for how_decided."
        )
    if len(how_decided) > HOW_DECIDED_MAX_CHARACTERS:
        raise ClaudeSuggestionError(
            "how_decided is too long. Use at most"
            f" {HOW_DECIDED_MAX_CHARACTERS} characters."
        )
    if _AMOUNT_PATTERN.search(note) or _AMOUNT_PATTERN.search(how_decided):
        raise ClaudeSuggestionError(
            "Leave amounts out of note and how_decided. Describe the row in words"
            " instead."
        )


def _check_suggestion_values(
    connection: sqlite3.Connection,
    category: str,
    note: str,
    deciding_clue: str,
    how_decided: str,
) -> None:
    """Refuse a category, text or clue that cannot be stored.

    Args:
        connection: An open connection from `db.connect()`.
        category: The trimmed category name.
        note: The trimmed note.
        deciding_clue: The trimmed clue.
        how_decided: The trimmed text on how Claude decided.

    Raises:
        ClaudeSuggestionError: With a message saying what to do instead.
    """
    if not categories.is_listed(connection, category):
        raise ClaudeSuggestionError(
            f"{categories.unlisted_message(category)} "
            "Call list_categories and use one of those names."
        )
    if note == "":
        raise ClaudeSuggestionError(
            "Write a few words on what the business is, for the note."
        )
    if len(note) > NOTE_MAX_CHARACTERS:
        raise ClaudeSuggestionError(
            f"The note is too long. Use at most {NOTE_MAX_CHARACTERS} characters."
        )
    if deciding_clue not in DECIDING_CLUES:
        allowed = ", ".join(DECIDING_CLUES)
        raise ClaudeSuggestionError(f"deciding_clue must be one of: {allowed}.")
    _check_how_decided(note, how_decided)


def _saved_message(row_id: str, category: str, settled: bool) -> str:
    """Write the short confirmation Claude reads after a save.

    Args:
        row_id: The row's id.
        category: The saved category.
        settled: Whether the row now counts under Claude's category.

    Returns:
        A sentence such as `Saved Eating Out for 123 (settled).`
    """
    if settled:
        return f"Saved {category} for {row_id} (settled)."
    return (
        f"Saved {category} for {row_id}"
        " (shown on the Review page for the user to choose)."
    )


def _replace_claude_row(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    category: str,
    note: str,
    knows_merchant: bool,
    deciding_clue: str,
    how_decided: str,
    now: datetime.datetime | None,
) -> None:
    """Replace a row's earlier Claude suggestion with the new one.

    Must be called inside a `db.write_transaction`, so the delete and the insert
    happen together or not at all.

    Args:
        connection: An open connection from `db.connect()`.
        row: The row from the fields query (gives the ids).
        category: The trimmed, checked category name.
        note: The trimmed, checked note.
        knows_merchant: True when Claude says it knows the merchant.
        deciding_clue: The checked clue.
        how_decided: The trimmed, checked text on how Claude decided.
        now: The save time (None means the current time).
    """
    transaction_id, split_id = row["transaction_id"], row["split_id"]
    connection.execute(_DELETE_CLAUDE_SQL, (CLAUDE_SOURCE, transaction_id, split_id))
    connection.execute(
        _INSERT_CLAUDE_SQL,
        (
            transaction_id,
            split_id,
            category,
            CLAUDE_SOURCE,
            note,
            1 if knows_merchant else 0,
            deciding_clue,
            db.timestamp(now),
            how_decided,
        ),
    )


def save_claude_suggestion(
    connection: sqlite3.Connection,
    row_id: str,
    category: str,
    note: str,
    knows_merchant: bool,
    deciding_clue: str,
    how_decided: str,
    now: datetime.datetime | None = None,
) -> SavedSuggestion:
    """Save Claude's suggestion for one waiting row or piece.

    Everything happens inside one database transaction, so a refused save
    changes nothing and the row cannot change between the check and the write.
    The ONLY thing written is one `category_suggestions` row with the source
    `claude`: never `overrides`, `transactions`, rules or categories. An
    earlier Claude suggestion for the same row is replaced.

    Args:
        connection: An open connection from `db.connect()`.
        row_id: The row's id from `list_waiting_rows`.
        category: A name from `list_category_entries`.
        note: A few words on what the business is (at most 200 characters).
        knows_merchant: True when Claude really knows the merchant.
        deciding_clue: One of `DECIDING_CLUES`.
        how_decided: One or two sentences on how Claude decided (at most 300
            characters), for the household to read. No amounts.
        now: The save time (tests pass a fixed one).

    Returns:
        What was saved, and whether the row is now settled by Claude.

    Raises:
        ClaudeSuggestionError: If anything is refused (nothing is saved).
    """
    category = category.strip()
    note = note.strip()
    deciding_clue = deciding_clue.strip()
    how_decided = how_decided.strip()

    with db.write_transaction(connection):
        row = _find_row_for_suggestion(connection, row_id)
        _check_suggestion_values(connection, category, note, deciding_clue, how_decided)
        _replace_claude_row(
            connection,
            row,
            category,
            note,
            knows_merchant,
            deciding_clue,
            how_decided,
            now,
        )

    # Read the row back from the view: only the view knows if it is settled.
    saved = connection.execute(
        _ONE_ROW_SQL, (row["transaction_id"], row["split_id"])
    ).fetchone()
    settled = saved["category_source"] == CLAUDE_SOURCE
    return SavedSuggestion(
        row_id=row_id,
        category=category,
        settled=settled,
        message=_saved_message(row_id, category, settled),
    )
