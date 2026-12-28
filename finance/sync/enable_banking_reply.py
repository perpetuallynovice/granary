"""Reading Enable Banking's replies: no network, no database.

Enable Banking answers in JSON. This module turns each kind of answer into the
app's own small objects, and refuses an answer that is not in the shape Enable
Banking's reference describes. It is never guessed at.

The shapes here come from the published reference, and were checked against
a real reply. Another bank may fill the same fields differently, so it needs its own
sample check before one of its accounts is linked.

Private texts stay out. The holder's name and the account number (IBAN) stand
in the replies, but this module never reads those fields, so they cannot be
stored or shown by mistake. An error names what was wrong and where, never the
value itself.
"""

import contextlib
import datetime
import decimal
import json
import re
import urllib.parse
from dataclasses import dataclass

from finance.parsers import sparkasse
from finance.sync import snapshots
from finance.sync.consents import ConsentAccount
from finance.sync.reply_shapes import (
    AMOUNT_PATTERN,
    CENT_DECIMAL_PLACES,
    ShapeError,
    exact_units,
    is_currency,
    is_text,
)
from finance.sync_rows import SyncedRow

# The service's words for kinds of account, as in `schema.sql`: current,
# card, cash, loan, other and savings accounts.
ACCOUNT_KINDS = ("CACC", "CARD", "CASH", "LOAN", "OTHR", "SVGS")

COUNTRY_PATTERN = re.compile(r"[A-Z]{2}")

# A run of digits this long in a product name could be an account number.
ACCOUNT_NUMBER_PATTERN = re.compile(r"[0-9](?:\s?[0-9]){4,}")

# The kinds of balance, best first. *Booked* counts only finished rows: the
# closing balance (CLBD), else today's so far (ITBD). *Available* is what can be
# spent: today's (ITAV), else the closing one (CLAV).
BOOKED_BALANCE_KINDS = ("CLBD", "ITBD")
AVAILABLE_BALANCE_KINDS = ("ITAV", "CLAV")

# A balance may be dated this many days after today: the bank's clock can
# already be on tomorrow. A date further ahead would look like the newest
# balance for years.
DAYS_AHEAD_ALLOWED = 1

# A row's status: booked, not finished yet, or never going to happen.
BOOKED_STATUS = "BOOK"
PENDING_STATUSES = ("PDNG", "HOLD", "SCHD", "OTHR")
DROPPED_STATUSES = ("CNCL", "RJCT")

# Which way the money went, and the sign the app gives it.
MONEY_OUT, MONEY_IN = "DBIT", "CRDT"
SIGN_FOR_DIRECTION = {MONEY_OUT: -1, MONEY_IN: 1}

# Which date a row was given, for the sample check's counts.
DATE_FROM_NOTE = "purchase time in the note"
DATE_FROM_TRANSACTION = "transaction date"
DATE_FROM_BOOKING = "booking date"

# The groups of payments the sample check counts dates for.
PAYMENT_GROUP_CARD = "on card payments"
PAYMENT_GROUP_OTHER = "on other payments"
PAYMENT_GROUP_UNKNOWN = "with no kind given"

# What stands in for the text of a row that is not finished. Never stored.
PENDING_TEXT = "pending"

UNREADABLE_MESSAGE = "Enable Banking's reply is not in the expected shape"


class ReplyError(Exception):
    """A reply was refused. Its message holds no value from the reply."""


class MissingReferenceError(ReplyError):
    """A booked row has no lasting reference number.

    It has its own class because the Sync & upload page says exactly this:
    without the number, nothing would stop the same purchase counting twice.
    """


@dataclass(frozen=True)
class Bank:
    """One bank a login can be started for.

    Attributes:
        name: The bank, as the service names it.
        country: Two capital letters.
        longest_consent_seconds: The longest permission the bank gives.
    """

    name: str
    country: str
    longest_consent_seconds: int


@dataclass(frozen=True)
class SessionReply:
    """What a finished login gives, without its private parts.

    Attributes:
        bank_name: The bank.
        country: Two capital letters.
        valid_until: When the permission ends.
        accounts: The accounts it covers.
    """

    bank_name: str
    country: str
    valid_until: datetime.datetime
    accounts: tuple[ConsentAccount, ...]


def _refuse(problem: str) -> ReplyError:
    """Build a refusal from a phrase that holds no value from the reply."""
    return ReplyError(f"{UNREADABLE_MESSAGE}: {problem}.")


def _load_json(text: str) -> object:
    """Parse JSON, or return None.

    `parse_float=decimal.Decimal` keeps a number with a point from ever
    becoming a float (constitution: no floats for money).
    """
    try:
        return json.loads(text, parse_float=decimal.Decimal)
    except ValueError, RecursionError:
        return None


def _load_object(text: str) -> dict:
    """Parse a reply that must be one JSON object.

    Raises:
        ReplyError: Otherwise. Raised outside any `except` block, because a
            JSON error keeps a copy of the whole text it failed on.
    """
    value = _load_json(text)
    if not isinstance(value, dict):
        raise _refuse("it is not a JSON object")
    return value


def _list_in(reply: dict, name: str) -> list:
    """Take a list out of a reply.

    Raises:
        ReplyError: If it is missing or not a list.
    """
    entries = reply.get(name)
    if not isinstance(entries, list):
        raise _refuse(f"it has no list of {name}")
    return entries


def _is_country(value: object) -> bool:
    """Say whether a value is a two-letter country code."""
    return isinstance(value, str) and COUNTRY_PATTERN.fullmatch(value) is not None


# --- banks and the login address ------------------------------------------------


def _read_bank(entry: object) -> Bank | None:
    """Read one bank, or return None when it is the wrong shape."""
    if not isinstance(entry, dict):
        return None
    name, country = entry.get("name"), entry.get("country")
    longest = entry.get("maximum_consent_validity")
    # `True` counts as the number 1 in Python, so it is refused by name.
    is_number = isinstance(longest, int) and not isinstance(longest, bool)
    if not is_text(name) or not _is_country(country) or not is_number or longest <= 0:
        return None
    return Bank(name, country, longest)


def read_banks(text: str) -> list[Bank]:
    """Read the list of banks.

    Args:
        text: The reply text.

    Returns:
        The banks, by name.

    Raises:
        ReplyError: If the list, or any bank in it, is the wrong shape.
    """
    banks = []
    for position, entry in enumerate(_list_in(_load_object(text), "aspsps"), start=1):
        bank = _read_bank(entry)
        if bank is None:
            raise _refuse(f"bank {position} has no name, country or time limit")
        banks.append(bank)
    return sorted(banks, key=lambda bank: bank.name.casefold())


def _is_https_address(value: object) -> bool:
    """Say whether a value is a full HTTPS address."""
    if not isinstance(value, str):
        return False
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def read_login_address(text: str) -> str:
    """Read the address of the bank's login page.

    Args:
        text: The reply text.

    Returns:
        The address. It is shown once and never stored.

    Raises:
        ReplyError: If there is none, or it is not HTTPS.
    """
    address = _load_object(text).get("url")
    if not _is_https_address(address):
        raise _refuse("it has no secure login address")
    return address


# --- the finished login ---------------------------------------------------------


def _label_for(account: dict, position: int) -> str:
    """Name an account by its product, never by its holder or number.

    Args:
        account: One entry of the session's `accounts`.
        position: Its 1-based position, for an account without a product name.

    Returns:
        The product, else the bank's description of it, else "Account 1". A
        text that holds something like an account number is passed over.
    """
    for field in ("product", "details"):
        value = account.get(field)
        if is_text(value) and ACCOUNT_NUMBER_PATTERN.search(value) is None:
            return value.strip()
    return f"Account {position}"


def _read_account(entry: object, position: int) -> ConsentAccount:
    """Read one covered account.

    Raises:
        ShapeError: Naming the field that is wrong.
    """
    if not isinstance(entry, dict):
        raise ShapeError("is not an object")
    if not is_text(entry.get("identification_hash")):
        raise ShapeError("has no lasting ID")
    if not is_text(entry.get("uid")):
        raise ShapeError("has no ID for requests")
    if not is_currency(entry.get("currency")):
        raise ShapeError("has no three-letter currency code")
    if entry.get("cash_account_type") not in ACCOUNT_KINDS:
        raise ShapeError("has a kind the app does not know")
    return ConsentAccount(
        service_account_id=entry["identification_hash"],
        request_id=entry["uid"],
        label=_label_for(entry, position),
        currency=entry["currency"],
        kind=entry["cash_account_type"],
    )


def _read_accounts(entries: list) -> tuple[ConsentAccount, ...]:
    """Read every covered account, or refuse all of them.

    Raises:
        ReplyError: Naming the first bad account by position.
    """
    accounts: list[ConsentAccount] = []
    seen_ids: set[str] = set()
    for position, entry in enumerate(entries, start=1):
        problem = None
        try:
            account = _read_account(entry, position)
        except ShapeError as error:
            problem = str(error)
        if problem is None and account.service_account_id in seen_ids:
            problem = "is in the list twice"
        if problem is not None:
            raise _refuse(f"account {position} {problem}")
        seen_ids.add(account.service_account_id)
        accounts.append(account)
    return tuple(accounts)


def read_time(value: object) -> datetime.datetime | None:
    """Read a date and time that says its time zone.

    Args:
        value: The value from the reply, such as `2027-06-10T09:00:00Z`.

    Returns:
        The moment, or None when it is not such a time.
    """
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(value)
        # Some moments at the far ends of the calendar have no UTC time.
        return moment.astimezone(datetime.UTC) if moment.tzinfo else None
    except ValueError, OverflowError:
        return None


def read_session(text: str) -> SessionReply:
    """Read the answer to a finished login.

    The session's own ID is not read: the app needs it for nothing,
    and what is never read can never leak.

    Args:
        text: The reply text.

    Returns:
        The bank, the end date and the covered accounts (perhaps none).

    Raises:
        ReplyError: If anything needed is the wrong shape.
    """
    reply = _load_object(text)
    bank = reply.get("aspsp")
    if not isinstance(bank, dict) or not is_text(bank.get("name")):
        raise _refuse("it does not name the bank")
    if not _is_country(bank.get("country")):
        raise _refuse("it does not name the bank's country")

    access = reply.get("access")
    valid_until = read_time(
        access.get("valid_until") if isinstance(access, dict) else None
    )
    if valid_until is None:
        raise _refuse("it does not say until when the permission lasts")
    accounts = _read_accounts(_list_in(reply, "accounts"))
    return SessionReply(bank["name"], bank["country"], valid_until, accounts)


# --- balances -------------------------------------------------------------------


def _read_day(value: object, what: str) -> datetime.date:
    """Read a day written as `2026-12-18`.

    Raises:
        ShapeError: If it is not one.
    """
    day = None
    # The length check refuses other ways of writing a date that Python knows.
    if isinstance(value, str) and len(value) == len("2026-12-18"):
        try:
            day = datetime.date.fromisoformat(value)
        except ValueError:
            pass
    if day is None:
        raise ShapeError(f"{what} is not a date")
    return day


def _balance_day(balance: dict, fetched_on: datetime.date) -> datetime.date:
    """Find the day a balance was true.

    Args:
        balance: One entry of `balances`.
        fetched_on: The day it was fetched, used when the bank gives no date.

    Returns:
        `reference_date`, else the UTC day of the last change, else the day it
        was fetched.

    Raises:
        ShapeError: If a date is there but unreadable, or lies in the future.
    """
    day = fetched_on
    if balance.get("reference_date") is not None:
        day = _read_day(balance["reference_date"], "its balance date")
    elif balance.get("last_change_date_time") is not None:
        moment = read_time(balance["last_change_date_time"])
        if moment is None:
            raise ShapeError("its balance time is not a time")
        day = moment.date()
    if day > fetched_on + datetime.timedelta(days=DAYS_AHEAD_ALLOWED):
        raise ShapeError("its balance is dated in the future")
    return day


def _balance_cents(balance: dict, currency: str) -> int:
    """Read a balance's amount, keeping the sign the bank gave it.

    Raises:
        ShapeError: If it is in another currency or not exact cents.
    """
    amount = balance.get("balance_amount")
    if not isinstance(amount, dict):
        raise ShapeError("its balance has no amount")
    if amount.get("currency") != currency:
        raise ShapeError("its balance is not in the account's currency")
    return exact_units(amount.get("amount"), CENT_DECIMAL_PLACES, "its balance")


def _newest_of_kind(
    balances: list, kinds: tuple[str, ...], currency: str, fetched_on: datetime.date
) -> tuple[datetime.date, int] | None:
    """Read the best kind of balance that was sent.

    Args:
        balances: The reply's `balances`.
        kinds: The kinds to accept, best first.
        currency: The account's currency.
        fetched_on: The day of the reply.

    Returns:
        `(day, cents)`, or None when no such kind was sent.

    Raises:
        ShapeError: If it is unreadable, or the bank sent two different ones
            for the same day.
    """
    for kind in kinds:
        found = {
            (_balance_day(entry, fetched_on), _balance_cents(entry, currency))
            for entry in balances
            if entry.get("balance_type") == kind
        }
        if not found:
            continue
        newest_day = max(day for day, _ in found)
        newest = [pair for pair in found if pair[0] == newest_day]
        if len(newest) > 1:
            raise ShapeError("it has two different balances for one day")
        return newest[0]
    return None


def list_balances(text: str) -> list[dict]:
    """Take the list of balances out of a reply.

    Args:
        text: The reply text.

    Returns:
        The entries, not read yet.

    Raises:
        ReplyError: If there is no list of objects.
    """
    entries = _list_in(_load_object(text), "balances")
    if not all(isinstance(entry, dict) for entry in entries):
        raise _refuse("a balance is not an object")
    return entries


def read_balances(
    text: str, currency: str, fetched_on: datetime.date
) -> snapshots.AccountSnapshot:
    """Read an account's booked balance, and the available one if it is sent.

    Args:
        text: The reply text.
        currency: The account's currency.
        fetched_on: The day it was fetched.

    Returns:
        The snapshot. Enable Banking reports no holdings. When there is no
        readable booked balance it holds a problem and no amount: an available
        or expected balance never stands in for a booked one.
    """
    problem = None
    try:
        balances = list_balances(text)
        booked = _newest_of_kind(balances, BOOKED_BALANCE_KINDS, currency, fetched_on)
        if booked is None:
            raise ShapeError("no booked balance was sent")
    except (ReplyError, ShapeError) as error:
        problem = snapshots.Problem(snapshots.BALANCE_UNREADABLE, str(error))
    if problem is not None:
        return unreadable_balance(currency, problem.detail)

    # The available balance is an extra. When it is unreadable it is left out;
    # the booked one is still good.
    available = None
    with contextlib.suppress(ShapeError):
        available = _newest_of_kind(
            balances, AVAILABLE_BALANCE_KINDS, currency, fetched_on
        )
    return snapshots.AccountSnapshot(
        currency=currency,
        as_of_date=booked[0],
        balance_cents=booked[1],
        available_cents=None if available is None else available[1],
        holdings=None,
    )


def unreadable_balance(currency: str, detail: str) -> snapshots.AccountSnapshot:
    """Build the snapshot of an account whose balance could not be read.

    Args:
        currency: The account's currency.
        detail: Why, as a phrase safe to print.

    Returns:
        A snapshot with one problem, so the Sync & upload page says it is missing.
    """
    problem = snapshots.Problem(snapshots.BALANCE_UNREADABLE, detail)
    return snapshots.AccountSnapshot(currency, None, None, None, None, (problem,))


# --- transactions ---------------------------------------------------------------


@dataclass(frozen=True)
class TransactionPage:
    """One page of an account's transactions.

    Attributes:
        entries: The transactions, not read yet.
        continuation_key: The marker that asks for the next page, or None on
            the last one. An empty page can still have one.
    """

    entries: tuple[object, ...]
    continuation_key: str | None


@dataclass(frozen=True)
class BookedEntry:
    """A booked row, read, before it is known whether its reference is there.

    Attributes:
        row: The row as a sync hands it over (its ID is "" when missing).
        date_rule: Which of the `DATE_FROM_*` rules gave its date.
        bank_day: The day the bank files it under, which is what a range of
            dates is asked by.
    """

    row: SyncedRow
    date_rule: str
    bank_day: datetime.date


def read_transaction_page(text: str) -> TransactionPage:
    """Read one page: its entries and the marker for the next one.

    Args:
        text: The reply text.

    Returns:
        The page.

    Raises:
        ReplyError: If it has no list, or a marker that is not text.
    """
    reply = _load_object(text)
    entries = tuple(_list_in(reply, "transactions"))
    marker = reply.get("continuation_key")
    if marker is not None and not isinstance(marker, str):
        raise _refuse("its page marker is not text")
    return TransactionPage(entries, marker or None)


def _amount_cents(entry: dict, currency: str) -> int:
    """Read a transaction's amount and give it the app's sign.

    Args:
        entry: One transaction.
        currency: The account's currency.

    Returns:
        Whole cents: negative for money out, positive for money in.

    Raises:
        ShapeError: If the direction is unknown, the currency differs, or the
            amount is not exact cents without a sign of its own. Two signs
            could cancel each other out, so a minus is never interpreted.
    """
    direction = entry.get("credit_debit_indicator")
    if not isinstance(direction, str) or direction not in SIGN_FOR_DIRECTION:
        raise ShapeError("does not say whether money went out or came in")
    amount = entry.get("transaction_amount")
    if not isinstance(amount, dict):
        raise ShapeError("has no amount")
    if amount.get("currency") != currency:
        raise ShapeError("is not in the account's currency")

    text = amount.get("amount")
    if not isinstance(text, str) or AMOUNT_PATTERN.fullmatch(text) is None:
        raise ShapeError("has an amount that is not a plain number in text")
    if text.startswith("-"):
        raise ShapeError("has an amount with its own minus sign")
    if len(text.partition(".")[2]) > CENT_DECIMAL_PLACES:
        raise ShapeError("has an amount with more than two decimals")
    cents = exact_units(text, CENT_DECIMAL_PLACES, "its amount")
    return SIGN_FOR_DIRECTION[direction] * cents


def _optional_day(entry: dict, field: str) -> datetime.date | None:
    """Read a date that may be missing.

    Raises:
        ShapeError: If something is there but it is not a date.
    """
    if entry.get(field) is None:
        return None
    return _read_day(entry[field], f"its {field.replace('_', ' ')}")


def payment_group(entry: dict) -> str:
    """Say which group of payments a readable booked row belongs to.

    Only the sample check uses this. `sparkasse.row_day` chooses the date.

    Args:
        entry: One booked transaction that `read_entry` could read.

    Returns:
        One of the `PAYMENT_GROUP_*` words.
    """
    payment_type = _name_in(entry, "bank_transaction_code")
    if not payment_type:
        return PAYMENT_GROUP_UNKNOWN
    if sparkasse.is_card_payment(payment_type):
        return PAYMENT_GROUP_CARD
    return PAYMENT_GROUP_OTHER


def has_timed_note(entry: dict) -> bool:
    """Say whether a readable booked row's note starts with a purchase time."""
    return sparkasse.purchase_date_text(_read_note(entry)) is not None


def days_to_booking(entry: dict) -> int | None:
    """Count the days between a note's purchase time and the booking day.

    If this is at most the duplicate check's window, the row and its CSV twin
    find each other even when one is dated by purchase and one by booking.

    Args:
        entry: One booked transaction that `read_entry` could read.

    Returns:
        The days, never negative, or None when the note does not start with a
        real day or the row has no booking day.
    """
    bought_on = sparkasse.purchase_day(_read_note(entry))
    booking_day = _optional_day(entry, "booking_date")
    if bought_on is None or booking_day is None:
        return None
    return abs((booking_day - bought_on).days)


def has_two_days(entry: dict) -> bool:
    """Say whether a readable booked row's transaction and booking days differ."""
    booking_day = _optional_day(entry, "booking_date")
    transaction_day = _optional_day(entry, "transaction_date")
    return None not in (booking_day, transaction_day) and booking_day != transaction_day


def _choose_dates(
    entry: dict, note: str, payment_type: str
) -> tuple[datetime.date, str, datetime.date]:
    """Work out a row's date the way the bank's CSV does, and the bank's own day.

    Args:
        entry: One transaction.
        note: Its note.
        payment_type: The bank's kind of payment, or "".

    Returns:
        `(the row's date, the DATE_FROM_* rule used, the bank's own day)`.

    Raises:
        ShapeError: If no date can be read.
    """
    booking_day = _optional_day(entry, "booking_date")
    transaction_day = _optional_day(entry, "transaction_date")
    bank_day = booking_day or transaction_day
    if bank_day is None:
        raise ShapeError("has no date")

    # The transaction day only stands in when there is no booking day.
    if booking_day is None:
        return bank_day, DATE_FROM_TRANSACTION, bank_day

    # The same rule as the CSV's, from the same function.
    day = sparkasse.row_day(payment_type, note, booking_day)
    if day == sparkasse.purchase_day(note):
        return day, DATE_FROM_NOTE, bank_day
    return day, DATE_FROM_BOOKING, bank_day


def _read_note(entry: dict) -> str:
    """Join the lines of a row's note with single spaces.

    Raises:
        ShapeError: If the note is not a list of texts.
    """
    lines = entry.get("remittance_information")
    if lines is None:
        return ""
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        raise ShapeError("has a note that is not a list of texts")
    # `split` with no argument also tidies the spaces inside each line.
    return " ".join(" ".join(lines).split())


def _name_in(entry: dict, field: str) -> str:
    """Read the text called `name` or `description` inside a small object.

    Args:
        entry: One transaction.
        field: `creditor`, `debtor` or `bank_transaction_code`.

    Returns:
        The trimmed text, or "" when it was not given.

    Raises:
        ShapeError: If something else is there.
    """
    holder = entry.get(field)
    if holder is None:
        return ""
    if not isinstance(holder, dict):
        raise ShapeError(f"has a {field.replace('_', ' ')} that is not an object")
    key = "description" if field == "bank_transaction_code" else "name"
    text = holder.get(key)
    if text is None:
        return ""
    if not isinstance(text, str):
        raise ShapeError(f"has a {field.replace('_', ' ')} that is not text")
    return text.strip()


def _read_booked(entry: dict, currency: str) -> BookedEntry | None:
    """Read one booked transaction.

    Args:
        entry: One transaction with the status `BOOK`.
        currency: The account's currency.

    Returns:
        The row, or None when it moves no money (the CSV leaves those out too).

    Raises:
        ShapeError: Naming the first thing that is wrong.
    """
    amount_cents = _amount_cents(entry, currency)
    if amount_cents == 0:
        return None

    note = _read_note(entry)
    payment_type = _name_in(entry, "bank_transaction_code")
    row_day, date_rule, bank_day = _choose_dates(entry, note, payment_type)

    # The other party: who was paid, or who paid in.
    payee = _name_in(entry, "creditor" if amount_cents < 0 else "debtor")
    description = sparkasse.join_description(payee, note) or payment_type
    if not description:
        raise ShapeError("has no text at all")

    reference = entry.get("entry_reference")
    row = SyncedRow(
        transaction_id=reference.strip() if is_text(reference) else "",
        txn_date=row_day,
        amount_cents=amount_cents,
        currency=currency,
        description=description,
        is_posted=True,
        bank_category=payment_type,
        booked_on=bank_day,
    )
    return BookedEntry(row, date_rule, bank_day)


def _pending_row(position: int, currency: str, today: datetime.date) -> SyncedRow:
    """Make the stand-in for a row the bank has not finished.

    It is only counted. None of these values is ever stored.
    """
    return SyncedRow(
        transaction_id=f"{PENDING_TEXT}-{position}",
        txn_date=today,
        amount_cents=0,
        currency=currency,
        description=PENDING_TEXT,
        is_posted=False,
    )


def read_entry(entry: object, currency: str) -> tuple[str, BookedEntry | None]:
    """Read one transaction as far as its status asks for.

    Args:
        entry: One entry of a page.
        currency: The account's currency.

    Returns:
        Its status, and the row when it is booked and moves money.

    Raises:
        ShapeError: If the status is unknown, or a booked row is unreadable.
    """
    if not isinstance(entry, dict):
        raise ShapeError("is not an object")
    status = entry.get("status")
    if status == BOOKED_STATUS:
        return status, _read_booked(entry, currency)
    if status in PENDING_STATUSES or status in DROPPED_STATUSES:
        return status, None
    raise ShapeError("has a status the app does not know")


def _add_once(kept: dict[str, SyncedRow], row: SyncedRow) -> None:
    """Keep a row unless the same one is already there.

    A long reply can repeat a row at the edge of two pages.

    Raises:
        ShapeError: If another row has the same reference.
    """
    earlier = kept.setdefault(row.transaction_id, row)
    if earlier != row:
        raise ShapeError("has the reference of a different row")


def read_rows(
    entries: list[object],
    currency: str,
    first_date: datetime.date,
    today: datetime.date,
) -> list[SyncedRow]:
    """Read every transaction of an account, or refuse all of them.

    Args:
        entries: The entries of all its pages, in order.
        currency: The account's currency.
        first_date: The first day that was asked for. A row the bank files
            under an earlier day is left out. A card purchase made earlier but
            booked since is kept: it may never have been seen before.
        today: Today's date, for the stand-ins of pending rows.

    Returns:
        The booked rows, then one stand-in per pending row.

    Raises:
        MissingReferenceError: If a booked row has no lasting reference.
        ReplyError: If anything else about a row is wrong, naming its position.
    """
    booked: dict[str, SyncedRow] = {}
    pending = []
    for position, entry in enumerate(entries, start=1):
        problem = None
        has_reference = True
        try:
            status, found = read_entry(entry, currency)
            if status in PENDING_STATUSES:
                pending.append(_pending_row(position, currency, today))
            if found is None or found.bank_day < first_date:
                continue
            has_reference = bool(found.row.transaction_id)
            if has_reference:
                _add_once(booked, found.row)
        except ShapeError as error:
            problem = f"transaction {position} {error}"
        if problem is not None:
            raise _refuse(problem)
        if not has_reference:
            raise MissingReferenceError(
                f"{UNREADABLE_MESSAGE}: booked transaction {position}"
                " has no lasting reference number."
            )
    return [*booked.values(), *pending]
