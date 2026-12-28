"""Saving a real Enable Banking reply, and saying in counts how it is read.

The reader (`enable_banking_reply.py`) was written from the published reference.
Before it may store a bank's rows, it must be held against a REAL reply, but a real
reply is private: it holds names, account numbers and purchases. So the work is
split in two:

* `save_sample` asks for the last 30 days of every covered account and writes
  the replies, exactly as they came, into one file in `data/bank-files/`. Claude
  is not allowed to read that folder.
* `check_lines` reads such a file and says what the app makes of it, in counts,
  dates and fixed words only. The user can paste that into a conversation.

Nothing here goes into the database except the count of the requests.
"""

import datetime
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from finance import web
from finance.sync import (
    consents,
    enable_banking,
    enable_banking_reply,
    reasons,
    records,
)
from finance.sync.enable_banking_setup import ENABLE_BANKING_LABEL, read_signing_key
from finance.sync.providers import ServiceClient
from finance.sync.reply_shapes import ShapeError

SAMPLE_DAYS = 30
SAMPLE_FILE_NAME = "enable_banking_{day}.json"

# How the service writes a kind of balance. Anything else is not printed,
# because it could be free text.
CODE_PATTERN = re.compile(r"[A-Z]{4}")
UNREADABLE_CODE = "(unreadable)"

NOTHING_TO_SAVE_MESSAGE = (
    "No bank permission is running. Finish a bank login under"
    " Data Management > Connections first."
)
NOTHING_ARRIVED_MESSAGE = "No account could be read. Nothing was saved."
NOT_A_SAMPLE_MESSAGE = "That file is not a saved Enable Banking sample."


class SampleError(Exception):
    """A sample cannot be saved or read. Its message is safe to print."""


# --- saving ---------------------------------------------------------------------


def _ask_for_account(
    client: ServiceClient,
    covered: enable_banking.CoveredAccount,
    start: datetime.date,
    number: int,
) -> dict:
    """Ask for one account's balances and transactions.

    Args:
        client: The counting client.
        covered: The account.
        start: The first day to ask for.
        number: Its number in the file, which stands in for any name or ID.

    Returns:
        The account's entry for the file: the reply texts as they came, and a
        reason code for a part that failed.
    """
    balance = enable_banking.ask_for_balance(client, covered)
    rows = enable_banking.ask_for_rows(client, covered, start)
    return {
        "number": number,
        "currency": covered.account.currency,
        "kind": covered.account.kind,
        "balances": balance.texts[0] if balance.texts else None,
        "balances_problem": balance.reason,
        "transactions": list(rows.texts),
        "transactions_problem": rows.reason,
    }


def fetch_sample(
    connection: sqlite3.Connection,
    today: datetime.date,
    now: datetime.datetime | None = None,
    transport: Callable[[web.ServiceRequest], str] | None = None,
) -> str:
    """Ask for the last 30 days of every account a running permission covers.

    Args:
        connection: An open connection from `db.connect()`.
        today: Today's date.
        now: The current time; tests pass a fixed one.
        transport: What sends the requests; tests pass a fake.

    Returns:
        The text of the sample file.

    Raises:
        SampleError: If no permission is running, or nothing at all arrived.
        Anything in `enable_banking.EXPECTED_ERRORS`.
    """
    client = enable_banking.make_client(
        connection, records.PURPOSE_SAMPLE, now, transport
    )
    signing_key = read_signing_key()
    start = today - datetime.timedelta(days=SAMPLE_DAYS)

    accounts = []
    for consent in consents.list_consents(connection):
        for account in consent.accounts:
            # Looked up again each time: a bank may withdraw its permission
            # while its first account is being read.
            covered = enable_banking.find_covered_account(
                client, account.service_account_id, signing_key
            )
            if isinstance(covered, str) or covered.consent.consent_id != (
                consent.consent_id
            ):
                continue
            accounts.append(_ask_for_account(client, covered, start, len(accounts) + 1))
    if not accounts:
        raise SampleError(NOTHING_TO_SAVE_MESSAGE)
    if not any(entry["balances"] or entry["transactions"] for entry in accounts):
        raise SampleError(NOTHING_ARRIVED_MESSAGE)
    return json.dumps({"service": "enable_banking", "accounts": accounts}, indent=1)


def sample_path(folder: Path, today: datetime.date) -> Path:
    """Name today's sample file."""
    return folder / SAMPLE_FILE_NAME.format(day=today.isoformat())


# --- checking -------------------------------------------------------------------


def _load_accounts(text: str) -> list[dict]:
    """Read the accounts out of a sample file.

    Raises:
        SampleError: If the file is something else. Raised outside the `except`
            block, because a JSON error keeps a copy of the text.
    """
    sample = None
    try:
        sample = json.loads(text)
    except ValueError:
        pass
    accounts = sample.get("accounts") if isinstance(sample, dict) else None
    needed = {"currency", "kind", "balances", "transactions"}
    if not isinstance(accounts, list) or not all(
        isinstance(entry, dict) and needed <= set(entry) for entry in accounts
    ):
        raise SampleError(NOT_A_SAMPLE_MESSAGE)
    return accounts


def _counts_text(counts: Counter) -> str:
    """Write counts in a fixed order, such as "BOOK 12, PDNG 2"."""
    if not counts:
        return "none"
    return ", ".join(f"{name} {counts[name]}" for name in sorted(counts))


def _known_status(entry: object) -> str:
    """Name an entry's status, or "(unreadable)" for one the app does not know."""
    status = entry.get("status") if isinstance(entry, dict) else None
    known = (
        enable_banking_reply.BOOKED_STATUS,
        *enable_banking_reply.PENDING_STATUSES,
        *enable_banking_reply.DROPPED_STATUSES,
    )
    return status if status in known else UNREADABLE_CODE


def _has_own_sign(entry: object) -> bool:
    """Say whether an entry's amount is written with a plus or a minus."""
    amount = entry.get("transaction_amount") if isinstance(entry, dict) else None
    text = amount.get("amount") if isinstance(amount, dict) else None
    return isinstance(text, str) and text.strip().startswith(("+", "-"))


def _date_lines(readable: list[dict]) -> list[str]:
    """Show, per group of payments, where a date could differ from the CSV's.

    A row is dated by the purchase time in its note, else by its booking day.
    The CSV uses the note for the kinds of payment it calls card payments. So
    the days between the two matter: while they are no more than the duplicate
    check's window (5 days), a row is still matched with its CSV twin even if
    the CSV used the other day.

    Args:
        readable: The booked rows that could be read.

    Returns:
        Four lines of counts, with fixed words only.
    """
    group = enable_banking_reply.payment_group
    timed = [group(e) for e in readable if enable_banking_reply.has_timed_note(e)]
    two_days = [group(e) for e in readable if enable_banking_reply.has_two_days(e)]

    # The CSV dates every card payment by its note, so a card payment without a
    # time there would be dated by its booking here and by something else there.
    card_rows = [
        e for e in readable if group(e) == enable_banking_reply.PAYMENT_GROUP_CARD
    ]
    untimed = sum(not enable_banking_reply.has_timed_note(e) for e in card_rows)

    # The longest wait in each group: one long wait is enough to count twice.
    most_days: Counter = Counter()
    for entry in readable:
        days = enable_banking_reply.days_to_booking(entry)
        if days is not None:
            most_days[group(entry)] = max(most_days[group(entry)], days)
    return [
        f"  notes that start with a purchase time: {_counts_text(Counter(timed))}",
        f"  card payments without a purchase time: {untimed}",
        f"  most days from a purchase time to its booking: {_counts_text(most_days)}",
        f"  transaction day is not the booking day: {_counts_text(Counter(two_days))}",
    ]


def _row_lines(entries: list[object], currency: str) -> list[str]:
    """Describe an account's transactions, one by one, in counts.

    Each row is read on its own here, so that one bad row does not hide what
    the others look like.

    Args:
        entries: The transactions of every page.
        currency: The account's currency.

    Returns:
        The lines.
    """
    date_rules: Counter = Counter()
    problems: Counter = Counter()
    days = []
    readable = []
    without_reference = 0
    without_money = 0
    for entry in entries:
        try:
            _, found = enable_banking_reply.read_entry(entry, currency)
        except ShapeError as error:
            problems[str(error)] += 1
            continue
        if found is None:
            # A booked row that reads as nothing moves no money.
            if _known_status(entry) == enable_banking_reply.BOOKED_STATUS:
                without_money += 1
            continue
        date_rules[found.date_rule] += 1
        days.append(found.row.txn_date)
        readable.append(entry)
        if not found.row.transaction_id:
            without_reference += 1

    missing = f"  booked rows without a lasting reference: {without_reference}"
    if without_reference:
        missing += " (a sync would refuse this account's rows)"
    signs = sum(1 for entry in entries if _has_own_sign(entry))
    lines = [
        f"  rows: {_counts_text(Counter(_known_status(entry) for entry in entries))}",
        f"  booked rows of 0.00 (left out, as from the CSV): {without_money}",
        missing,
        f"  amounts with a sign of their own: {signs}",
        f"  booked rows dated: {f'{min(days)} to {max(days)}' if days else 'none'}",
        f"  dates taken from: {_counts_text(date_rules)}",
        *_date_lines(readable),
    ]
    for problem in sorted(problems):
        lines.append(f"  unreadable: {problem} x {problems[problem]}")
    return lines


def _balance_kind_text(balance: dict) -> str:
    """Name one balance's kind and whether it has a date."""
    kind = balance.get("balance_type")
    if not isinstance(kind, str) or CODE_PATTERN.fullmatch(kind) is None:
        kind = UNREADABLE_CODE
    has_date = bool(balance.get("reference_date"))
    return f"{kind} {'with' if has_date else 'without'} a date"


def _balance_lines(entry: dict, today: datetime.date) -> list[str]:
    """Describe an account's balances: which kinds arrived, and the verdict."""
    text = entry["balances"]
    if not isinstance(text, str):
        return [f"  balances: not fetched: {_reason_text(entry, 'balances_problem')}"]
    try:
        kinds = [
            _balance_kind_text(balance)
            for balance in enable_banking_reply.list_balances(text)
        ]
    except enable_banking_reply.ReplyError as error:
        return [f"  balances: REFUSED: {error}"]
    snapshot = enable_banking_reply.read_balances(text, entry["currency"], today)
    verdict = f"ok, dated {snapshot.as_of_date}"
    if snapshot.problems:
        verdict = f"NOT READ: {snapshot.problems[0].detail}"
    return [f"  balances: {', '.join(kinds) or 'none'}", f"  balance: {verdict}"]


def _reason_text(entry: dict, field: str) -> str:
    """Write the app's sentence for a part that could not be fetched."""
    reason = entry.get(field)
    if reason not in reasons.REASON_TEXT:
        return "no reason was saved"
    return reasons.describe(reason, ENABLE_BANKING_LABEL, None)


def _verdict_line(entries: list[object], currency: str, today: datetime.date) -> str:
    """Say what a sync would do with the rows, as one line."""
    try:
        rows = enable_banking_reply.read_rows(
            entries, currency, datetime.date.min, today
        )
    except enable_banking_reply.ReplyError as error:
        return f"  result: REFUSED: {error}"
    return f"  result: ok, {sum(1 for row in rows if row.is_posted)} rows would be read"


def _account_lines(entry: dict, position: int, today: datetime.date) -> list[str]:
    """Describe one account of a sample.

    Args:
        entry: The account's entry in the file.
        position: Its 1-based position.
        today: Today's date.

    Returns:
        The lines. They hold counts, dates and fixed words only.
    """
    currency, kind = str(entry["currency"])[:3], entry["kind"]
    if kind not in enable_banking_reply.ACCOUNT_KINDS:
        kind = UNREADABLE_CODE
    lines = [f"account {position} | {currency} | {kind}"]
    pages = entry["transactions"]
    if not pages:
        lines.append(
            f"  rows: not fetched: {_reason_text(entry, 'transactions_problem')}"
        )
        return [*lines, *_balance_lines(entry, today)]
    try:
        entries = [
            one
            for text in pages
            for one in enable_banking_reply.read_transaction_page(str(text)).entries
        ]
    except enable_banking_reply.ReplyError as error:
        lines.append(f"  rows: REFUSED: {error}")
        return [*lines, *_balance_lines(entry, today)]
    lines.extend(_row_lines(entries, currency))
    lines.append(_verdict_line(entries, currency, today))
    return [*lines, *_balance_lines(entry, today)]


def check_lines(text: str, today: datetime.date) -> list[str]:
    """Say what the app makes of a saved sample.

    Args:
        text: The sample file's text.
        today: Today's date.

    Returns:
        The lines to print: no amount, name, description or ID.

    Raises:
        SampleError: If the file is not a sample.
    """
    lines = []
    for position, entry in enumerate(_load_accounts(text), start=1):
        lines.extend(_account_lines(entry, position, today))
    return lines
