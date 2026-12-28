"""Searching for something to link: items and rows of the other direction.

The link picker shows a search box. This module answers it: given the row you
clicked and some typed words, it returns the best matching items, rows,
pieces, and whole split receipts.

Why there is no search index: each search reads the candidate
rows from `v_effective_transactions`, builds one lower-case "search text" for
each in Python, and keeps the results whose text contains EVERY typed word.
Measured with 10,000 rows this takes about a quarter of a second. Nothing can
go stale (categories come from rules, applied when the view is read), and
Python's `in` is plain text by construction: quote marks, `*`, `-`, `AND`, and
`%` mean nothing special, so there is no escaping to get wrong.

Dates and amounts are written into each search text in many forms, so
`14 Mar`, `3/14/2026`, `840`, and `840.00` all find the same row.

The name of a row's place is part of its search text too, so
typing `Auckland` finds the rows that happened there, including rows whose
place was corrected by hand.

Results are ranked: how exactly the whole query matched, then
the likeliest kind first (held items, rows on the expected side of the
source's date, sold items, other rows), then closeness in time.
"""

import datetime
import re
import sqlite3

import pandas as pd

from finance import categories, deleted_guards, fx, items, queries, refund_suggestions
from finance.linking import (
    KIND_ITEM,
    KIND_PIECE,
    KIND_RECEIPT,
    KIND_ROW,
    LinkTarget,
)
from finance.money import (
    format_cents,
    has_misplaced_comma,
    parse_typed_cents,
)

RESULT_LIMIT = 50

# A comma with a digit before it and exactly three digits after it, as in
# `1,000`. `(?<=...)` and `(?=...)` look at neighbours without removing them.
THOUSANDS_COMMA_PATTERN = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")

# English month names, written out so results never depend on the computer's
# language settings (a locale-based `strftime("%b")` would).
MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
SHORT_NAME_LENGTH = 3

SEARCH_TEXT_SEPARATOR = " | "
NUMBER_PATTERN = re.compile(r"-?\d+(\.\d+)?")
ISO_DATE_PATTERN = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
SLASH_DATE_PATTERN = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
DAY_MONTH_YEAR_PATTERN = re.compile(r"(\d{1,2}) ([a-z]+),? (\d{4})")
MONTH_DAY_YEAR_PATTERN = re.compile(r"([a-z]+) (\d{1,2}),? (\d{4})")
MONTH_YEAR_PATTERN = re.compile(r"([a-z]+) (\d{4})")

# Sort keys: the match-strength levels, and the groups by likeliness.
EXACT_MATCH = 0
PARTIAL_MATCH = 1
GROUP_HELD_ITEM = 0
GROUP_EXPECTED_SIDE = 1
GROUP_SOLD_ITEM = 2
GROUP_OTHER_ROW = 3
NO_DATE_DISTANCE = 10**9
KIND_ORDER = {KIND_ITEM: 0, KIND_ROW: 1, KIND_RECEIPT: 2, KIND_PIECE: 3}

RESULT_COLUMNS = [
    "result_key",
    "kind",
    "label",
    "txn_date",
    "amount_cents",
    "currency",
    "category",
    "notes",
    "linked_item_name",
    "item_status",
    "unavailable",
]
_RESULT_DTYPES = {"amount_cents": "Int64"}


# ---------------------------------------------------------------------------
# Amount and date forms
# ---------------------------------------------------------------------------


def amount_forms(amount_cents: int) -> list[str]:
    """Write an amount, without its sign, in the ways someone might type it.

    Args:
        amount_cents: The amount in cents (the sign is ignored).

    Returns:
        `["840.00", "840"]` for 84000 cents (a whole number also matches
        without its cents); `["840.50"]` for 84050.
    """
    text = format_cents(abs(amount_cents))
    whole_text, _, cents_text = text.partition(".")
    if cents_text == "00":
        return [text, whole_text]
    return [text]


def date_forms(day: datetime.date) -> list[str]:
    """Write a date in the forms a search can match.

    Args:
        day: The date.

    Returns:
        Eleven lower-case texts, such as `2026-03-14`, `14 mar 2026`,
        `march 14 2026`, `3/14/2026`, `14/03/2026`, and `march 2026`.
    """
    name = MONTH_NAMES[day.month - 1]
    short = name[:SHORT_NAME_LENGTH]
    return [
        day.isoformat(),
        f"{day.day} {short} {day.year}",
        f"{short} {day.day} {day.year}",
        f"{day.day} {name} {day.year}",
        f"{name} {day.day} {day.year}",
        f"{day.month}/{day.day}/{day.year}",
        f"{day.month:02d}/{day.day:02d}/{day.year}",
        f"{day.day}/{day.month}/{day.year}",
        f"{day.day:02d}/{day.month:02d}/{day.year}",
        f"{name} {day.year}",
        f"{short} {day.year}",
    ]


def _month_number(word: str) -> int | None:
    """Read a month name or its three-letter short form.

    Args:
        word: Lower-case text such as `mar` or `march`.

    Returns:
        1 to 12, or None when the word is not a month.
    """
    for number, name in enumerate(MONTH_NAMES, start=1):
        if word in (name, name[:SHORT_NAME_LENGTH]):
            return number
    return None


def _safe_date(year: int, month: int | None, day: int) -> datetime.date | None:
    """Build a date, or None when it does not exist (such as 30 February).

    Args:
        year: The year.
        month: The month, or None.
        day: The day.

    Returns:
        The date, or None.
    """
    if month is None:
        return None
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def _whole_month(year: int, month: int) -> set[datetime.date]:
    """List every day of one month.

    Args:
        year: The year.
        month: 1 to 12.

    Returns:
        All the days.
    """
    days = set()
    day = datetime.date(year, month, 1)
    while day.month == month:
        days.add(day)
        day += datetime.timedelta(days=1)
    return days


def dates_meant_by(query: str) -> set[datetime.date]:
    """Work out every date the WHOLE query can mean.

    Args:
        query: What was typed, such as `2026-03-14`, `14 Mar 2026`,
            `3/4/2026` (read both ways), or `March 2026` (every day of it).

    Returns:
        The dates; empty when the query is not a date (`van`).
    """
    text = " ".join(query.lower().split())
    found: set[datetime.date] = set()

    iso = ISO_DATE_PATTERN.fullmatch(text)
    if iso:
        year, month, day = (int(part) for part in iso.groups())
        found.add(_safe_date(year, month, day))
    slash = SLASH_DATE_PATTERN.fullmatch(text)
    if slash:
        first, second, year = (int(part) for part in slash.groups())
        found.add(_safe_date(year, first, second))
        found.add(_safe_date(year, second, first))
    day_first = DAY_MONTH_YEAR_PATTERN.fullmatch(text)
    if day_first:
        day, name, year = day_first.groups()
        found.add(_safe_date(int(year), _month_number(name), int(day)))
    month_first = MONTH_DAY_YEAR_PATTERN.fullmatch(text)
    if month_first:
        name, day, year = month_first.groups()
        found.add(_safe_date(int(year), _month_number(name), int(day)))
    whole_month = MONTH_YEAR_PATTERN.fullmatch(text)
    if whole_month and _month_number(whole_month.group(1)):
        month = _month_number(whole_month.group(1))
        found |= _whole_month(int(whole_month.group(2)), month)

    found.discard(None)
    return found


def query_words(query: str) -> list[str]:
    """Split a query into lower-case words.

    A leading minus is removed from number-like words, so `-840` finds both
    840.00 and -840.00 rows. Thousands commas are removed too (`1,999.00`
    becomes `1999.00`, the way amounts are written in the search texts). A
    decimal comma (`19,99`) is left as typed, so it is never read as 1999.

    Args:
        query: What was typed.

    Returns:
        The words, in order.
    """
    words = []
    for word in query.lower().split():
        plain_word = word.replace(",", "")
        if NUMBER_PATTERN.fullmatch(plain_word) and not has_misplaced_comma(word):
            word = plain_word
        if NUMBER_PATTERN.fullmatch(word):
            word = word.removeprefix("-")
        words.append(word)
    return words


def _has_every_word(text: str, words: list[str]) -> bool:
    """Say whether every typed word is somewhere in a search text.

    A name or note may itself write `1,000`, while the typed words have lost
    their thousands commas, so the text is also tried without them.

    Args:
        text: A result's lower-case search text.
        words: The words from `query_words`.

    Returns:
        True when each word is found.
    """
    plain_text = THOUSANDS_COMMA_PATTERN.sub("", text)
    return all(word in text or word in plain_text for word in words)


# ---------------------------------------------------------------------------
# Search texts (one small function per kind of result)
# ---------------------------------------------------------------------------


def _join(parts: list[str | None]) -> str:
    """Join the non-empty parts into one lower-case search text.

    Args:
        parts: Texts, some of which may be None or empty.

    Returns:
        One text.
    """
    return SEARCH_TEXT_SEPARATOR.join(p for p in parts if p).lower()


def _day_of(txn_date: str) -> datetime.date:
    """Read an ISO date text."""
    return datetime.date.fromisoformat(txn_date)


def item_search_text(item: dict) -> str:
    """Build the search text of an item.

    Args:
        item: A dict with `name` and `notes`.

    Returns:
        Its name and notes.
    """
    return _join([item["name"], item["notes"]])


def row_search_text(row: dict) -> str:
    """Build the search text of a whole (unsplit) row.

    Args:
        row: A view row.

    Returns:
        Description, category, notes, account, place, amount forms, and date
        forms. The place is the row's effective one (a correction, else the
        payer's stay), and adds nothing when the row has none.
    """
    return _join(
        [
            row["description"],
            row["category"],
            row["notes"],
            row["account_name"],
            row["place_name"],
            *amount_forms(row["amount_cents"]),
            *date_forms(_day_of(row["txn_date"])),
        ]
    )


def piece_search_text(row: dict) -> str:
    """Build the search text of one piece of a split receipt.

    Args:
        row: A view row for the piece.

    Returns:
        Its own category, notes, place, and amount, plus the receipt's
        description, account, and date forms.
    """
    return _join(
        [
            row["description"],
            row["category"],
            row["notes"],
            row["account_name"],
            row["place_name"],
            *amount_forms(row["amount_cents"]),
            *date_forms(_day_of(row["txn_date"])),
        ]
    )


def receipt_search_text(pieces: list[dict]) -> str:
    """Build the search text of a whole split receipt.

    Args:
        pieces: Every piece's view row.

    Returns:
        The receipt's description, account, whole amount, and dates, and every
        piece's category, notes, and place.
    """
    first = pieces[0]
    piece_words = [p["category"] for p in pieces] + [p["notes"] for p in pieces]
    piece_words += [p["place_name"] for p in pieces]
    return _join(
        [
            first["description"],
            first["account_name"],
            *amount_forms(first["original_amount_cents"]),
            *date_forms(_day_of(first["txn_date"])),
            *piece_words,
        ]
    )


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

_ROWS_SQL = (
    "SELECT transaction_id, split_id, piece_number, piece_count, txn_date,"
    " account_name, description, amount_cents, original_amount_cents, currency,"
    " category, notes, place_name, item_name, transfer_pair_id,"
    " flight_id, refund_link_id"
    " FROM v_effective_transactions"
    " WHERE (amount_cents < 0) = ? AND amount_cents <> 0"
    " ORDER BY transaction_id, piece_number"
)
_ITEMS_SQL = (
    "SELECT i.item_id, i.name, i.notes, i.status,"
    " (SELECT MIN(v.counts_on) FROM v_effective_transactions AS v"
    "  WHERE v.item_id = i.item_id AND v.item_role = ?) AS first_purchase_date"
    " FROM items AS i"
)


def _source_facts(
    connection: sqlite3.Connection, source: LinkTarget
) -> tuple[int, str]:
    """Read the clicked row's amount and date.

    Args:
        connection: An open connection.
        source: The clicked row or piece.

    Returns:
        `(amount_cents, txn_date)`; the amount is the piece's for a piece.

    Raises:
        ValueError: If the source does not exist, or is deleted.
    """
    deleted_guards.refuse_deleted(connection, source.transaction_id)
    row = connection.execute(
        "SELECT t.txn_date, COALESCE(s.amount_cents, t.amount_cents) AS amount"
        " FROM transactions AS t LEFT JOIN transaction_splits AS s"
        "   ON s.split_id = ? WHERE t.transaction_id = ?",
        (source.split_id, source.transaction_id),
    ).fetchone()
    if row is None:
        raise ValueError("no such source row")
    return int(row["amount"]), row["txn_date"]


def _group_receipts(rows: list[dict]) -> dict[int, list[dict]]:
    """Collect the pieces of each split receipt.

    Args:
        rows: View rows.

    Returns:
        `{transaction_id: [piece rows]}` for rows that are pieces.
    """
    receipts: dict[int, list[dict]] = {}
    for row in rows:
        if row["split_id"] is not None:
            receipts.setdefault(row["transaction_id"], []).append(row)
    return receipts


def _result(
    key: LinkTarget, label: str, text: str, sort_facts: dict, **shown: object
) -> dict:
    """Make one candidate result, before filtering and sorting.

    Args:
        key: What the result stands for.
        label: The text to show.
        text: The lower-case search text.
        sort_facts: Values the ranking needs (`day`, `exact_cents`, ...).
        **shown: The columns the grid shows.

    Returns:
        A dict with every `RESULT_COLUMNS` field plus private `_` fields.
    """
    row = dict.fromkeys(RESULT_COLUMNS)
    row.update(
        unavailable=False,
        result_key=key.key(),
        kind=key.kind,
        label=label,
        _text=text,
        _target=key,
        **shown,
    )
    row.update({f"_{name}": value for name, value in sort_facts.items()})
    return row


def _item_results(connection: sqlite3.Connection) -> list[dict]:
    """Build a candidate result for every item.

    Args:
        connection: An open connection.

    Returns:
        The results.
    """
    results = []
    for item in connection.execute(_ITEMS_SQL, (items.PURCHASE,)).fetchall():
        item = dict(item)
        first = item["first_purchase_date"]
        label = item["name"] if first is None else f"{item['name']} (bought {first})"
        results.append(
            _result(
                LinkTarget(KIND_ITEM, item_id=item["item_id"]),
                label,
                item_search_text(item),
                {
                    "day": first,
                    "exact_text": item["name"].lower(),
                    "cents": None,
                    "sold": item["status"] == items.SOLD,
                    "id": item["item_id"],
                },
                txn_date=first,
                item_status=item["status"],
            )
        )
    return results


def _row_label(row: dict) -> str:
    """Write the text shown for a row.

    Args:
        row: A view row.

    Returns:
        Date, account, and description.
    """
    return f"{row['txn_date']} · {row['account_name']} · {row['description']}"


def _row_results(rows: list[dict]) -> list[dict]:
    """Build results for the unsplit rows.

    Args:
        rows: Candidate view rows.

    Returns:
        One result per unsplit row.
    """
    results = []
    for row in rows:
        if row["split_id"] is not None:
            continue
        target = LinkTarget(KIND_ROW, transaction_id=row["transaction_id"])
        results.append(
            _result(
                target,
                _row_label(row),
                row_search_text(row),
                _row_facts(row),
                txn_date=row["txn_date"],
                amount_cents=row["amount_cents"],
                currency=row["currency"],
                category=row["category"],
                notes=row["notes"],
                linked_item_name=row["item_name"],
            )
        )
    return results


def _row_facts(row: dict, cents: int | None = None) -> dict:
    """Collect the ranking facts of a row-like result.

    Args:
        row: A view row.
        cents: The amount to match exactly, if not the row's own.

    Returns:
        The facts for `_result`.
    """
    return {
        "day": row["txn_date"],
        "exact_text": None,
        "cents": abs(row["amount_cents"] if cents is None else cents),
        "sold": False,
        "id": (row["transaction_id"], row["split_id"] or 0),
        # True when a flight already holds this row or piece.
        "flight_linked": row.get("flight_id") is not None,
    }


def _piece_results(receipts: dict[int, list[dict]]) -> list[dict]:
    """Build a result for each piece of each split receipt.

    Args:
        receipts: `{transaction_id: [piece rows]}`.

    Returns:
        One result per piece.
    """
    results = []
    for pieces in receipts.values():
        for row in pieces:
            target = LinkTarget(
                KIND_PIECE,
                transaction_id=row["transaction_id"],
                split_id=row["split_id"],
            )
            label = (
                f"{_row_label(row)} · piece {row['piece_number']} "
                f"of {row['piece_count']}"
            )
            results.append(
                _result(
                    target,
                    label,
                    piece_search_text(row),
                    _row_facts(row),
                    txn_date=row["txn_date"],
                    amount_cents=row["amount_cents"],
                    currency=row["currency"],
                    category=row["category"],
                    notes=row["notes"],
                    linked_item_name=row["item_name"],
                )
            )
    return results


def _receipt_results(receipts: dict[int, list[dict]]) -> list[dict]:
    """Build a result for each whole split receipt.

    Args:
        receipts: `{transaction_id: [piece rows]}`.

    Returns:
        One result per receipt.
    """
    results = []
    for transaction_id, pieces in receipts.items():
        first = pieces[0]
        names = {piece["item_name"] for piece in pieces}
        shared_name = names.pop() if len(names) == 1 else None
        whole = first["original_amount_cents"]
        results.append(
            _result(
                LinkTarget(KIND_RECEIPT, transaction_id=transaction_id),
                f"{_row_label(first)} · whole receipt",
                receipt_search_text(pieces),
                {**_row_facts(first, whole), "id": (transaction_id, 0)},
                txn_date=first["txn_date"],
                amount_cents=whole,
                currency=first["currency"],
                linked_item_name=shared_name,
            )
        )
    return results


def _read_candidates(connection: sqlite3.Connection, source_is_in: bool) -> list[dict]:
    """Read every candidate result before matching.

    Args:
        connection: An open connection.
        source_is_in: True when the source is money in, so candidates are
            money out (and the reverse).

    Returns:
        Item, row, piece, and receipt results.
    """
    sql_rows = connection.execute(_ROWS_SQL, (1 if source_is_in else 0,)).fetchall()
    # A row in a confirmed transfer can never be linked, so it is not offered. Neither
    # is a refund that is linked to its purchase, nor a whole receipt with such a piece.
    rows = [dict(r) for r in sql_rows if r["transfer_pair_id"] is None]
    refunds = {r["transaction_id"] for r in rows if r["refund_link_id"] is not None}
    free_rows = [r for r in rows if r["refund_link_id"] is None]
    receipts = _group_receipts(free_rows)
    whole = {key: pieces for key, pieces in receipts.items() if key not in refunds}
    return (
        _item_results(connection)
        + _row_results(free_rows)
        + _piece_results(receipts)
        + _receipt_results(whole)
    )


# ---------------------------------------------------------------------------
# Matching and ranking
# ---------------------------------------------------------------------------


def _typed_cents(query: str) -> int | None:
    """Read the whole query as an amount, if it is one.

    Args:
        query: What was typed.

    Returns:
        The size in cents, or None when the query is not a single amount.
    """
    words = query_words(query)
    if len(words) != 1 or not NUMBER_PATTERN.fullmatch(words[0]):
        return None
    try:
        return abs(parse_typed_cents(words[0]))
    except ValueError:
        return None


def _match_strength(result: dict, query: str, meant_dates: set[datetime.date]) -> int:
    """Say how exactly the whole query matches a result.

    Args:
        result: A candidate result.
        query: What was typed (trimmed).
        meant_dates: The dates the query can mean.

    Returns:
        `EXACT_MATCH` when the amount, a meant date, or the item name equals
        the query; otherwise `PARTIAL_MATCH`.
    """
    typed = _typed_cents(query)
    if typed is not None and result["_cents"] == typed:
        return EXACT_MATCH
    if result["_day"] and meant_dates:
        if _day_of(result["_day"]) in meant_dates:
            return EXACT_MATCH
    if result["_exact_text"] and result["_exact_text"] == query.lower():
        return EXACT_MATCH
    return PARTIAL_MATCH


def _likeliness_group(
    result: dict, source_is_in: bool, source_day: datetime.date
) -> int:
    """Sort results, the likeliest first.

    Args:
        result: A candidate result.
        source_is_in: True when the source row is money in.
        source_day: The source row's date.

    Returns:
        0 held item, 1 row on the expected side of the date, 2 sold item,
        3 any other row.
    """
    if result["kind"] == KIND_ITEM:
        return GROUP_SOLD_ITEM if result["_sold"] else GROUP_HELD_ITEM
    day = _day_of(result["_day"])
    # A sale is linked to an earlier purchase; a purchase to a later sale.
    expected = day <= source_day if source_is_in else day >= source_day
    return GROUP_EXPECTED_SIDE if expected else GROUP_OTHER_ROW


def _days_apart(result: dict, source_day: datetime.date) -> int:
    """Count the days between a result and the source row.

    Args:
        result: A candidate result.
        source_day: The source row's date.

    Returns:
        The distance, or a huge number when the result has no date.
    """
    if not result["_day"]:
        return NO_DATE_DISTANCE
    return abs((_day_of(result["_day"]) - source_day).days)


def search_link_candidates(
    connection: sqlite3.Connection,
    source: LinkTarget,
    query: str,
    limit: int = RESULT_LIMIT,
) -> pd.DataFrame:
    """Find the items and rows that the clicked row could be linked to.

    Candidates are items, and rows going the other way (money out for a
    money-in source and the reverse), from all dates and everyone. The source
    itself and its own receipt, and rows in a confirmed transfer, are never
    offered. A split receipt gives one `receipt` result plus one `piece`
    result per piece.

    Args:
        connection: An open connection from `db.connect()`.
        source: The clicked row or piece.
        query: What was typed; empty means "show the likeliest".
        limit: The most results to return.

    Returns:
        A table with the `RESULT_COLUMNS`, best match first.
    """
    source_cents, source_date = _source_facts(connection, source)
    source_day = _day_of(source_date)
    source_is_in = source_cents > 0
    query = query.strip()
    candidates = _read_candidates(connection, source_is_in)
    return _rank_matches(candidates, source, query, source_is_in, source_day, limit)


def _rank_matches(
    candidates: list[dict],
    source: LinkTarget,
    query: str,
    source_is_in: bool,
    source_day: datetime.date,
    limit: int,
) -> pd.DataFrame:
    """Keep the candidates that match every typed word, and rank them.

    Args:
        candidates: Candidate results from the `_*_results` helpers.
        source: The clicked row or piece (never offered back).
        query: What was typed (trimmed).
        source_is_in: True when the source is money in.
        source_day: The source row's date.
        limit: The most results to return.

    Returns:
        A table with the `RESULT_COLUMNS`, best match first.
    """
    words = query_words(query)
    meant_dates = dates_meant_by(query)
    matched = [c for c in candidates if _has_every_word(c["_text"], words)]
    matched = [
        c
        for c in matched
        if c["_target"].transaction_id != source.transaction_id
        or c["kind"] == KIND_ITEM
    ]

    def rank(result: dict) -> tuple:
        return (
            _match_strength(result, query, meant_dates),
            _likeliness_group(result, source_is_in, source_day),
            _days_apart(result, source_day),
            KIND_ORDER[result["kind"]],
            result["_id"],
        )

    matched.sort(key=rank)
    shown = [{c: r[c] for c in RESULT_COLUMNS} for r in matched[:limit]]
    return queries.to_frame(shown, RESULT_COLUMNS, _RESULT_DTYPES)


def search_purchases_for_refund(
    connection: sqlite3.Connection,
    refund: tuple[int, int | None],
    query: str,
    limit: int = RESULT_LIMIT,
) -> pd.DataFrame:
    """Find the purchases a refund could be linked to: the same shop first.

    Money out is offered, from all dates and everyone: whole rows, pieces, and whole
    broken-up receipts. A refund that is a piece itself cannot be shared over a whole
    receipt, so then only the pieces are offered. Hidden rows, confirmed transfers and
    rows of the category transfer are left out, and so is the refund's own receipt.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        query: What was typed; empty means "show the nearest amounts".
        limit: The most results to return.

    Returns:
        A table with the `RESULT_COLUMNS`, best match first.

    Raises:
        ValueError: If the refund is gone.
    """
    source = connection.execute(
        "SELECT txn_date, amount_cents, currency, description"
        " FROM v_effective_transactions"
        " WHERE transaction_id = ? AND split_id IS ?",
        refund,
    ).fetchone()
    if source is None:
        raise ValueError("no such refund")
    rows = []
    for sql_row in connection.execute(_ROWS_SQL, (1,)).fetchall():
        is_transfer = sql_row["category"] == categories.TRANSFER_NAME
        if sql_row["transfer_pair_id"] is None and not is_transfer:
            rows.append(dict(sql_row))
    receipts = _group_receipts(rows)
    candidates = _row_results(rows) + _piece_results(receipts)
    if refund[1] is None:
        candidates += _receipt_results(receipts)

    words = query_words(query)
    matched = [
        c
        for c in candidates
        if c["_target"].transaction_id != refund[0]
        and _has_every_word(c["_text"], words)
    ]
    same_shop = _same_shop(rows, source["description"])
    ranked = _rank_by_amount(connection, matched, source, query.strip(), same_shop)
    shown = [{c: r[c] for c in RESULT_COLUMNS} for r in ranked[:limit]]
    return queries.to_frame(shown, RESULT_COLUMNS, _RESULT_DTYPES)


def _same_shop(rows: list[dict], refund_text: str) -> set[int]:
    """Find the purchases made at the shop a refund comes from.

    Args:
        rows: The view rows of the purchases on offer.
        refund_text: The bank's text of the refund.

    Returns:
        The transaction IDs from that shop. Empty when the refund's text names no
        shop, because "no shop" must not count as the same shop.
    """
    shop = refund_suggestions.shop_of(refund_text)
    if shop is None:
        return set()
    return {
        row["transaction_id"]
        for row in rows
        if refund_suggestions.shop_of(row["description"]) == shop
    }


def _rank_by_amount(
    connection: sqlite3.Connection,
    results: list[dict],
    source: sqlite3.Row,
    query: str,
    same_shop: set[int],
) -> list[dict]:
    """Sort purchases: the refund's shop first, then by how near the amount is.

    Args:
        connection: An open connection.
        results: The results that match the typed words.
        source: The refund's date, amount and currency.
        query: What was typed (trimmed).
        same_shop: The transaction IDs of purchases from the refund's shop.

    Returns:
        The same results: first those that ARE what was typed (the amount or the date),
        then the same shop, then the nearest amount, then the nearest date. Within each,
        a purchase in a currency without an exchange rate comes last.
    """
    day = _day_of(source["txn_date"])
    meant_dates = dates_meant_by(query)
    currencies = {result["currency"] for result in results} | {source["currency"]}
    rate_book = fx.load_rate_book(connection, currencies)
    # The refund in each currency, at its own date: worked out once per currency.
    refund_in = {
        currency: refund_suggestions.in_currency(source, currency, rate_book)
        for currency in currencies
    }

    def rank(result: dict) -> tuple:
        """Make the sort key of one result."""
        refund_cents = refund_in[result["currency"]]
        gap = None if refund_cents is None else abs(refund_cents - result["_cents"])
        # Without a rate there is no gap to compare: True sorts after False.
        return (
            _match_strength(result, query, meant_dates),
            # False sorts before True, so the same shop comes first.
            result["_target"].transaction_id not in same_shop,
            gap is None,
            gap or 0,
            _days_apart(result, day),
            KIND_ORDER[result["kind"]],
            result["_id"],
        )

    return sorted(results, key=rank)


def search_flight_candidates(
    connection: sqlite3.Connection,
    flight_id: int,
    query: str,
    limit: int = RESULT_LIMIT,
) -> pd.DataFrame:
    """Find the rows that could be linked to a flight as tickets.

    Rows and pieces are offered in BOTH directions, because a refund can be
    linked to a flight too. Items and whole split receipts are never offered,
    and neither are rows in a confirmed transfer. A row or piece already on a
    flight is returned with `unavailable` set to True, so the picker can show
    it greyed out. Rows are ranked by closeness to the departure date, with
    rows dated before it (tickets are usually bought first) ahead of others.

    Args:
        connection: An open connection from `db.connect()`.
        flight_id: The flight.
        query: What was typed; empty means "show the likeliest".
        limit: The most results to return.

    Returns:
        A table with the `RESULT_COLUMNS`, best match first.

    Raises:
        ValueError: If the flight does not exist.
    """
    flight = connection.execute(
        "SELECT depart_date FROM flights WHERE flight_id = ?", (flight_id,)
    ).fetchone()
    if flight is None:
        raise ValueError("no such flight")

    # `_ROWS_SQL` reads one direction at a time, so read both.
    rows = []
    for money_out in (1, 0):
        for sql_row in connection.execute(_ROWS_SQL, (money_out,)).fetchall():
            if sql_row["transfer_pair_id"] is None:
                rows.append(dict(sql_row))

    candidates = _row_results(rows) + _piece_results(_group_receipts(rows))
    for candidate in candidates:
        candidate["unavailable"] = candidate["_flight_linked"]

    # There is no source row, so a blank target keeps every candidate.
    return _rank_matches(
        candidates,
        LinkTarget(KIND_ROW),
        query.strip(),
        True,
        _day_of(flight["depart_date"]),
        limit,
    )
