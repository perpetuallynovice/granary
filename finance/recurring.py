"""Finding monthly charges (subscriptions, rent, phone bills).

How it fits the app: after new rows arrive, `finance/category_jobs.py` calls
`find_stored_series`, which looks at the money-out rows and finds the ones that repeat
about once a month at about the same price, and then `store_series`, which stores
them in the `monthly_charges` table. The view
(`views.sql`) reads that table: a monthly row that nothing else decides gets the
default category chosen on the Settings page and waits on the Review page; a monthly
row a rule names takes the rule's category. The finding is never a hand choice, and
this file never changes `transactions` or `overrides`.

Beginner concepts used below:

- A *series* is the list of charges that belong together: the same merchant,
  on the same account, in the same currency, at about the same price.
- The *median* of a list of numbers is the middle one when they are sorted.
  We use `median_low`, which for an even-sized list takes the lower of the
  two middle numbers, so the result is always one of the real amounts (a
  whole number of cents), never an average with a fraction.

Merchant names come from `merchant_text`, so the bank's card tail,
PayPal wrapper, terminal reference and town no longer decide which charges
belong together.

Money is whole cents here. Prices are compared in the charge's OWN currency
(not a converted one), so a foreign subscription whose converted amount
wobbles with the exchange rate is still one series. `DAYS_PER_MONTH` is a
decimal number, but it measures days, never money.
"""

import datetime
import re
import sqlite3
import statistics
from dataclasses import dataclass

from finance.merchant_text import merchant_text
from finance.records import TRANSFER_CATEGORY

# How much bigger than a price group's smallest charge a charge may be and
# still count as the same price (9.99 -> 10.99 is about 10% apart).
PRICE_TOLERANCE_PERCENT = 25

# A series needs at least this many charges.
MIN_CHARGES = 3

# At least this share of the gaps between charges must be about a month.
MONTHLY_GAP_SHARE_PERCENT = 75

# At least this many gaps must be exactly one month. It stops an every-other-
# month pattern from counting.
MIN_ONE_MONTH_GAPS = 2

# The average length of a month, in days, and how far (in days, per month) a
# gap may be from a whole number of months.
DAYS_PER_MONTH = 30.4
DAY_SLACK_PER_MONTH = 5

# A card-processor prefix such as `SQ *` or `PAYPAL *` hides the real merchant.
_PROCESSOR_PREFIX = re.compile(r"^(SQ|TST|SP|PY|PAYPAL|DD|IC)\s*\*\s*")
# A "word" is a run of letters in any language (digits and punctuation are not).
_WORD = re.compile(r"[^\W\d_]+")
WORDS_IN_KEY = 2


@dataclass(frozen=True)
class Charge:
    """One money-out row that might belong to a monthly series.

    Attributes:
        transaction_id: The bank row's id.
        account_id: The account it is on.
        txn_date: The date of the charge.
        amount_cents: Whole cents; negative (money out).
        currency: The row's own currency code.
        description: The bank's description.
    """

    transaction_id: int
    account_id: int
    txn_date: datetime.date
    amount_cents: int
    currency: str
    description: str


@dataclass(frozen=True)
class MonthlySeries:
    """A found monthly series.

    Attributes:
        account_id: The account it is on.
        merchant_key: The cleaned merchant name, such as `SAMPLE MOBILE`.
        currency: The currency of the charges.
        usual_amount_cents: The series' usual (median) charge, positive.
        transaction_ids: The charges' ids, oldest first.
    """

    account_id: int
    merchant_key: str
    currency: str
    usual_amount_cents: int
    transaction_ids: tuple[int, ...]


def merchant_key(description: str) -> str:
    """Reduce a bank description to the merchant's name.

    The steps: keep only the merchant part (`merchant_text`: no card tail,
    PayPal wrapper, terminal reference or town); capitals; remove a
    card-processor prefix (`SQ *`, `TST*`, ...); drop everything from the first
    `*`; keep only the letter-words; keep the first two.
    `SAMPLE MOBILE AND INTERNET` becomes `SAMPLE MOBILE`, and a PayPal payment
    that names no shop becomes `PAYPAL`.

    Args:
        description: The bank's description of the transaction.

    Returns:
        The merchant key (empty if the description has no letters).
    """
    text = _PROCESSOR_PREFIX.sub("", merchant_text(description).upper())
    text = text.split("*")[0]
    words = _WORD.findall(text)
    return " ".join(words[:WORDS_IN_KEY])


def _months_between(days: int) -> int:
    """Round a gap in days to the nearest whole number of months.

    Args:
        days: The gap between two charges.

    Returns:
        How many months that is (0 for a very short gap).
    """
    return round(days / DAYS_PER_MONTH)


def is_monthly_gap(days: int) -> bool:
    """Say whether a gap between two charges is about a whole number of months.

    A gap of about 61 days (one month skipped) counts too.

    Args:
        days: The gap between two charges, in days.

    Returns:
        True if the gap is within `DAY_SLACK_PER_MONTH` days per month of a
        whole number of months, at least one.
    """
    months = _months_between(days)
    if months < 1:
        return False
    return abs(days - months * DAYS_PER_MONTH) <= DAY_SLACK_PER_MONTH * months


def _group_by_account_merchant_currency(
    charges: list[Charge],
) -> dict[tuple[int, str, str], list[Charge]]:
    """Put charges of the same account, merchant, and currency together.

    Grouping by account keeps two people's subscriptions to one service apart:
    on one list they would have gaps of about 15 days and look unmonthly.

    Args:
        charges: Any charges.

    Returns:
        A dict keyed by `(account_id, merchant_key, currency)`. Charges with
        no merchant key (no letters in the description) are left out.
    """
    groups: dict[tuple[int, str, str], list[Charge]] = {}
    for charge in charges:
        key = merchant_key(charge.description)
        if key == "":
            continue
        group_key = (charge.account_id, key, charge.currency)
        groups.setdefault(group_key, []).append(charge)
    return groups


def _split_by_price(charges: list[Charge]) -> list[list[Charge]]:
    """Split one merchant's charges into groups of about the same price.

    Sorted by size, a new group starts when a charge is more than
    `PRICE_TOLERANCE_PERCENT` above the group's smallest. Whole-number
    arithmetic only: `size * 100 > smallest * (100 + 25)`.

    Args:
        charges: Charges of one account, merchant, and currency.

    Returns:
        The price groups, smallest prices first.
    """
    by_size = sorted(
        charges, key=lambda c: (-c.amount_cents, c.txn_date, c.transaction_id)
    )
    groups: list[list[Charge]] = []
    smallest_cents = 0
    for charge in by_size:
        size_cents = -charge.amount_cents
        limit_cents = smallest_cents * (100 + PRICE_TOLERANCE_PERCENT)
        if groups and size_cents * 100 <= limit_cents:
            groups[-1].append(charge)
            continue
        groups.append([charge])
        smallest_cents = size_cents
    return groups


def _gaps_in_days(charges: list[Charge]) -> list[int]:
    """List the days between each charge and the next, oldest first.

    Args:
        charges: Charges already sorted by date.

    Returns:
        One number fewer than the charges.
    """
    gaps = []
    for earlier, later in zip(charges, charges[1:], strict=False):
        gaps.append((later.txn_date - earlier.txn_date).days)
    return gaps


def _looks_monthly(charges: list[Charge]) -> bool:
    """Decide whether a price group's charges repeat about monthly.

    Args:
        charges: One price group, already sorted by date.

    Returns:
        True if there are at least `MIN_CHARGES`, at least
        `MONTHLY_GAP_SHARE_PERCENT` percent of the gaps are monthly, and at
        least `MIN_ONE_MONTH_GAPS` gaps are exactly one month.
    """
    if len(charges) < MIN_CHARGES:
        return False
    gaps = _gaps_in_days(charges)
    monthly_gaps = [gap for gap in gaps if is_monthly_gap(gap)]
    one_month_gaps = [gap for gap in monthly_gaps if _months_between(gap) == 1]
    enough_monthly = len(monthly_gaps) * 100 >= MONTHLY_GAP_SHARE_PERCENT * len(gaps)
    return enough_monthly and len(one_month_gaps) >= MIN_ONE_MONTH_GAPS


def _make_series(key: tuple[int, str, str], charges: list[Charge]) -> MonthlySeries:
    """Describe one found series.

    Args:
        key: `(account_id, merchant_key, currency)`.
        charges: The series' charges, sorted by date.

    Returns:
        The series, with its usual (median) price in positive cents.
    """
    account_id, merchant, currency = key
    sizes = [-charge.amount_cents for charge in charges]
    return MonthlySeries(
        account_id=account_id,
        merchant_key=merchant,
        currency=currency,
        usual_amount_cents=statistics.median_low(sizes),
        transaction_ids=tuple(charge.transaction_id for charge in charges),
    )


def find_monthly_series(charges: list[Charge]) -> list[MonthlySeries]:
    """Find the monthly series in a list of money-out charges.

    This works on plain values and never touches the database.

    Args:
        charges: Money-out charges (negative `amount_cents`).

    Returns:
        The series found, ordered by account, merchant key, currency, and
        usual amount; each series' ids are oldest first.
    """
    found = []
    for key, group in _group_by_account_merchant_currency(charges).items():
        for price_group in _split_by_price(group):
            by_date = sorted(price_group, key=lambda c: (c.txn_date, c.transaction_id))
            if _looks_monthly(by_date):
                found.append(_make_series(key, by_date))
    found.sort(
        key=lambda s: (s.account_id, s.merchant_key, s.currency, s.usual_amount_cents)
    )
    return found


# Whole rows only (a split receipt's pieces are judged on their own, never),
# money out, and not a transfer (a confirmed pair, or a `transfer` category from
# a rule or a hand choice). Refunds and income are money in, so never charges.
_CANDIDATES_SQL = (
    "SELECT transaction_id, account_id, txn_date, amount_cents, currency,"
    " description FROM v_effective_transactions"
    " WHERE split_id IS NULL AND amount_cents < 0"
    " AND transfer_pair_id IS NULL AND category <> ?"
    " ORDER BY txn_date, transaction_id"
)
_STORE_FINDING_SQL = (
    "INSERT INTO monthly_charges (transaction_id, merchant_key,"
    " usual_amount_cents, currency, charge_count) VALUES (?, ?, ?, ?, ?)"
)


def read_candidate_charges(connection: sqlite3.Connection) -> list[Charge]:
    """Read the rows that could be part of a monthly series.

    Reads `v_effective_transactions`, so a row set by hand is included (a hand
    choice on one charge must not break its series; the hand choice still
    wins in the view).

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The candidate charges, oldest first.
    """
    rows = connection.execute(_CANDIDATES_SQL, (TRANSFER_CATEGORY,)).fetchall()
    return [
        Charge(
            transaction_id=row["transaction_id"],
            account_id=row["account_id"],
            txn_date=datetime.date.fromisoformat(row["txn_date"]),
            amount_cents=row["amount_cents"],
            currency=row["currency"],
            description=row["description"],
        )
        for row in rows
    ]


def find_stored_series(connection: sqlite3.Connection) -> list[MonthlySeries]:
    """Find the monthly series among the stored rows. It writes nothing.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The series found.
    """
    return find_monthly_series(read_candidate_charges(connection))


def store_series(
    connection: sqlite3.Connection, series_list: list[MonthlySeries]
) -> int:
    """Replace the stored findings with new ones.

    `transactions` and `overrides` are never written.

    Args:
        connection: An open connection, inside a write transaction, so that a reader
            never sees half of the findings.
        series_list: What `find_stored_series` found.

    Returns:
        How many charges were stored (one row each).
    """
    # One stored row per charge; the series' figures repeat on each of them.
    findings = []
    for series in series_list:
        charge_count = len(series.transaction_ids)
        for transaction_id in series.transaction_ids:
            findings.append(
                (
                    transaction_id,
                    series.merchant_key,
                    series.usual_amount_cents,
                    series.currency,
                    charge_count,
                )
            )

    connection.execute("DELETE FROM monthly_charges")
    connection.executemany(_STORE_FINDING_SQL, findings)
    return len(findings)
