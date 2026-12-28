"""The logic behind the Break Up window: reading, checking, and saving lines.

"Breaking up" a receipt means replacing one bank row (say a 142.37 supermarket
charge) with pieces (groceries, a gift, cleaning things) that add up to the
bank's amount EXACTLY. The money rules live in `finance/splits.py`; this module
turns what a person types in the window into a call to them, and turns the
answer into plain messages. It does not import Dash, so the window in
`app/` only displays results and passes input along.

Why amounts are typed WITHOUT a sign: a -142.37 receipt is typed as 142.37 on
each line. `finance` puts the receipt's direction back when it saves, so a
person never has to type a minus sign on every expense line. A
line typed with a minus sign is refused as "the opposite direction".

The window's checks (`find_line_problems`, `remaining_cents`) are only a
convenience that gives early, friendly messages. The real guarantee is
`splits.split_transaction`, which re-reads what was STORED inside one database
transaction and rolls everything back unless it adds up to the cent.

Everything here is whole cents (integers); no floats.
"""

import datetime
import sqlite3
from dataclasses import dataclass, replace

import pandas as pd

from finance import (
    categories,
    deleted_guards,
    people,
    queries,
    refund_guards,
    split_history,
    splits,
)
from finance.money import (
    format_cents,
    parse_typed_cents,
    typed_amount_advice,
)
from finance.people import PeopleError
from finance.records import is_in_confirmed_pair
from finance.splits import SplitError, SplitPiece

MINIMUM_LINES = 2
DEFAULT_LINE_COUNT = 2
ZERO_ROW_MESSAGE = "This row is 0.00, so there is nothing to break up."
FOR_WHOM_CHOICES = ("shared", "personal")


class BreakUpError(ValueError):
    """A helper button was refused; nothing changed."""


@dataclass(frozen=True)
class SplitLine:
    """One line of the window, as typed.

    Attributes:
        amount_text: The amount as typed, without a sign (`"40.00"`).
        category: Optional category, or None.
        notes: Optional note, or None.
        for_whom: `shared`, `personal`, or None.
        split_id: The existing piece this line came from (so its item link
            can follow it), or None for a new line.
        for_people: Whom this piece is for, as ids of single people; empty means "like
            the receipt".
    """

    amount_text: str
    category: str | None = None
    notes: str | None = None
    for_whom: str | None = None
    split_id: int | None = None
    for_people: tuple[str, ...] = ()


@dataclass(frozen=True)
class BreakUpWindow:
    """Everything the window needs to open on one row.

    Attributes:
        transaction_id: The bank (or manual) row.
        txn_date: Its date, as ISO text.
        account_name: Its account's name.
        description: Its description.
        amount_cents: The bank's whole amount (negative for money out).
        currency: Its currency; lines are typed in this currency.
        is_split: True when the row currently has pieces.
        lines: The current pieces, or two empty lines.
        history: Every saved version, newest first.
        refusal: A plain message when the window must not open, else None.
        opened_version: The current history version's number, or 0. Save and
            undo pass it back so a split changed elsewhere is not overwritten.
    """

    transaction_id: int
    txn_date: str
    account_name: str
    description: str
    amount_cents: int
    currency: str
    is_split: bool
    lines: tuple[SplitLine, ...]
    history: tuple[split_history.SplitVersion, ...]
    refusal: str | None
    opened_version: int


# ---------------------------------------------------------------------------
# Opening the window
# ---------------------------------------------------------------------------


def _read_receipt_frame(
    connection: sqlite3.Connection, transaction_id: int
) -> pd.DataFrame:
    """Read the receipt from the view: its pieces, or the single row.

    Args:
        connection: An open connection.
        transaction_id: The row.

    Returns:
        One or more rows carrying the receipt's date, account, description,
        currency, and the bank's whole amount.

    Raises:
        ValueError: If there is no such transaction, or it is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id)
    frame = queries.get_split_original(connection, transaction_id)
    if frame.empty:
        frame = queries.get_effective_row(connection, transaction_id, None)
    if frame.empty:
        raise ValueError(f"no transaction with transaction_id {transaction_id}")
    return frame


def _stored_line(row: sqlite3.Row, household: people.Household) -> SplitLine:
    """Turn one stored piece into a line (amount without its sign).

    Args:
        row: A `transaction_splits` row.
        household: The people, to say who is in a stored set.

    Returns:
        The line, keeping the piece's id so its link can follow it.
    """
    return SplitLine(
        amount_text=format_cents(abs(row["amount_cents"])),
        category=row["category"],
        notes=row["notes"],
        for_whom=row["for_whom"],
        for_people=household.members.get(row["for_people"], ()),
        split_id=row["split_id"],
    )


def _current_lines(
    connection: sqlite3.Connection, transaction_id: int
) -> tuple[SplitLine, ...]:
    """Read the receipt's stored pieces as lines, or two empty lines.

    The STORED piece values are used (not the view's), so a category that came
    from a rule is not frozen into the piece when the window is saved.

    Args:
        connection: An open connection.
        transaction_id: The receipt.

    Returns:
        One line per piece in order; two blank lines if there are no pieces.
    """
    rows = connection.execute(
        "SELECT split_id, amount_cents, category, notes, for_whom, for_people"
        " FROM transaction_splits WHERE parent_transaction_id = ?"
        " ORDER BY piece_number",
        (transaction_id,),
    ).fetchall()
    if not rows:
        return tuple(SplitLine(amount_text="") for _ in range(DEFAULT_LINE_COUNT))
    household = people.read_household(connection)
    return tuple(_stored_line(row, household) for row in rows)


def _refusal_for(
    connection: sqlite3.Connection, transaction_id: int, amount_cents: int
) -> str | None:
    """Say why the window must not open on this row, if it must not.

    Args:
        connection: An open connection.
        transaction_id: The row.
        amount_cents: The bank's whole amount.

    Returns:
        A plain message, or None when the row can be broken up.
    """
    if is_in_confirmed_pair(connection, transaction_id):
        return splits.TRANSFER_ROW_MESSAGE
    if refund_guards.is_linked_whole(connection, transaction_id):
        return refund_guards.refusal_for_link(
            connection, transaction_id, refund_guards.BREAK_UP_MESSAGE
        )
    if amount_cents == 0:
        return ZERO_ROW_MESSAGE
    return None


def open_break_up(connection: sqlite3.Connection, transaction_id: int) -> BreakUpWindow:
    """Gather everything the Break Up window shows for one row.

    Clicking a piece opens the whole receipt (there are no splits inside
    splits), so this works for a row and for any of its pieces.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The row (or the receipt a piece belongs to).

    Returns:
        The window's contents. When `refusal` is set the window must not open.

    Raises:
        ValueError: If there is no such transaction.
    """
    frame = _read_receipt_frame(connection, transaction_id)
    first = frame.iloc[0]
    amount_cents = int(first["original_amount_cents"])
    history = split_history.get_split_history(connection, transaction_id)

    return BreakUpWindow(
        transaction_id=transaction_id,
        txn_date=str(first["txn_date"]),
        account_name=str(first["account_name"]),
        description=str(first["description"]),
        amount_cents=amount_cents,
        currency=str(first["currency"]),
        is_split=bool(pd.notna(first["piece_count"])),
        lines=_current_lines(connection, transaction_id),
        history=tuple(history),
        refusal=_refusal_for(connection, transaction_id, amount_cents),
        opened_version=split_history.current_version_number(connection, transaction_id),
    )


# ---------------------------------------------------------------------------
# Checking the lines
# ---------------------------------------------------------------------------


def _read_line_cents(line: SplitLine) -> int | None:
    """Read a line's typed amount as whole cents.

    Args:
        line: The line.

    Returns:
        The amount; 0 for a blank line; None when the text cannot be read
        exactly (letters, or more than two decimal places).
    """
    if line.amount_text.strip() == "":
        return 0
    try:
        return parse_typed_cents(line.amount_text)
    except ValueError:
        return None


def remaining_cents(receipt_cents: int, lines: list[SplitLine]) -> int | None:
    """Work out how much of the receipt the lines have not yet covered.

    Args:
        receipt_cents: The bank's amount (the sign is ignored; lines are
            typed as sizes).
        lines: The lines as typed. Blank lines count as 0.

    Returns:
        The receipt's size minus the lines' total; 0 means they add up. None
        when any non-blank line cannot be read.
    """
    covered = 0
    for line in lines:
        line_cents = _read_line_cents(line)
        if line_cents is None:
            return None
        covered += line_cents
    return abs(receipt_cents) - covered


def _problem_with_line(number: int, line: SplitLine) -> str | None:
    """Describe what is wrong with one line, if anything.

    Messages never repeat the typed text, which could be anything.

    Args:
        number: The line's position, starting at 1.
        line: The line.

    Returns:
        A plain message naming the line, or None when the line is fine.
    """
    advice = typed_amount_advice(line.amount_text)
    if advice:
        return f"Line {number}: {advice}"
    line_cents = _read_line_cents(line)
    if line_cents is None:
        return (
            f"Line {number}: the amount must be a number with at most 2 "
            "decimal places, such as 12.50."
        )
    if line_cents < 0:
        return (
            f"Line {number}: the amount is in the opposite direction to the "
            "receipt. Type amounts without a minus sign."
        )
    if line_cents == 0:
        return f"Line {number}: the amount must be more than 0.00."
    if line.for_whom is not None and line.for_whom not in FOR_WHOM_CHOICES:
        return f"Line {number}: choose shared or personal."
    if categories.is_add_another(line.category):
        return f"Line {number}: {categories.ADD_ANOTHER_MESSAGE}"
    return None


def find_line_problems(receipt_cents: int, lines: list[SplitLine]) -> list[str]:
    """List everything that stops these lines being saved.

    Args:
        receipt_cents: The bank's amount.
        lines: The lines as typed.

    Returns:
        Plain messages, one per bad line, plus "needs at least 2 lines" and
        the "must add up exactly / Remaining: X" message. An empty list means
        the lines are ready to save.
    """
    problems = []
    if len(lines) < MINIMUM_LINES:
        problems.append(f"A break up needs at least {MINIMUM_LINES} lines.")

    for number, line in enumerate(lines, start=1):
        problem = _problem_with_line(number, line)
        if problem is not None:
            problems.append(problem)

    remaining = remaining_cents(receipt_cents, lines)
    if remaining is not None and remaining != 0:
        problems.append(
            "The lines must add up exactly to the receipt. "
            f"Remaining: {format_cents(remaining)}"
        )
    return problems


# ---------------------------------------------------------------------------
# The helper buttons
# ---------------------------------------------------------------------------


def lines_split_evenly(
    receipt_cents: int, lines: list[SplitLine], parts: int
) -> list[SplitLine]:
    """Make `parts` lines that share the receipt as evenly as whole cents allow.

    Existing lines keep their category, note, "For", and link; lines
    are added or dropped at the end to make `parts`.

    Args:
        receipt_cents: The bank's amount.
        lines: The lines as typed now.
        parts: How many lines to make.

    Returns:
        `parts` lines whose amounts add up exactly to the receipt.

    Raises:
        BreakUpError: If `parts` is less than 2 or more than the receipt's
            number of cents (every line needs at least 0.01).
    """
    size_cents = abs(receipt_cents)
    if parts < MINIMUM_LINES or parts > size_cents:
        raise BreakUpError(
            f"Split into at least {MINIMUM_LINES} lines, and no more lines "
            "than the receipt has cents."
        )

    shares = splits.split_evenly(size_cents, parts)
    result = []
    for position, share in enumerate(shares):
        base = lines[position] if position < len(lines) else SplitLine("")
        result.append(replace(base, amount_text=format_cents(share)))
    return result


def lines_with_shared_cost(lines: list[SplitLine], shared_text: str) -> list[SplitLine]:
    """Spread a shared cost (such as tax) over the lines in proportion.

    Args:
        lines: The lines as typed; each needs a readable amount (blank = 0).
        shared_text: The shared amount as typed, without a sign.

    Returns:
        The lines with their share added, in the same order.

    Raises:
        BreakUpError: With a plain message if the shared amount or a line
            cannot be read, or the spread is refused.
    """
    advice = typed_amount_advice(shared_text)
    if advice:
        raise BreakUpError(f"Shared cost: {advice}")
    try:
        shared_cents = parse_typed_cents(shared_text)
    except ValueError as error:
        raise BreakUpError(
            "The shared cost must be a number with at most 2 decimal places."
        ) from error

    line_cents = []
    for number, line in enumerate(lines, start=1):
        cents = _read_line_cents(line)
        if cents is None or cents < 0:
            raise BreakUpError(f"Fix line {number} before sharing a cost.")
        line_cents.append(cents)

    try:
        new_cents = splits.spread_shared_cost(line_cents, shared_cents)
    except SplitError as error:
        raise BreakUpError(str(error)) from error
    return [
        replace(line, amount_text=format_cents(cents))
        for line, cents in zip(lines, new_cents, strict=True)
    ]


# ---------------------------------------------------------------------------
# Saving and undoing
# ---------------------------------------------------------------------------


def receipt_amount(
    connection: sqlite3.Connection, transaction_id: int
) -> tuple[int, str]:
    """Read the bank's amount and currency for a row.

    The window's buttons call this to know the size of the receipt without
    reading the whole window again.

    Args:
        connection: An open connection.
        transaction_id: The row.

    Returns:
        A tuple of (amount in cents, currency).

    Raises:
        ValueError: If there is no such transaction, or it is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id)
    row = connection.execute(
        "SELECT amount_cents, currency FROM transactions WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"no transaction with transaction_id {transaction_id}")
    return int(row["amount_cents"]), row["currency"]


def _blank_to_none(text: str | None) -> str | None:
    """Turn an empty or spaces-only text box into "nothing".

    Args:
        text: What was typed, or None.

    Returns:
        The trimmed text, or None when there is none.
    """
    if text is None or text.strip() == "":
        return None
    return text.strip()


def _pieces_from_lines(receipt_cents: int, lines: list[SplitLine]) -> list[SplitPiece]:
    """Turn checked lines into signed pieces.

    Args:
        receipt_cents: The bank's amount; its sign is applied to every piece.
        lines: Lines that passed `find_line_problems`.

    Returns:
        One piece per line, carrying the old piece's id so links follow.
    """
    sign = -1 if receipt_cents < 0 else 1
    return [
        SplitPiece(
            amount_cents=sign * parse_typed_cents(line.amount_text),
            category=_blank_to_none(line.category),
            notes=_blank_to_none(line.notes),
            for_whom=_blank_to_none(line.for_whom),
            for_people=line.for_people,
            replaces_split_id=line.split_id,
        )
        for line in lines
    ]


def _find_unlisted_categories(
    connection: sqlite3.Connection, transaction_id: int, lines: list[SplitLine]
) -> list[str]:
    """Refuse categories that are not in the list.

    A line that keeps its piece may keep that piece's name: it was typed before
    drop-downs, and saving again must not be blocked by it. New lines use the list.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The row being broken up.
        lines: The lines as typed.

    Returns:
        One message per bad line.
    """
    earlier = {
        row["split_id"]: row["category"]
        for row in connection.execute(
            "SELECT split_id, category FROM transaction_splits"
            " WHERE parent_transaction_id = ?",
            (transaction_id,),
        )
    }
    problems = []
    for number, line in enumerate(lines, start=1):
        name = categories.clean_text(line.category)
        allowed = name is None or name in categories.SPECIAL_CATEGORIES
        # "+ add another" already has its own message.
        kept = name == earlier.get(line.split_id)
        if allowed or kept or categories.is_add_another(line.category):
            continue
        if not categories.is_listed(connection, name):
            problems.append(f"Line {number}: {categories.unlisted_message(name)}")
    return problems


def save_break_up(
    connection: sqlite3.Connection,
    transaction_id: int,
    lines: list[SplitLine],
    opened_version: int,
    now: datetime.datetime | None = None,
) -> list[str]:
    """Check the lines and store them as the receipt's pieces.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The row being broken up.
        lines: The lines as typed.
        opened_version: The history version the window opened.
        now: The save time to record (tests pass a fixed one).

    Returns:
        Plain problem messages. An empty list means the split was saved.

    Raises:
        ValueError: If there is no such transaction.
    """
    # Somebody may have deleted the row while the window was open.
    if deleted_guards.is_deleted(connection, transaction_id):
        return [deleted_guards.DELETED_MESSAGE]
    receipt_cents, _ = receipt_amount(connection, transaction_id)
    problems = find_line_problems(receipt_cents, lines)
    problems += _find_unlisted_categories(connection, transaction_id, lines)
    if problems:
        return problems

    pieces = _pieces_from_lines(receipt_cents, lines)
    try:
        splits.split_transaction(
            connection,
            transaction_id,
            pieces,
            now=now,
            expected_version=opened_version,
        )
    # Somebody named in "For" may have been removed while the window was open.
    except (SplitError, PeopleError) as error:
        return [str(error)]
    return []


def undo_break_up(
    connection: sqlite3.Connection,
    transaction_id: int,
    opened_version: int,
    now: datetime.datetime | None = None,
) -> list[str]:
    """Remove the receipt's pieces so the single row counts again.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The split row.
        opened_version: The history version the window opened.
        now: The time to record (tests pass a fixed one).

    Returns:
        Plain problem messages. An empty list means the split was undone.
    """
    try:
        splits.undo_split(
            connection, transaction_id, now=now, expected_version=opened_version
        )
    except SplitError as error:
        return [str(error)]
    return []
