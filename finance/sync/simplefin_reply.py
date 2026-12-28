"""Reading what SimpleFIN answered, and checking it before anything is stored.

A SimpleFIN reply is one JSON object with three lists:

* `accounts`: one entry per bank account, each with its `id`, `name`,
  `currency`, the `conn_id` of the bank login it belongs to, and usually its
  `transactions`. A transaction has an `id`, an `amount` written as text
  (`"-12.34"`), a `description`, and times in *Unix seconds* (whole seconds
  since 1 January 1970 in *UTC*, the world's reference clock).
* `connections`: one entry per bank login, which is where the bank's name is.
* `errlist`: things that went wrong at SimpleFIN's end.

An account's `balance` and `holdings` are read by `simplefin_balances.py`, which
this module calls for each account.

This module only turns that text into Python values. It touches no network and
no database, so every odd reply can be tested with a string, and a saved reply
can be checked without asking SimpleFIN anything.

The rule throughout: a reply of the wrong shape is refused, never guessed at.
One account's problem refuses that account only; a reply that is not the three
lists at all is refused whole. No message here holds an ID, a description, an
amount or SimpleFIN's own text, because those can be private bank data.
"""

import datetime
import decimal
import json
import re
from dataclasses import dataclass, field

from finance import money
from finance.sync import reasons, simplefin_balances, snapshots
from finance.sync.reply_shapes import (
    AMOUNT_PATTERN,
    CENT_DECIMAL_PLACES,
    ShapeError,
    is_currency,
    is_seconds,
    is_text,
    utc_day,
)
from finance.sync_rows import SyncedRow

REQUIRED_LISTS = ("accounts", "errlist", "connections")

# What a SimpleFIN error code looks like, such as `con.auth`. Anything else is
# not printed, because it could be free text.
ERROR_CODE_PATTERN = re.compile(r"[a-z]+\.[a-z]+")
UNREADABLE_CODE = "(unreadable code)"
UNREADABLE_MESSAGE = "SimpleFIN's reply is not in the expected shape."


class ReplyError(Exception):
    """The whole reply is unreadable. Its message is fixed text."""


@dataclass(frozen=True)
class SimpleFinAccount:
    """One account as the linking screen shows it. No balance.

    Attributes:
        account_id: SimpleFIN's ID for the account.
        name: The account's name at the bank.
        bank: The bank's name, or empty if the reply does not say.
        currency: The three-letter currency code.
    """

    account_id: str
    name: str
    bank: str
    currency: str


@dataclass(frozen=True)
class ReplyAccount:
    """One account's part of a reply, either fully read or fully refused.

    Attributes:
        account_id: SimpleFIN's ID for the account.
        conn_id: The bank login it belongs to.
        currency: The currency code (empty when refused).
        rows: Its transactions, pending ones included (empty when refused).
        refused: True when anything about this part was the wrong shape.
        problem: What was wrong, as a phrase safe to print (empty if nothing).
        snapshot: Its balance and holdings, read apart from the rows, or None
            when the account itself could not be trusted (no ID, name or
            currency, or an ID used twice).
    """

    account_id: str
    conn_id: str
    currency: str
    rows: list[SyncedRow]
    refused: bool
    problem: str = ""
    snapshot: snapshots.AccountSnapshot | None = None


@dataclass(frozen=True)
class ReadReply:
    """A whole reply, read.

    Attributes:
        accounts: Every account part, by SimpleFIN account ID.
        stop_all: A reason code that stops every account, or None.
        account_reasons: SimpleFIN account ID -> a reason code from `errlist`.
    """

    accounts: dict[str, ReplyAccount]
    stop_all: str | None = None
    account_reasons: dict[str, str] = field(default_factory=dict)


def _load_json(text: str) -> object:
    """Parse the text as JSON, or return None.

    `parse_float=decimal.Decimal` means a number with a point never becomes a
    float, even in fields the app ignores (constitution: no floats for money).

    Args:
        text: The reply text.

    Returns:
        The parsed value, or None when the text is not JSON.
    """
    try:
        return json.loads(text, parse_float=decimal.Decimal)
    except ValueError:
        return None


def _load_reply(text: str) -> dict:
    """Parse a reply and check its top level.

    Args:
        text: The reply text.

    Returns:
        The reply, with `accounts`, `errlist` and `connections` all lists.

    Raises:
        ReplyError: Otherwise. Raised outside any `except` block, because a
            JSON error keeps a copy of the whole text it failed on.
    """
    value = _load_json(text)
    if not isinstance(value, dict):
        raise ReplyError(UNREADABLE_MESSAGE)
    for name in REQUIRED_LISTS:
        if not isinstance(value.get(name), list):
            raise ReplyError(UNREADABLE_MESSAGE)
    return value


def row_date(transaction: dict, today: datetime.date) -> datetime.date:
    """Work out a transaction's calendar date.

    Args:
        transaction: One transaction whose times have already been checked.
        today: The date to use for a pending row that has no time at all.

    Returns:
        The UTC day of `transacted_at` (the purchase) when it is given, else
        of `posted`, else `today`.
    """
    moment = transaction.get("transacted_at") or transaction["posted"]
    if not moment:
        return today
    return utc_day(moment)


def _amount_cents(amount: object) -> int:
    """Turn a transaction's amount text into whole cents.

    Args:
        amount: The `amount` value from the reply.

    Returns:
        The signed amount in cents.

    Raises:
        ShapeError: If it is not text, not a plain number, or has more than two
            decimals (it is never rounded).
    """
    if not isinstance(amount, str) or AMOUNT_PATTERN.fullmatch(amount) is None:
        raise ShapeError("has an amount that is not a plain number in text")
    decimals = len(amount.partition(".")[2])
    if decimals > CENT_DECIMAL_PLACES:
        raise ShapeError("has an amount with more than two decimals")
    return money.parse_decimal_text(amount, CENT_DECIMAL_PLACES)


def _check_fields(transaction: object) -> None:
    """Check one transaction's fields, apart from its amount.

    Args:
        transaction: One entry of an account's `transactions`.

    Raises:
        ShapeError: Naming the field that is wrong.
    """
    if not isinstance(transaction, dict):
        raise ShapeError("is not an object")
    if not is_text(transaction.get("id")):
        raise ShapeError("has no ID")
    if not is_seconds(transaction.get("posted")):
        raise ShapeError("has a posted time that is not a time")
    if not is_seconds(transaction.get("transacted_at", 0)):
        raise ShapeError("has a purchase time that is not a time")
    if not isinstance(transaction.get("pending", False), bool):
        raise ShapeError("has a pending mark that is not true or false")
    if not isinstance(transaction.get("description"), str):
        raise ShapeError("has no description text")


def _read_transaction(
    transaction: object, currency: str, today: datetime.date
) -> SyncedRow:
    """Turn one checked transaction into the row a sync hands over.

    Args:
        transaction: One entry of an account's `transactions`.
        currency: The account's currency.
        today: Today's date, for a pending row with no time.

    Returns:
        The row. A row marked pending, or whose posted time is 0, is not
        posted.

    Raises:
        ShapeError: If anything about it is the wrong shape.
    """
    _check_fields(transaction)
    is_pending = transaction.get("pending", False) or transaction["posted"] == 0
    return SyncedRow(
        transaction_id=transaction["id"],
        txn_date=row_date(transaction, today),
        amount_cents=_amount_cents(transaction.get("amount")),
        currency=currency,
        description=transaction["description"],
        is_posted=not is_pending,
    )


def _read_rows(account: dict, today: datetime.date) -> list[SyncedRow]:
    """Read all of one account's transactions, or refuse all of them.

    Args:
        account: One entry of the reply's `accounts`.
        today: Today's date.

    Returns:
        The rows, in the reply's order.

    Raises:
        ShapeError: Naming the first bad transaction by position.
    """
    transactions = account.get("transactions", [])
    if not isinstance(transactions, list):
        raise ShapeError("its transactions are not a list")

    rows = []
    for position, transaction in enumerate(transactions, start=1):
        problem = None
        try:
            rows.append(_read_transaction(transaction, account["currency"], today))
        except ShapeError as error:
            problem = f"transaction {position} {error}"
        if problem is not None:
            raise ShapeError(problem)
    return rows


def _check_account_fields(account: dict) -> None:
    """Check an account's own fields (its ID is checked by the caller).

    Args:
        account: One entry of the reply's `accounts`.

    Raises:
        ShapeError: Naming the field that is wrong.
    """
    if not is_text(account.get("name")):
        raise ShapeError("it has no name")
    if not isinstance(account.get("conn_id"), str):
        raise ShapeError("it has no connection ID")
    if not is_currency(account.get("currency")):
        raise ShapeError("its currency is not a three-letter code")


def _refused(
    account_id: str,
    conn_id: str,
    problem: str,
    snapshot: snapshots.AccountSnapshot | None = None,
) -> ReplyAccount:
    """Build the value for an account part that was refused."""
    return ReplyAccount(
        account_id,
        conn_id,
        "",
        [],
        refused=True,
        problem=problem,
        snapshot=snapshot,
    )


def _read_account(account: object, position: int, today: datetime.date) -> ReplyAccount:
    """Read one account's part of the reply.

    Args:
        account: One entry of the reply's `accounts`.
        position: Its 1-based position, which stands in for a missing ID.
        today: Today's date.

    Returns:
        The part, fully read or marked refused.
    """
    if not isinstance(account, dict) or not is_text(account.get("id")):
        return _refused(f"#{position}", "", "it has no ID")

    conn_id = account.get("conn_id")
    safe_conn_id = conn_id if isinstance(conn_id, str) else ""
    snapshot = None
    try:
        _check_account_fields(account)
        # Read before the rows, so a bad transaction does not cost the balance.
        snapshot = simplefin_balances.read_snapshot(account, today)
        rows = _read_rows(account, today)
    except ShapeError as error:
        return _refused(account["id"], safe_conn_id, str(error), snapshot)
    return ReplyAccount(
        account["id"],
        safe_conn_id,
        account["currency"],
        rows,
        refused=False,
        snapshot=snapshot,
    )


# How SimpleFIN's error codes start. `gen` is about the whole connection to
# SimpleFIN, `con` about one bank login, `act` about one account.
ACCESS_REFUSED_CODE = "gen.auth"
BANK_LOGIN_CODE = "con.auth"
BANK_PROBLEM_PREFIXES = ("con.", "act.")


def _reason_for_code(code: str) -> str | None:
    """Give the app's reason for one error code about a bank or an account.

    Args:
        code: SimpleFIN's code, such as `con.auth`.

    Returns:
        A reason code, or None for a code that stops no single account
        (developer notes such as `gen.api`, and codes the app does not know).
    """
    if code == BANK_LOGIN_CODE:
        return reasons.REASON_BANK_LOGIN_NEEDED
    if code.startswith(BANK_PROBLEM_PREFIXES):
        return reasons.REASON_BANK_TRY_LATER
    return None


def _accounts_named_by(error: dict, accounts: list[ReplyAccount]) -> list[str]:
    """List the SimpleFIN IDs of the accounts one error is about.

    Args:
        error: One `errlist` entry with a `con.` or `act.` code.
        accounts: Every account part of the reply.

    Returns:
        The one account an `act.` error names, or every account of the bank
        login a `con.` error names. An error that names neither is about
        every account in the reply.
    """
    is_about_one_account = error["code"].startswith("act.")
    account_id = error.get("account_id")
    if is_about_one_account and is_text(account_id):
        return [account_id]

    conn_id = error.get("conn_id")
    if not is_about_one_account and is_text(conn_id):
        return [part.account_id for part in accounts if part.conn_id == conn_id]
    return [part.account_id for part in accounts]


def reason_for_errors(
    errlist: list, accounts: list[ReplyAccount]
) -> tuple[str | None, dict[str, str]]:
    """Turn a reply's `errlist` into the app's own reasons.

    Only `code`, `conn_id` and `account_id` are read. Each error also has a
    `msg`, a sentence written by SimpleFIN or the bank. It is never read: it
    could hold anything, and what is never read can never be stored or shown.

    Args:
        errlist: The reply's `errlist`. Entries without a text code are ignored.
        accounts: Every account part of the reply.

    Returns:
        A reason that stops every account (or None), and a map from SimpleFIN
        account ID to the reason that account stops. When an account has two
        reasons, "log in to the bank again" wins, because a person can act on it.
    """
    stop_all = None
    account_reasons: dict[str, str] = {}
    for error in errlist:
        code = error.get("code") if isinstance(error, dict) else None
        if not isinstance(code, str):
            continue
        if code == ACCESS_REFUSED_CODE:
            stop_all = reasons.REASON_ACCESS_TURNED_OFF
        reason = _reason_for_code(code)
        if reason is None:
            continue
        for account_id in _accounts_named_by(error, accounts):
            if account_reasons.get(account_id) != reasons.REASON_BANK_LOGIN_NEEDED:
                account_reasons[account_id] = reason
    return stop_all, account_reasons


def read_reply(text: str, today: datetime.date) -> ReadReply:
    """Read a whole reply to an accounts request.

    Args:
        text: The reply text.
        today: Today's date (only used for a pending row with no time).

    Returns:
        Every account's part, by SimpleFIN account ID, in the reply's order,
        with the reasons from the reply's `errlist`.

    Raises:
        ReplyError: If the text is not JSON with the three required lists.
    """
    reply = _load_reply(text)
    accounts: dict[str, ReplyAccount] = {}
    for position, entry in enumerate(reply["accounts"], start=1):
        part = _read_account(entry, position, today)
        # Two parts with one ID: there is no telling which is the real one.
        if part.account_id in accounts:
            part = _refused(part.account_id, part.conn_id, "its ID appears twice")
        accounts[part.account_id] = part
    stop_all, account_reasons = reason_for_errors(
        reply["errlist"], list(accounts.values())
    )
    return ReadReply(accounts, stop_all, account_reasons)


def _bank_names(connections: list) -> dict[str, str]:
    """Map each bank login's ID to the bank's name.

    Args:
        connections: The reply's `connections`.

    Returns:
        Connection ID -> `org_name`, else `name`. Entries of the wrong shape
        are skipped: a missing bank name is only a missing label.
    """
    names: dict[str, str] = {}
    for entry in connections:
        if not isinstance(entry, dict) or not isinstance(entry.get("conn_id"), str):
            continue
        name = entry.get("org_name") or entry.get("name")
        if isinstance(name, str):
            names[entry["conn_id"]] = name
    return names


def _is_listable(account: object) -> bool:
    """Say whether an account has what the linking screen needs."""
    return (
        isinstance(account, dict)
        and is_text(account.get("id"))
        and is_text(account.get("name"))
        and isinstance(account.get("conn_id"), str)
        and is_currency(account.get("currency"))
    )


def read_account_list(text: str) -> list[SimpleFinAccount]:
    """Read the accounts a reply names, for the linking screen.

    Args:
        text: The reply text.

    Returns:
        One entry per account of the right shape; the others are left out.
        Balances are never read.

    Raises:
        ReplyError: If the text is not JSON with the three required lists.
    """
    reply = _load_reply(text)
    bank_names = _bank_names(reply["connections"])
    return [
        SimpleFinAccount(
            account_id=entry["id"],
            name=entry["name"],
            bank=bank_names.get(entry["conn_id"], ""),
            currency=entry["currency"],
        )
        for entry in reply["accounts"]
        if _is_listable(entry)
    ]


def count_error_codes(text: str) -> dict[str, int]:
    """Count the codes in a reply's `errlist`, for checking a saved reply.

    Args:
        text: The reply text.

    Returns:
        Code -> how many times it appears. A code that does not look like one
        is counted as `UNREADABLE_CODE`; `msg` is never read.

    Raises:
        ReplyError: If the text is not JSON with the three required lists.
    """
    counts: dict[str, int] = {}
    for entry in _load_reply(text)["errlist"]:
        code = entry.get("code") if isinstance(entry, dict) else None
        if not isinstance(code, str) or ERROR_CODE_PATTERN.fullmatch(code) is None:
            code = UNREADABLE_CODE
        counts[code] = counts.get(code, 0) + 1
    return counts
