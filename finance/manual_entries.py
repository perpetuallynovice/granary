"""Cash entries and fixes to manual rows.

Some money never touches a bank: a cash sale of a couch, a cash purchase of a
bike. The user types these in. Each one is stored as a MANUAL row
(`source = 'manual'`) in a chosen account, in that account's currency. A
manual row is counted like any other row on its date, is never merged with an
uploaded row, and is never removed by an upload (uploads only ever add bank
rows).

Bank rows stay immutable. Manual rows are different: a typo in a cash entry
should be fixable, so `edit_manual_row` can change a manual row's date, amount
(including whether it is money in or out), and description. The database
refuses edits that would break something else (`schema.sql`'s
`manual_row_edits_are_limited` trigger); the Python checks here run first and
give plain messages. Messages never repeat what was typed.

After a row is added or edited, transfer detection runs again, exactly as
after an upload, because a new or changed row may now match another one.
"""

import datetime
import sqlite3

import pandas as pd

from finance import (
    categories,
    category_jobs,
    db,
    deleted_guards,
    items,
    records,
    refund_guards,
    transfers,
    typed_dates,
)
from finance.money import parse_typed_cents, typed_amount_advice
from finance.records import is_in_confirmed_pair

DIRECTION_IN = "in"
DIRECTION_OUT = "out"
DIRECTIONS = (DIRECTION_IN, DIRECTION_OUT)

EDITABLE_FIELDS = ("txn_date", "amount", "description")
MONEY_OUT_ROLES = (items.PURCHASE, items.COST, items.FEE)

_ENTRY_ACCOUNTS_SQL = (
    "SELECT account_id, name, currency, owner FROM accounts"
    " WHERE account_type IS NOT NULL ORDER BY owner, name"
)


# One fixed statement per editable field: SQL is never built from text.
_EDIT_SQL = {
    "txn_date": "UPDATE transactions SET txn_date = ? WHERE transaction_id = ?",
    "amount": "UPDATE transactions SET amount_cents = ? WHERE transaction_id = ?",
    "description": "UPDATE transactions SET description = ? WHERE transaction_id = ?",
}


class ManualEditError(ValueError):
    """A change to a manual row was refused; nothing changed."""


def list_entry_accounts(connection: sqlite3.Connection) -> pd.DataFrame:
    """List the accounts a cash entry can go into.

    Brokerage accounts are left out (their history is not spending or income);
    manual-only accounts are included.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Columns `account_id`, `name`, `currency`, `owner`, ordered by owner
        then name.
    """
    rows = connection.execute(_ENTRY_ACCOUNTS_SQL).fetchall()
    return pd.DataFrame(
        [dict(row) for row in rows],
        columns=["account_id", "name", "currency", "owner"],
    )


def _read_date(date_text: str | None) -> datetime.date | None:
    """Read the date box's text as a real date.

    Args:
        date_text: What was typed or picked.

    Returns:
        The date, or None when the box is empty or holds no real date.
    """
    try:
        return typed_dates.read_typed_date(date_text)
    except typed_dates.TypedDateError:
        return None


def _read_amount(amount_text: str | None) -> int | None:
    """Read typed money as whole cents.

    Args:
        amount_text: What was typed.

    Returns:
        The amount in cents (signed as typed), or None when it cannot be read
        exactly (letters, more than two decimal places, empty).
    """
    try:
        return parse_typed_cents(amount_text or "")
    except ValueError:
        return None


def _account_currency(
    connection: sqlite3.Connection, account_id: int | None
) -> str | None:
    """Look up the currency of an account that can take cash entries.

    Args:
        connection: An open connection.
        account_id: The chosen account, or None.

    Returns:
        Its currency, or None when it does not exist or is a brokerage account.
    """
    row = connection.execute(
        "SELECT currency FROM accounts WHERE account_id = ?"
        " AND account_type IS NOT NULL",
        (account_id,),
    ).fetchone()
    return None if row is None else row["currency"]


def _amount_problem(amount_text: str | None) -> str | None:
    """Say what is wrong with a typed amount, if anything.

    Args:
        amount_text: What was typed.

    Returns:
        A plain message, or None when the amount is fine.
    """
    advice = typed_amount_advice(amount_text or "")
    if advice:
        return f"Amount: {advice}"
    cents = _read_amount(amount_text)
    if cents is None:
        return "Amount: type a number with at most 2 decimal places, such as 12.50."
    if cents < 0:
        return "Amount: type it without a minus sign and choose Money in or out."
    if cents == 0:
        return "Amount: must be more than 0.00."
    return None


def _item_problem(
    connection: sqlite3.Connection,
    direction: str | None,
    item_id: int | None,
    role: str | None,
) -> str | None:
    """Say what is wrong with the optional item and role, if anything.

    Args:
        connection: An open connection.
        direction: `in` or `out` (or None if not chosen yet).
        item_id: The chosen item, or None for no item.
        role: The chosen role.

    Returns:
        A plain message, or None when they are fine.
    """
    if item_id is None:
        return None
    exists = connection.execute(
        "SELECT 1 FROM items WHERE item_id = ?", (item_id,)
    ).fetchone()
    if exists is None:
        return "Item: that item no longer exists."
    allowed = (items.SALE,) if direction == DIRECTION_IN else MONEY_OUT_ROLES
    if role not in allowed:
        if direction == DIRECTION_IN:
            return "Role: money in is linked as a sale."
        return "Role: choose purchase, cost, or fee for money out."
    return None


def find_manual_entry_problems(
    connection: sqlite3.Connection,
    date_text: str | None,
    account_id: int | None,
    direction: str | None,
    amount_text: str | None,
    description: str | None,
    item_id: int | None,
    role: str | None,
) -> list[str]:
    """List what is wrong with a cash entry, one message per box.

    Args:
        connection: An open connection from `db.connect()`.
        date_text: The date as `YYYY-MM-DD`.
        account_id: The chosen account.
        direction: `in` or `out`.
        amount_text: The amount typed without a sign.
        description: What the entry is.
        item_id: The optional item to link.
        role: The role for that link.

    Returns:
        Plain messages; an empty list means the entry can be saved.
    """
    problems = []
    if _read_date(date_text) is None:
        problems.append("Date: use a real date written like 2026-02-28.")
    if _account_currency(connection, account_id) is None:
        problems.append("Account: choose an account.")
    if direction not in DIRECTIONS:
        problems.append("Money in or out: choose one.")
    amount_problem = _amount_problem(amount_text)
    if amount_problem is not None:
        problems.append(amount_problem)
    if not (description or "").strip():
        problems.append("Description: say what this was.")
    item_problem = _item_problem(connection, direction, item_id, role)
    if item_problem is not None:
        problems.append(item_problem)
    return problems


def _category_problems(
    connection: sqlite3.Connection, category: str | None
) -> list[str]:
    """Say when a typed category is not in the list.

    Args:
        connection: An open connection from `db.connect()`.
        category: The category asked for; empty means none.

    Returns:
        One message, or nothing. `transfer` and `uncategorized` are allowed.
    """
    name = categories.clean_text(category)
    if name is None or name in categories.SPECIAL_CATEGORIES:
        return []
    if categories.is_listed(connection, name):
        return []
    return [categories.unlisted_message(name)]


def add_manual_entry_from_form(
    connection: sqlite3.Connection,
    date_text: str | None,
    account_id: int | None,
    direction: str | None,
    amount_text: str | None,
    description: str | None,
    category: str | None = None,
    notes: str | None = None,
    item_id: int | None = None,
    role: str | None = None,
    now: datetime.datetime | None = None,
) -> list[str]:
    """Check a cash entry and store it as a manual row.

    The row, its category and note (saved as an override), and its item link
    are written in one database transaction. Then transfers are checked again.

    Args:
        connection: An open connection from `db.connect()`.
        date_text: The date as `YYYY-MM-DD`.
        account_id: The chosen account.
        direction: `in` or `out`.
        amount_text: The amount typed without a sign.
        description: What the entry is.
        category: Optional category.
        notes: Optional note.
        item_id: Optional item to link.
        role: The role for that link.
        now: The time recorded on any transfer pair found (tests fix it).

    Returns:
        Plain problem messages. An empty list means it was saved.
    """
    problems = find_manual_entry_problems(
        connection,
        date_text,
        account_id,
        direction,
        amount_text,
        description,
        item_id,
        role,
    )
    if categories.is_add_another(category):
        problems.append(categories.ADD_ANOTHER_MESSAGE)
    else:
        problems += _category_problems(connection, category)
    if problems:
        return problems

    size = _read_amount(amount_text)
    signed = size if direction == DIRECTION_IN else -size
    with db.write_transaction(connection):
        transaction_id = records.add_transaction(
            connection,
            account_id,
            _read_date(date_text),
            signed,
            _account_currency(connection, account_id),
            description.strip(),
        )
        _save_extras(connection, transaction_id, category, notes, item_id, role)
        # A cash entry has no upload number, so this note is how a missed run shows.
        category_jobs.mark_jobs_due(connection)
    transfers.detect_transfers(connection, now)
    # After transfer detection, so a newly paired transfer is left out.
    category_jobs.run_jobs(connection, now)
    return []


def _save_extras(
    connection: sqlite3.Connection,
    transaction_id: int,
    category: str | None,
    notes: str | None,
    item_id: int | None,
    role: str | None,
) -> None:
    """Save a new entry's optional category, note, and item link.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The new row.
        category: Optional category.
        notes: Optional note.
        item_id: Optional item.
        role: The link's role.
    """
    clean_category = (category or "").strip() or None
    clean_notes = (notes or "").strip() or None
    if clean_category or clean_notes:
        records.set_override(
            connection, transaction_id, category=clean_category, notes=clean_notes
        )
    if item_id is not None:
        items.link_transaction(connection, transaction_id, item_id, role)


# ---------------------------------------------------------------------------
# Fixing a manual row
# ---------------------------------------------------------------------------


def _load_manual_row(
    connection: sqlite3.Connection, transaction_id: int
) -> sqlite3.Row:
    """Read a row that is allowed to be edited.

    Args:
        connection: An open connection.
        transaction_id: The row.

    Returns:
        The row's date, amount, currency, and source.

    Raises:
        ManualEditError: If the row does not exist, is a bank row, or is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id, ManualEditError)
    row = connection.execute(
        "SELECT txn_date, amount_cents, currency, source FROM transactions"
        " WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        raise ManualEditError("That row no longer exists.")
    if row["source"] != "manual":
        raise ManualEditError("Rows from a bank file cannot be edited.")
    return row


def _read_edit_amount(value_text: str | None, currency: str) -> int:
    """Read an edited amount such as `-30.00` or `300.00 NZD`.

    Args:
        value_text: What was typed in the grid; a trailing currency code is
            allowed when it is the row's own.
        currency: The row's currency.

    Returns:
        The signed amount in cents.

    Raises:
        ManualEditError: If the text cannot be read, is zero, or names
            another currency.
    """
    amount_text, _, code = (value_text or "").strip().partition(" ")
    if code.strip() and code.strip().upper() != currency:
        raise ManualEditError(f"Amount: this row is in {currency}; keep that currency.")
    advice = typed_amount_advice(amount_text)
    if advice:
        raise ManualEditError(f"Amount: {advice}")
    cents = _read_amount(amount_text)
    if cents is None:
        raise ManualEditError(
            "Amount: type a number with at most 2 decimal places, such as -12.50."
        )
    if cents == 0:
        raise ManualEditError("Amount: must be more than 0.00.")
    return cents


def _check_edit_allowed(
    connection: sqlite3.Connection,
    transaction_id: int,
    field: str,
    old_cents: int,
    new_cents: int | None,
) -> None:
    """Refuse edits that would break a split, a transfer, or a link.

    Args:
        connection: An open connection.
        transaction_id: The row.
        field: `txn_date` or `amount` or `description`.
        old_cents: The row's amount now.
        new_cents: The new amount, for an amount edit.

    Raises:
        ManualEditError: With a plain message if the edit is not allowed.
    """
    in_pair = is_in_confirmed_pair(connection, transaction_id)
    if field in ("txn_date", "amount") and in_pair:
        raise ManualEditError(
            "This row is part of a transfer. Undo the transfer first."
        )
    if field != "amount":
        return

    has_pieces = connection.execute(
        "SELECT 1 FROM transaction_splits WHERE parent_transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if has_pieces is not None and new_cents != old_cents:
        raise ManualEditError("This row is broken up. Undo the break up first.")

    linked = connection.execute(
        "SELECT 1 FROM item_links WHERE transaction_id = ?", (transaction_id,)
    ).fetchone()
    changes_direction = (new_cents > 0) != (old_cents > 0)
    if linked is not None and changes_direction:
        raise ManualEditError(
            "This row is linked to an item. Unlink it before changing "
            "between money in and money out."
        )

    if changes_direction and refund_guards.is_linked(connection, transaction_id):
        raise ManualEditError(
            refund_guards.refusal_for_link(
                connection, transaction_id, refund_guards.FLIP_MESSAGE
            )
        )


def edit_manual_row(
    connection: sqlite3.Connection,
    transaction_id: int,
    field: str,
    value_text: str | None,
) -> None:
    """Fix the date, amount, or description of a manual row.

    Its category, note, item link, and split stay as they are. Afterwards
    transfers are checked again.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The manual row.
        field: `txn_date`, `amount`, or `description`.
        value_text: The new value as typed. An amount is signed (negative is
            money out) and may end with the row's own currency code.

    Raises:
        ManualEditError: With a plain message; nothing changed.
        ValueError: If `field` is not one of `EDITABLE_FIELDS`.
    """
    if field not in EDITABLE_FIELDS:
        raise ValueError(f"field must be one of {EDITABLE_FIELDS}; got {field!r}")
    row = _load_manual_row(connection, transaction_id)

    new_value, new_cents = _read_new_value(field, value_text, row)

    # Pressing Enter in an amount cell without changing it still sends the
    # amount. Nothing changed, so there is nothing to check or save.
    if field == "amount" and new_cents == row["amount_cents"]:
        return
    _check_edit_allowed(
        connection, transaction_id, field, row["amount_cents"], new_cents
    )
    try:
        with db.write_transaction(connection):
            connection.execute(_EDIT_SQL[field], (new_value, transaction_id))
            category_jobs.mark_jobs_due(connection)
    except sqlite3.IntegrityError as error:
        raise ManualEditError("The database refused that change.") from error
    transfers.detect_transfers(connection)
    # After transfer detection, so a newly paired transfer is left out.
    category_jobs.run_jobs(connection)


def _read_new_value(
    field: str, value_text: str | None, row: sqlite3.Row
) -> tuple[object, int | None]:
    """Check and read the new value of an edit.

    Args:
        field: `txn_date`, `amount`, or `description`.
        value_text: What was typed.
        row: The manual row as it is now.

    Returns:
        `(value to store, new amount in cents or None)`.

    Raises:
        ManualEditError: If the value is not allowed.
    """
    if field == "txn_date":
        day = _read_date(value_text)
        if day is None:
            raise ManualEditError("Date: use a real date written like 2026-02-28.")
        return day.isoformat(), None
    if field == "description":
        text = (value_text or "").strip()
        if not text:
            raise ManualEditError("Description: say what this was.")
        return text, None
    cents = _read_edit_amount(value_text, row["currency"])
    return cents, cents
