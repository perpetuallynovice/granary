"""Adding accounts and transactions, and correcting them with overrides.

Raw transaction rows are never edited. A correction (a category, a note, who
it was for, who paid) goes in the `overrides` table instead, so a re-uploaded
bank file can never erase it. All SQL here is parameterized: values are
passed separately with `?`, never pasted into the SQL text.
"""

import datetime
import re
import sqlite3
from collections.abc import Collection

from finance import (
    categories,
    db,
    deleted_guards,
    extra_lists,
    parsers,
    people,
    refund_guards,
)
from finance.money import require_whole_cents
from finance.parsers.common import (
    ACCOUNT_TYPES,
    CHECKING,
    CREDIT_CARD,
    INVESTMENT_KIND,
)

# Whether money coming in is a refund or income. The default depends on the
# account's type (refund on a credit card, income elsewhere); a row can be
# changed with `set_money_in_kind`.
REFUND = "refund"
INCOME = "income"
MONEY_IN_KINDS = (REFUND, INCOME)

# Messages for the Add account form, one per kind of problem. The database's
# own errors (such as "CHECK constraint failed: currency_is_three_capitals")
# do not say which box to fix, so the form checks first and says it plainly.
NAME_EMPTY_MESSAGE = "Name: enter a name for the account."
NAME_USED_MESSAGE = "Name: an account called '{name}' already exists."
BANK_EMPTY_MESSAGE = "Bank: enter the bank's name."
OWNER_MESSAGE = "Owner: choose an owner."
TICK_OWNER_MESSAGE = "Tick at least one owner."
GONE_OWNER_MESSAGE = (
    "Owner: one of these people is not in the household any more. Load the page again."
)
CURRENCY_MESSAGE = "Currency: use three capital letters, such as USD or NZD."
BROKERAGE_TYPE_MESSAGE = (
    "Type: a brokerage account has no type, so leave it on 'Suggested for this format'."
)

# A regular expression is a small pattern language for text. This one means
# exactly three letters from A to Z.
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")

# A row id is digits, or two groups of digits joined by one dash (a piece):
# `9-3` is transaction 9, piece 3. See `format_row_id`.
ROW_ID_PIECE_SEPARATOR = "-"

# The category shown when a row has none. It lives here (not in `queries.py`)
# because `queries.py` imports this module, and `save_correction` below needs
# the name too; defining it in `queries.py` would make a circular import.
# The text itself is written once, in `categories.py`; these are other names
# for the same two values, kept because many modules already import them here.
UNCATEGORIZED_CATEGORY = categories.UNCATEGORIZED_NAME
TRANSFER_CATEGORY = categories.TRANSFER_NAME

# The status of a pair that counts as a transfer. It lives here for the same
# reason: `transfers.py` imports this module, and so do `splits.py` and
# `save_correction` below, which all ask "is this row in a confirmed pair?".
STATUS_CONFIRMED = "confirmed"
_CONFIRMED_PAIR_SQL = (
    "SELECT 1 FROM transfer_pairs WHERE status = ?"
    " AND (out_transaction_id = ? OR in_transaction_id = ?)"
)

# Shown when someone tries to give a paired transfer row a spending category.
PAIRED_ROW_MESSAGE = (
    "This row is part of a transfer. Undo the transfer before changing its category."
)

# The only fields the grid may edit with `save_correction`.
CORRECTABLE_FIELDS = (
    "category",
    "notes",
    "money_in_kind",
    "paid_by",
    "funded_by",
)

# `overrides` and `transaction_splits` also have a column `for_whom` ("shared" or
# "personal"). It could be chosen once; now nothing sets or shows it, and
# every function here leaves a stored value as it is.

# The fields that name a person. They are read by the view from the RECEIPT's
# override, so on a piece they are saved on the parent and every piece follows.
WHO_FIELDS = ("paid_by", "funded_by")

# A "SQL statement" per field, written out in full so a column name is never
# pasted into SQL. An "upsert" inserts a row, or updates it if it exists.
_SET_ROW_CORRECTION_SQL = {
    "category": (
        "INSERT INTO overrides (transaction_id, category) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET category = excluded.category"
    ),
    "notes": (
        "INSERT INTO overrides (transaction_id, notes) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET notes = excluded.notes"
    ),
    "paid_by": (
        "INSERT INTO overrides (transaction_id, paid_by) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET paid_by = excluded.paid_by"
    ),
    "funded_by": (
        "INSERT INTO overrides (transaction_id, funded_by) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET funded_by = excluded.funded_by"
    ),
}
_CLEAR_ROW_CORRECTION_SQL = {
    "category": "UPDATE overrides SET category = NULL WHERE transaction_id = ?",
    "notes": "UPDATE overrides SET notes = NULL WHERE transaction_id = ?",
    "paid_by": "UPDATE overrides SET paid_by = NULL WHERE transaction_id = ?",
    "funded_by": "UPDATE overrides SET funded_by = NULL WHERE transaction_id = ?",
}
_SET_PIECE_CORRECTION_SQL = {
    "category": (
        "UPDATE transaction_splits SET category = ?"
        " WHERE split_id = ? AND parent_transaction_id = ?"
    ),
    "notes": (
        "UPDATE transaction_splits SET notes = ?"
        " WHERE split_id = ? AND parent_transaction_id = ?"
    ),
}

# A cleared piece stores these explicit values instead of NULL. With NULL the
# view would show the whole receipt's older category or note in its place.
_CLEARED_PIECE_VALUES = {
    "category": UNCATEGORIZED_CATEGORY,
    "notes": "",
}


def _check_account_type(account_type: str) -> None:
    """Refuse an account type that is not one of `ACCOUNT_TYPES`.

    Args:
        account_type: The value to check.

    Raises:
        ValueError: If it is unknown; the message lists the allowed types.
    """
    if account_type not in ACCOUNT_TYPES:
        allowed = ", ".join(ACCOUNT_TYPES)
        raise ValueError(
            f"account_type must be one of: {allowed}; got {account_type!r}"
        )


def _is_brokerage_format(export_format: str | None) -> bool:
    """Say whether an export format holds brokerage activity.

    Args:
        export_format: A key from `parsers.FORMATS`, or None.

    Returns:
        True for an investment format; False for a bank format or None.
    """
    if export_format is None:
        return False
    return parsers.get_format(export_format).kind == INVESTMENT_KIND


def _choose_account_type(
    export_format: str | None, account_type: str | None
) -> str | None:
    """Decide the type to store for a new account.

    An explicit type wins; otherwise the format's suggestion; otherwise a
    manual-only account is `checking`. A brokerage account has no type.

    Args:
        export_format: The account's format key, or None.
        account_type: The type the caller asked for, or None.

    Returns:
        The type to store, or None for a brokerage account.

    Raises:
        ValueError: If the type is unknown, or given for a brokerage account.
    """
    if _is_brokerage_format(export_format):
        if account_type is not None:
            raise ValueError("a brokerage account has no account type")
        return None

    if account_type is not None:
        _check_account_type(account_type)
        return account_type

    if export_format is None:
        return CHECKING
    return parsers.get_format(export_format).suggested_account_type


def add_account(
    connection: sqlite3.Connection,
    name: str,
    bank: str,
    owner: str,
    currency: str,
    export_format: str | None = None,
    account_type: str | None = None,
) -> int:
    """Add a bank account or card.

    Args:
        connection: An open connection from `db.connect()`.
        name: A unique account name.
        bank: The bank's name.
        owner: The id of the set of people it belongs to.
        currency: Three upper-case letters, such as `NZD`.
        export_format: The key of the CSV layout this account's files use
            (one of `parsers.FORMATS`, such as `"schwab_checking"`), or
            `None` for a manual-only account that never takes uploads.
        account_type: `credit_card`, `checking`, or `savings`. Left out, it
            is the format's suggestion (a manual-only account is `checking`).
            Existing callers that leave it out keep working.

    Returns:
        The new `account_id`.

    Raises:
        ValueError: If `export_format` is not a known key, or the account
            type is unknown or given for a brokerage account. The message
            lists the allowed values. Nothing is stored.
        sqlite3.IntegrityError: If the owner or currency is invalid.
    """
    # The database does not check format keys (so adding a bank never means
    # rebuilding the table), so we check here, before anything is stored.
    # `get_format` raises a ValueError that lists the known keys.
    if export_format is not None:
        parsers.get_format(export_format)
    chosen_type = _choose_account_type(export_format, account_type)

    cursor = connection.execute(
        "INSERT INTO accounts (name, bank, owner, currency, export_format,"
        " account_type) VALUES (?, ?, ?, ?, ?, ?)",
        (name, bank, owner, currency, export_format, chosen_type),
    )
    return int(cursor.lastrowid)


def set_account_type(
    connection: sqlite3.Connection, account_id: int, account_type: str
) -> None:
    """Change an existing account's type.

    Only the `account_type` column changes. Money coming in on rows without a
    per-row change follows the new type (credit card: refund; else income).

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to change.
        account_type: `credit_card`, `checking`, or `savings`.

    Raises:
        ValueError: If the account does not exist, is a brokerage account, or
            the type is unknown. Nothing is changed.
    """
    row = connection.execute(
        "SELECT export_format FROM accounts WHERE account_id = ?", (account_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"no account with account_id {account_id}")
    if _is_brokerage_format(row["export_format"]):
        raise ValueError("a brokerage account has no account type")
    _check_account_type(account_type)

    connection.execute(
        "UPDATE accounts SET account_type = ? WHERE account_id = ?",
        (account_type, account_id),
    )


def _account_owner(connection: sqlite3.Connection, account_id: int) -> str:
    """Read an account's owner.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        The id of a set of people.

    Raises:
        ValueError: If the account does not exist.
    """
    row = connection.execute(
        "SELECT owner FROM accounts WHERE account_id = ?", (account_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"no account with account_id {account_id}")
    return row["owner"]


def owner_change_warning(
    connection: sqlite3.Connection, account_id: int, owner_ids: Collection[str]
) -> str | None:
    """Say what new owners would change, for the person to confirm first.

    A row's "paid by" is the account's owner unless it was set by hand, and it
    is worked out each time a page is opened. So a new owner moves the whole
    history of the account, not only what comes next.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        owner_ids: The people who were picked. They may own nothing together yet.

    Returns:
        The warning, or None when the owners stay the same.

    Raises:
        ValueError: If the account does not exist, or nobody or an unknown person was
            picked.
    """
    household = people.read_household(connection)
    owner_ids = people.people_or_only_one(household, owner_ids)
    old_owner = _account_owner(connection, account_id)
    problem = owner_problem(household, owner_ids)
    if problem is not None:
        raise ValueError(problem)
    if set(household.members[old_owner]) == set(owner_ids):
        return None
    return (
        "This moves every row of this account"
        f" from {household.name_of(old_owner)} to {household.names_of(owner_ids)},"
        " past months included, so the figures per person will change. Rows whose"
        " Paid by you set by hand stay as they are. A row's place follows its"
        " owner's stays, so places, and categories from a rule for a place, can"
        " change too. A new owner alone leaves income and spending for the whole"
        " household the same, unless a rule for a place files a row as a transfer"
        " or a refund."
    )


def _type_and_format(
    connection: sqlite3.Connection, account_id: int
) -> tuple[str | None, str | None]:
    """Read an account's type and its CSV format.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.

    Returns:
        A tuple `(account_type, export_format)`; either can be None.

    Raises:
        ValueError: If the account does not exist.
    """
    row = connection.execute(
        "SELECT account_type, export_format FROM accounts WHERE account_id = ?",
        (account_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"no account with account_id {account_id}")
    return row["account_type"], row["export_format"]


def type_change_warning(
    connection: sqlite3.Connection, account_id: int, new_type: str | None
) -> str | None:
    """Say what a new account type would change, for the person to confirm first.

    Only the step to or from "Credit card" matters: money coming in is a refund
    on a card and income anywhere else. The view works that out each time, so
    the whole history of the account follows its type.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        new_type: The type that was picked, or None for "keep it".

    Returns:
        The warning, or None when no past total would move.

    Raises:
        ValueError: If the account does not exist.
    """
    old_type, _ = _type_and_format(connection, account_id)
    if new_type is None or (old_type == CREDIT_CARD) == (new_type == CREDIT_CARD):
        return None
    before, after = ("income", "a refund")
    if old_type == CREDIT_CARD:
        before, after = after, before
    return (
        f"Money coming into this account counts as {before} today and will count as"
        f" {after}, past months included, so past income and spending will change."
        " Rows you set to income or refund by hand, and resale money, stay as they"
        " are. Rows in a category that counts as a refund (see the Settings page) may"
        " stay refunds too."
    )


def settings_change_warnings(
    connection: sqlite3.Connection,
    account_id: int,
    owner_ids: Collection[str],
    new_type: str | None,
) -> list[str]:
    """List everything about new account settings that needs a confirmation.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        owner_ids: The people who were picked as owners.
        new_type: The type that was picked, or None for "keep it".

    Returns:
        The owner warning, then the type warning; empty when the change moves
        no past figure.

    Raises:
        ValueError: If the account does not exist, or nobody or an unknown person was
            picked.
    """
    warnings = [
        owner_change_warning(connection, account_id, owner_ids),
        type_change_warning(connection, account_id, new_type),
    ]
    return [warning for warning in warnings if warning is not None]


def owner_problem(
    household: people.Household, owner_ids: Collection[str]
) -> str | None:
    """Say what is wrong with the people picked as owners.

    Args:
        household: The people.
        owner_ids: Who was picked.

    Returns:
        The sentence for the screen, or None when they can own an account. From three
        people on there are tick boxes instead of a menu.
    """
    if owner_ids and all(household.is_person(one) for one in owner_ids):
        return None
    # Another window may have removed somebody while this form was open. With a menu,
    # "choose an owner" already says what to do; a box that is ticked needs the reason.
    if owner_ids and people.can_tick_people(household):
        return GONE_OWNER_MESSAGE
    return people.choose_somebody_text(household, OWNER_MESSAGE, TICK_OWNER_MESSAGE)


def is_type_missing(
    connection: sqlite3.Connection, account_id: int, new_type: str | None
) -> bool:
    """Say whether an account would be left without a type it should have.

    An empty type means "Brokerage", so it is right for a brokerage format only.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account.
        new_type: The type that was picked, or None for none.

    Returns:
        True when a bank account has no type and none was picked.

    Raises:
        ValueError: If the account does not exist.
    """
    old_type, export_format = _type_and_format(connection, account_id)
    if _is_brokerage_format(export_format):
        return False
    return old_type is None and new_type is None


def set_account_settings(
    connection: sqlite3.Connection,
    account_id: int,
    owner: str,
    is_long_term: bool,
    account_type: str | None = None,
) -> None:
    """Change an account's owner, long-term mark and type, all in one step.

    Only these three columns change; no row of the account is touched. One
    UPDATE saves them, so they are stored together or not at all.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to change.
        owner: The id of the set of people it belongs to.
        is_long_term: True for money meant for later, such as a Roth.
        account_type: `credit_card`, `checking` or `savings`; None keeps the
            type the account has.

    Raises:
        ValueError: If the account does not exist, the owner or type is
            unknown, or a brokerage account is given a type. Nothing is
            changed.
    """
    household = people.read_household(connection)
    if not household.knows(owner):
        allowed = ", ".join(household.owner_ids)
        raise ValueError(f"owner must be one of: {allowed}; got {owner!r}")
    _, export_format = _type_and_format(connection, account_id)
    if account_type is not None:
        if _is_brokerage_format(export_format):
            raise ValueError("a brokerage account has no account type")
        _check_account_type(account_type)

    # COALESCE gives the first value that is not empty, so a missing new type
    # leaves the stored one as it is.
    connection.execute(
        "UPDATE accounts SET owner = ?, is_long_term = ?,"
        " account_type = COALESCE(?, account_type) WHERE account_id = ?",
        (owner, 1 if is_long_term else 0, account_type, account_id),
    )


def add_account_for(
    connection: sqlite3.Connection,
    name: str,
    bank: str,
    owner_ids: Collection[str],
    currency: str,
    export_format: str | None = None,
    account_type: str | None = None,
) -> int:
    """Add an account that belongs to these people.

    Their set is made if it is missing, in the same transaction as the account. So a
    refused account leaves nothing behind.

    Args:
        connection: An open connection from `db.connect()`.
        name: See `add_account`, like all others.
        bank: The bank's name.
        owner_ids: The ids of one or more people. In a household of one it may be
            empty: the account belongs to that person.
        currency: Three upper-case letters.
        export_format: The CSV layout, or None.
        account_type: The type, or None for the usual one.

    Returns:
        The new `account_id`.

    Raises:
        ValueError: For nobody, an unknown person, or what `add_account` refuses.
        sqlite3.IntegrityError: If the name or the currency is refused.
    """
    with db.write_transaction(connection):
        household = people.read_household(connection)
        owner_ids = people.people_or_only_one(household, owner_ids)
        owner = people.ensure_set(connection, owner_ids)
        return add_account(
            connection, name, bank, owner, currency, export_format, account_type
        )


def save_settings_for(
    connection: sqlite3.Connection,
    account_id: int,
    owner_ids: Collection[str],
    is_long_term: bool,
    account_type: str | None = None,
) -> None:
    """Change an account's owners, long-term mark and type, all or nothing.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account to change.
        owner_ids: The ids of one or more people. Their set is made if it is missing.
            In a household of one it may be empty, as for a new account.
        is_long_term: See `set_account_settings`.
        account_type: The type; None keeps the one the account has.

    Raises:
        ValueError: For nobody, an unknown person, or what `set_account_settings`
            refuses. Nothing is changed.
    """
    with db.write_transaction(connection):
        household = people.read_household(connection)
        owner_ids = people.people_or_only_one(household, owner_ids)
        owner = people.ensure_set(connection, owner_ids)
        set_account_settings(connection, account_id, owner, is_long_term, account_type)


def add_transaction(
    connection: sqlite3.Connection,
    account_id: int,
    txn_date: datetime.date,
    amount_cents: int,
    currency: str,
    description: str,
    source: str = "manual",
    upload_id: int | None = None,
) -> int:
    """Add one transaction exactly as given. Identical rows are never merged.

    Args:
        connection: An open connection from `db.connect()`.
        account_id: The account it belongs to.
        txn_date: A `datetime.date` (not text).
        amount_cents: Whole cents; negative is money out.
        currency: Three upper-case letters; may differ from the account's.
        description: The bank's description text.
        source: `manual` or `bank`.
        upload_id: The upload it came from (bank rows only).

    Returns:
        The new `transaction_id`.

    Raises:
        TypeError: If the amount is not whole cents or the date is not a date.
        sqlite3.IntegrityError: If the database refuses the row.
    """
    require_whole_cents(amount_cents, "amount_cents")
    if type(txn_date) is not datetime.date:
        raise TypeError(f"txn_date must be a datetime.date, got {txn_date!r}")

    cursor = connection.execute(
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            account_id,
            upload_id,
            txn_date.isoformat(),
            amount_cents,
            currency,
            description,
            source,
        ),
    )
    return int(cursor.lastrowid)


def set_override(
    connection: sqlite3.Connection,
    transaction_id: int,
    category: str | None = None,
    notes: str | None = None,
    for_whom: str | None = None,
    paid_by: str | None = None,
) -> None:
    """Create or replace the one override for a transaction.

    The four fields below are replaced, so a value left as `None` means "no
    correction", even if an earlier override set it. The refund/income change
    (`money_in_kind`) and the `funded_by` choice are left alone; use
    `set_money_in_kind` and `save_correction` for those.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction being corrected.
        category: A category name, or `None`.
        notes: Free text, or `None`.
        for_whom: `shared`, `personal`, or `None`.
        paid_by: The id of a set of people, or `None`.
    """
    deleted_guards.refuse_deleted(connection, transaction_id)
    # "Upsert": insert, or if this transaction already has an override,
    # overwrite all four columns.
    connection.execute(
        "INSERT INTO overrides (transaction_id, category, notes, for_whom, paid_by)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET"
        " category = excluded.category, notes = excluded.notes,"
        " for_whom = excluded.for_whom, paid_by = excluded.paid_by",
        (transaction_id, category, notes, for_whom, paid_by),
    )


def remove_override(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Delete a transaction's override, restoring the defaults.

    This removes every correction on the row, including its refund/income
    change, its `funded_by` and its own list of extra categories.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction whose override to remove.

    Returns:
        True if an override existed, False if there was nothing to remove.
    """
    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id)
        # The list goes first: the mark saying it counts is on the override. A
        # piece's own list belongs to the piece and stays.
        extra_lists.clear_hand_list(connection, transaction_id, None)
        cursor = connection.execute(
            "DELETE FROM overrides WHERE transaction_id = ?", (transaction_id,)
        )
    return cursor.rowcount > 0


def set_money_in_kind(
    connection: sqlite3.Connection, transaction_id: int, kind: str | None
) -> None:
    """Say whether one row's incoming money is a refund or income.

    By default money in is a refund on a credit card and income elsewhere. A
    row linked to an item as a `sale` is always income, whatever is set here.
    Only this one field changes; the row's category, notes, and other
    corrections are left as they are, so a grid can save a single cell.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction to change.
        kind: `refund`, `income`, or `None` to return the row to its default.

    Raises:
        ValueError: If `kind` is not one of `MONEY_IN_KINDS` or None. Nothing
            is stored.
    """
    deleted_guards.refuse_deleted(connection, transaction_id)
    if kind is None:
        # Clearing must not create an empty override row, so it only updates
        # an override that already exists.
        connection.execute(
            "UPDATE overrides SET money_in_kind = NULL WHERE transaction_id = ?",
            (transaction_id,),
        )
        return

    if kind not in MONEY_IN_KINDS:
        allowed = ", ".join(MONEY_IN_KINDS)
        raise ValueError(f"kind must be one of: {allowed}; got {kind!r}")

    # A one-column "upsert": insert, or if an override exists, set only this.
    connection.execute(
        "INSERT INTO overrides (transaction_id, money_in_kind) VALUES (?, ?)"
        " ON CONFLICT (transaction_id) DO UPDATE SET"
        " money_in_kind = excluded.money_in_kind",
        (transaction_id, kind),
    )


def format_row_id(transaction_id: int, split_id: int | None) -> str:
    """Write the short text id of a row or a receipt piece.

    Every screen that lists rows (the Transactions and Review grids, and the
    list Claude reads) uses this one format, so an id made on one screen can
    be read on any other.

    Args:
        transaction_id: The bank row's id (for a piece, the receipt's id).
        split_id: The piece's id, or None for a whole row.

    Returns:
        `123` for a whole row, `123-45` for piece 45 of row 123.
    """
    if split_id is None:
        return str(transaction_id)
    return f"{transaction_id}{ROW_ID_PIECE_SEPARATOR}{split_id}"


def is_whole_number_text(text: str) -> bool:
    """Say whether text is one or more plain digits (no sign, no spaces).

    `str.isdigit()` is also True for digits of other alphabets (such as
    full-width "２"), which `int()` would accept; `isascii()` rules them out.

    Args:
        text: The text to test.

    Returns:
        True for text such as `812`.
    """
    return text.isascii() and text.isdigit()


def parse_row_id(row_id: str) -> tuple[int, int | None]:
    """Read a row id made by `format_row_id` (its inverse).

    Args:
        row_id: Text such as `123` or `123-45`.

    Returns:
        `(transaction_id, split_id)`; the second is None for a whole row.

    Raises:
        ValueError: If the text is anything else (`x`, `1-2-3`, `-4`, an empty
            text, spaces, a trailing dash).
    """
    parts = str(row_id).split(ROW_ID_PIECE_SEPARATOR)
    if len(parts) > 2:
        raise ValueError(f"'{row_id}' is not a row id.")
    for part in parts:
        if not is_whole_number_text(part):
            raise ValueError(f"'{row_id}' is not a row id.")
    if len(parts) == 1:
        return int(parts[0]), None
    return int(parts[0]), int(parts[1])


def _check_correctable_field(field: str) -> None:
    """Refuse any field the grid is not allowed to edit.

    Args:
        field: The field name from the grid.

    Raises:
        ValueError: If it is not in `CORRECTABLE_FIELDS`.
    """
    if field not in CORRECTABLE_FIELDS:
        allowed = ", ".join(CORRECTABLE_FIELDS)
        raise ValueError(f"field must be one of: {allowed}; got {field!r}")


def _save_row_correction(
    connection: sqlite3.Connection,
    transaction_id: int,
    field: str,
    value: str | None,
) -> None:
    """Save one field of a whole row's override, touching nothing else."""
    if value is None:
        # Clearing only updates an existing override; it never creates an
        # empty one.
        connection.execute(_CLEAR_ROW_CORRECTION_SQL[field], (transaction_id,))
        return
    connection.execute(_SET_ROW_CORRECTION_SQL[field], (transaction_id, value))


def _save_piece_correction(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int,
    field: str,
    value: str | None,
) -> None:
    """Save one field of one piece of a split receipt.

    Raises:
        ValueError: If the piece does not belong to the transaction.
    """
    stored_value = _CLEARED_PIECE_VALUES[field] if value is None else value
    cursor = connection.execute(
        _SET_PIECE_CORRECTION_SQL[field], (stored_value, split_id, transaction_id)
    )
    if cursor.rowcount == 0:
        raise ValueError("that piece does not belong to that transaction")


class PairedRowError(ValueError):
    """A category change was refused because the row is in a transfer pair."""


class LinkedRefundError(ValueError):
    """An edit was refused because the refund takes that value from its purchase."""


def is_in_confirmed_pair(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a bank row is one half of a confirmed transfer pair.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row to check.

    Returns:
        True if a confirmed pair holds this row (on either side).
    """
    found = connection.execute(
        _CONFIRMED_PAIR_SQL, (STATUS_CONFIRMED, transaction_id, transaction_id)
    ).fetchone()
    return found is not None


def _refuse_category_on_paired_row(
    connection: sqlite3.Connection, transaction_id: int, cleaned_value: str | None
) -> None:
    """Refuse a spending category on a row that is in a confirmed transfer pair.

    A hand category comes before a transfer in the view's order, so it would
    leave the pair half spending: one side a transfer, the other a purchase.
    Clearing the category, or typing `transfer`, is still allowed.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row being edited.
        cleaned_value: The new category after cleaning (None means cleared).

    Raises:
        PairedRowError: If the row is paired and the value is a real category.
    """
    if cleaned_value is None or cleaned_value == TRANSFER_CATEGORY:
        return
    if is_in_confirmed_pair(connection, transaction_id):
        raise PairedRowError(PAIRED_ROW_MESSAGE)


def _require_piece_of(
    connection: sqlite3.Connection, transaction_id: int, split_id: int
) -> None:
    """Refuse a piece that does not belong to the transaction.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row (the parent).
        split_id: The piece that must be one of its pieces.

    Raises:
        ValueError: If the piece belongs to a different transaction.
    """
    found = connection.execute(
        "SELECT 1 FROM transaction_splits"
        " WHERE split_id = ? AND parent_transaction_id = ?",
        (split_id, transaction_id),
    ).fetchone()
    if found is None:
        raise ValueError("that piece does not belong to that transaction")


def _check_who_value(
    connection: sqlite3.Connection, field: str, value: str | None
) -> None:
    """Refuse a value a "who" field may not hold.

    A payer or a funder is one single person, so a set of several is refused here as
    well: the drop-down does not offer it, but the screen is never trusted.

    Args:
        connection: An open connection.
        field: `paid_by` or `funded_by`.
        value: The cleaned value, or None to clear it (always allowed).

    Raises:
        ValueError: If the value is not one of the field's allowed choices.
    """
    if value is None:
        return
    allowed = people.read_household(connection).person_ids
    if value not in allowed:
        raise ValueError(f"{field} must be one of: {', '.join(allowed)}")


def _save_money_in_kind_correction(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    value: str | None,
) -> None:
    """Save the refund-or-income choice for a money-in row.

    The view reads the choice from the whole receipt, so for a piece the
    choice is stored on the parent transaction and every piece follows it. The
    grid hides this editor on money-out rows, but that is only a convenience;
    this check is the guarantee.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row (the parent for a piece).
        split_id: The piece, or None for a whole row.
        value: `refund` or `income`, or None to go back to the account default.

    Raises:
        ValueError: If the value is not allowed, the row is money out, or the
            piece does not belong to the transaction. Nothing is stored.
    """
    if value is None:
        set_money_in_kind(connection, transaction_id, None)
        return
    if value not in MONEY_IN_KINDS:
        allowed = ", ".join(MONEY_IN_KINDS)
        raise ValueError(f"money_in_kind must be one of: {allowed}")

    row = connection.execute(
        "SELECT amount_cents FROM transactions WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None or row["amount_cents"] <= 0:
        raise ValueError("only money coming in can be a refund or income")
    if split_id is not None:
        _require_piece_of(connection, transaction_id, split_id)
    set_money_in_kind(connection, transaction_id, value)


def _save_who_correction(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    field: str,
    value: str | None,
) -> None:
    """Save `paid_by` or `funded_by` for a row or a piece.

    The value is checked before anything is written. On a piece it is saved on the
    parent's override (after checking the piece belongs to it), so every piece of
    the receipt follows.

    Raises:
        ValueError: If the value is not allowed, or the piece does not belong
            to the transaction. Nothing is stored.
    """
    _check_who_value(connection, field, value)
    if split_id is not None:
        _require_piece_of(connection, transaction_id, split_id)
    _save_row_correction(connection, transaction_id, field, value)


def _refuse_unlisted_category(
    connection: sqlite3.Connection, category: str | None
) -> None:
    """Refuse a category that is not in the list, before anything is written.

    Clearing (None), `transfer`, and `uncategorized` are always allowed.

    Args:
        connection: An open connection from `db.connect()`.
        category: The cleaned category value.

    Raises:
        ValueError: With the screen message, if the category is not allowed.
    """
    if category is None or category in categories.SPECIAL_CATEGORIES:
        return
    if not categories.is_listed(connection, category):
        raise ValueError(categories.unlisted_message(category))


def store_category(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    category: str | None,
) -> None:
    """Store a checked category as the hand choice of a row or piece.

    Choosing one of the row's extra categories swaps the two: the old primary takes
    the chosen one's place in the list.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row (the parent for a piece).
        split_id: The piece, or None for a whole row.
        category: The category, already checked against the list; None clears it.

    Raises:
        PairedRowError: If the whole row is in a confirmed transfer pair and the
            category is a real one.
        ValueError: If the piece does not belong to the transaction.
    """
    before = extra_lists.read_shown(connection, transaction_id, split_id)
    if split_id is None:
        _refuse_category_on_paired_row(connection, transaction_id, category)
        _save_row_correction(connection, transaction_id, "category", category)
    else:
        _save_piece_correction(
            connection, transaction_id, split_id, "category", category
        )
    if before is not None and category in before.extras:
        extras = extra_lists.swapped(
            connection, before.primary, before.extras, category
        )
        extra_lists.store_hand_list(connection, transaction_id, split_id, extras)


def read_hand_category(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> str | None:
    """Read the category chosen by hand on exactly this row or piece.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row (the parent for a piece).
        split_id: The piece, or None for a whole row.

    Returns:
        The stored name, or None when nothing was chosen here (a rule or
        something else then decides what the row shows).
    """
    if split_id is None:
        found = connection.execute(
            "SELECT category FROM overrides WHERE transaction_id = ?",
            (transaction_id,),
        ).fetchone()
    else:
        found = connection.execute(
            "SELECT category FROM transaction_splits"
            " WHERE split_id = ? AND parent_transaction_id = ?",
            (split_id, transaction_id),
        ).fetchone()
    return None if found is None else found["category"]


def restore_hand_category(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    category: str | None,
) -> None:
    """Put a row's hand-chosen category back exactly as it was, for Undo.

    Unlike an edit, "nothing" is stored as nothing on a piece too, so the piece
    goes back to what decided it before.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row (the parent for a piece).
        split_id: The piece, or None for a whole row.
        category: The earlier hand choice, or None for no hand choice.
    """
    if split_id is None:
        _save_row_correction(connection, transaction_id, "category", category)
        return
    connection.execute(
        "UPDATE transaction_splits SET category = ?"
        " WHERE split_id = ? AND parent_transaction_id = ?",
        (category, split_id, transaction_id),
    )


def has_override(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether a row has any stored corrections yet.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row.

    Returns:
        True when the row has an `overrides` entry.
    """
    found = connection.execute(
        "SELECT 1 FROM overrides WHERE transaction_id = ?", (transaction_id,)
    ).fetchone()
    return found is not None


def drop_empty_override(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Delete a row's `overrides` entry if it no longer holds anything.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The bank row.
    """
    connection.execute(
        "DELETE FROM overrides WHERE transaction_id = ? AND category IS NULL"
        " AND notes IS NULL AND for_whom IS NULL AND paid_by IS NULL"
        " AND funded_by IS NULL AND money_in_kind IS NULL AND place_id IS NULL"
        " AND omit_from_map IS NULL AND extras_by_hand = 0 AND for_people IS NULL"
        " AND gift_for IS NULL",
        (transaction_id,),
    )


def save_correction(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int | None,
    field: str,
    value: str | None,
) -> None:
    """Save one grid edit: category, note, refund/income, or who it concerns.

    Every other correction is left exactly as it was. The raw bank row is
    never written.

    A whole row's edit goes to its `overrides` entry. A piece's edit goes to
    that piece's own column, except `paid_by`, `funded_by`, and
    `money_in_kind`, which are saved on the parent's override so every piece
    follows. Clearing a piece stores `uncategorized` (or empty notes) instead
    of NULL, so the whole receipt's older text cannot show through.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The bank row being edited (the parent for a piece).
        split_id: The piece, or None for a whole row.
        field: `category`, `notes`, `money_in_kind`, `paid_by`, or `funded_by`.
        value: The new text. None, empty, or spaces only clears it. For
            `money_in_kind` it must be `refund` or `income` (clearing returns
            the row to its account's default); `paid_by` and `funded_by` accept
            the id of one person
            (never a set of several). Clearing `paid_by` returns to the account's
            owner, and clearing `funded_by` returns to the payer.

    Raises:
        PairedRowError: (a `ValueError`) If the row is in a confirmed transfer
            pair and `field` is `category` with a value other than `transfer`.
        DeletedRowError: (a `ValueError`) If the row is deleted.
        LinkedRefundError: (a `ValueError`) If the row is a refund linked to its
            purchase and takes this field from there. Its notes stay its own.
        ValueError: If `field` is not correctable, the piece does not
            belong to the transaction, or (for `category`) the name is not in
            the category list. Nothing is stored.
        sqlite3.Error: Passed through (for example a locked database, or an
            unknown `transaction_id`).
    """
    _check_correctable_field(field)
    cleaned_value = categories.clean_text(value)
    if field == "category":
        _refuse_unlisted_category(connection, cleaned_value)

    with db.write_transaction(connection):
        deleted_guards.refuse_deleted(connection, transaction_id)
        # Checked inside the transaction, so another window cannot link the row between
        # the check and the save.
        refusal = refund_guards.refusal_for_edit(
            connection, (transaction_id, split_id), field
        )
        if refusal is not None:
            raise LinkedRefundError(refusal)
        if field == "money_in_kind":
            _save_money_in_kind_correction(
                connection, transaction_id, split_id, cleaned_value
            )
            return
        if field in WHO_FIELDS:
            _save_who_correction(
                connection, transaction_id, split_id, field, cleaned_value
            )
            return
        if field == "category":
            store_category(connection, transaction_id, split_id, cleaned_value)
            return
        if split_id is None:
            _save_row_correction(connection, transaction_id, field, cleaned_value)
        else:
            _save_piece_correction(
                connection, transaction_id, split_id, field, cleaned_value
            )


def find_account_problems(
    connection: sqlite3.Connection,
    name: str,
    bank: str,
    owner_ids: Collection[str],
    currency: str,
    export_format: str | None,
    account_type: str | None,
) -> list[str]:
    """Check the Add account form and say what is wrong, in plain words.

    Never writes anything. `add_account` still checks everything again; these
    checks exist so each message can name the box to fix.

    Args:
        connection: An open connection from `db.connect()`.
        name: The account name as typed.
        bank: The bank name as typed.
        owner_ids: The people chosen as owners; may be empty.
        currency: The currency as typed.
        export_format: The chosen format key, or None for manual only.
        account_type: The chosen type, or None for "suggested".

    Returns:
        One message per problem in form order, or an empty list.
    """
    problems = []
    problems.extend(_name_problems(connection, name))
    if bank.strip() == "":
        problems.append(BANK_EMPTY_MESSAGE)
    household = people.read_household(connection)
    owner_ids = people.people_or_only_one(household, owner_ids)
    wrong_owner = owner_problem(household, owner_ids)
    if wrong_owner is not None:
        problems.append(wrong_owner)
    if CURRENCY_PATTERN.fullmatch(currency.strip()) is None:
        problems.append(CURRENCY_MESSAGE)
    if account_type is not None and _is_brokerage_format(export_format):
        problems.append(BROKERAGE_TYPE_MESSAGE)
    return problems


def add_account_from_form(
    connection: sqlite3.Connection,
    name: str,
    bank: str,
    owner_ids: Collection[str],
    currency: str,
    export_format: str | None,
    account_type: str | None,
) -> list[str]:
    """Check the Add account form, then save the account if nothing is wrong.

    This is the one place the form's text is trimmed and checked, so the
    page only passes the boxes' values along (like `rules.add_rule`).

    Args:
        connection: An open connection from `db.connect()`.
        name: The account name as typed.
        bank: The bank name as typed.
        owner_ids: The people chosen as owners; may be empty.
        currency: The currency as typed.
        export_format: The chosen format key, or None for manual only.
        account_type: The chosen type, or None for "suggested".

    Returns:
        The problems to show, one per box; an empty list means the account
        was added.
    """
    problems = find_account_problems(
        connection, name, bank, owner_ids, currency, export_format, account_type
    )
    if problems:
        return problems

    # `add_account_for` checks everything again; a refusal there (rare, for
    # example a name added a moment ago in another tab) is shown as it is.
    try:
        add_account_for(
            connection,
            name.strip(),
            bank.strip(),
            owner_ids,
            currency.strip(),
            export_format,
            account_type,
        )
    except (ValueError, sqlite3.IntegrityError) as error:
        return [str(error)]
    return []


def _name_problems(connection: sqlite3.Connection, name: str) -> list[str]:
    """Check the account name: given, and not already used.

    Args:
        connection: An open connection from `db.connect()`.
        name: The name as typed.

    Returns:
        Zero or one message.
    """
    trimmed_name = name.strip()
    if trimmed_name == "":
        return [NAME_EMPTY_MESSAGE]

    already_used = connection.execute(
        "SELECT 1 FROM accounts WHERE name = ?", (trimmed_name,)
    ).fetchone()
    if already_used is not None:
        return [NAME_USED_MESSAGE.format(name=trimmed_name)]
    return []
