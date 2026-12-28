"""Exchange rates and converting every amount to one reporting currency.

Why this exists: the household has accounts in more than one currency (USD and
NZD, for example). To add them up, every amount is converted to ONE *reporting
currency* chosen in the filter bar, at the rate for the transaction's own date.
The original amount and currency are always kept and shown next to it.

How rates are stored. Rates come from Frankfurter, a free service that
republishes the European Central Bank's daily reference rates. The ECB quotes
every currency against the euro, so we do too: a stored rate is "how many units
of this currency one euro buys, times 1,000,000", as a whole number
("millionths"). For example 1.8936 NZD per euro is stored as `1893600`. Whole
numbers keep every conversion exact; a float would not (constitution:
MONEY AND DATA INTEGRITY). The euro itself is always `1_000_000`.

Following one NZD amount through this file:

1. `parse_rates_response` turns the service's JSON into `(date, millionths)`
   pairs, without ever creating a float.
2. `RateBook.rate_on` finds the rate for a date (or the latest one up to a
   week before it, for weekends and holidays).
3. `convert_cents` turns the amount into the reporting currency with integer
   maths and ONE rounding.
4. `add_reporting_amounts` does this for every row, and shares a converted
   split receipt over its pieces with the largest remainder method, so the
   pieces add up exactly to the converted receipt. It is THE one place
   conversion happens.

The rounding rule, stated once: an exact half cent rounds away from zero
(0.125 becomes 0.13 and -0.125 becomes -0.13). Each row is rounded once, so a
converted total is exactly the sum of its converted rows.

Privacy: `web.download_text` sends the request. The address holds two dates and one
currency code, never an amount, a description, or an account name. A test checks that
no other file imports a networking module.
"""

import bisect
import datetime
import json
import sqlite3
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field

from finance import db, money, splits, web
from finance.records import CURRENCY_PATTERN

FX_MAX_RATE_GAP_DAYS = 7
RATE_DECIMAL_PLACES = 6
EURO = "EUR"
EURO_RATE_MILLIONTHS = 1_000_000
FX_SERVICE_URL = "https://api.frankfurter.dev/v1"

# The currencies amounts may be shown in. A sync has no screen to ask, so it
# fetches what either one needs.
AFTER_SYNC_CURRENCIES = ("USD", EURO)

# After a sync, a date this recent is asked for again until its OWN rate is
# stored. See `_needs_its_own_rate`.
RECENT_RATE_DAYS = 10
FRIDAY = 4  # `date.weekday()` counts from Monday = 0.

RATE_SOURCE = "frankfurter.dev (ECB reference rates)"

# The errors that mean "the rates could not be fetched right now". Anything
# else is a bug and is allowed to show.
_FETCH_ERRORS = (*web.FETCH_ERRORS, ValueError)


@dataclass(frozen=True)
class RateRequest:
    """One request for rates: a currency over a range of dates.

    Attributes:
        currency: Three capital letters.
        start_date: First date asked for.
        end_date: Last date asked for.
    """

    currency: str
    start_date: datetime.date
    end_date: datetime.date


@dataclass(frozen=True)
class FetchResult:
    """What a fetch did.

    Attributes:
        rates_stored: How many new rates were stored.
        failed_currencies: Currencies whose request failed (sorted, no
            duplicates).
    """

    rates_stored: int
    failed_currencies: list[str] = field(default_factory=list)


# --- Reading the service's reply -------------------------------------------------


def _rate_to_millionths(rate_text: str) -> int:
    """Turn one rate's text into millionths.

    Args:
        rate_text: The rate exactly as the service wrote it, such as `1.8936`.

    Returns:
        The rate in millionths.

    Raises:
        ValueError: If the text is not a plain number, has more than
            `RATE_DECIMAL_PLACES` decimals, or is not above zero.
    """
    millionths = money.parse_decimal_text(rate_text, RATE_DECIMAL_PLACES)
    if millionths <= 0:
        raise ValueError("a rate must be above zero")
    return millionths


def parse_rates_response(
    response_text: str, currency: str
) -> list[tuple[datetime.date, int]]:
    """Read the service's JSON reply for one currency.

    Args:
        response_text: The reply, for example
            `{"base":"EUR","rates":{"2025-06-10":{"NZD":1.8936}}}`.
        currency: The currency to read.

    Returns:
        `(date, millionths)` pairs. A day that does not list the currency is
        skipped.

    Raises:
        ValueError: If the reply is not in the expected shape, is not for
            euro rates, or holds a rate that cannot be stored exactly.
    """
    # parse_float=str and parse_int=str hand every number over as its exact
    # text, so a rate is never a float, not even for an instant.
    reply = json.loads(response_text, parse_float=str, parse_int=str)
    if not isinstance(reply, dict) or reply.get("base") != EURO:
        raise ValueError("the reply is not a table of euro rates")
    rates_by_day = reply.get("rates")
    if not isinstance(rates_by_day, dict):
        raise ValueError("the reply has no rates")

    parsed = []
    for day_text, day_rates in rates_by_day.items():
        if not isinstance(day_rates, dict):
            raise ValueError("a day's rates are not in the expected shape")
        if currency not in day_rates:
            continue
        rate_date = datetime.date.fromisoformat(day_text)
        parsed.append((rate_date, _rate_to_millionths(day_rates[currency])))
    return parsed


# --- Converting ---------------------------------------------------------------------


def convert_cents(amount_cents: int, from_millionths: int, to_millionths: int) -> int:
    """Convert an amount between two currencies, rounding once.

    Both rates are "per euro", so `amount x to / from` converts directly. For
    example 100.00 NZD (rate 1.800000) into USD (rate 1.080000) is
    `10000 * 1080000 / 1800000 = 6000`, so 60.00 USD.

    Args:
        amount_cents: The amount in cents (may be negative).
        from_millionths: The amount's currency, per euro, in millionths.
        to_millionths: The target currency, per euro, in millionths.

    Returns:
        The converted amount in cents; an exact half cent goes away from zero.
    """
    return money.divide_rounding_half_away(
        amount_cents * to_millionths, from_millionths
    )


@dataclass(frozen=True)
class RateFound:
    """A rate that was found, with the date it is from.

    Attributes:
        rate_date: The date of the stored rate used (the date asked for, for
            the euro). It can be a few days before the date asked for.
        per_euro_millionths: The rate, as stored.
    """

    rate_date: datetime.date
    per_euro_millionths: int


@dataclass(frozen=True)
class RateBook:
    """Stored rates held in memory, for quick lookups by currency and date.

    Attributes:
        dates_by_currency: For each currency, its rate dates, oldest first.
        rates_by_currency: For each currency, the rates in the same order.
    """

    dates_by_currency: dict[str, list[datetime.date]] = field(default_factory=dict)
    rates_by_currency: dict[str, list[int]] = field(default_factory=dict)

    def lookup(self, currency: str, on_date: datetime.date) -> RateFound | None:
        """Find the rate that applies on a date, and the date it is from.

        Args:
            currency: Three capital letters.
            on_date: The transaction's date.

        Returns:
            The rate on that date, else the latest rate up to
            `FX_MAX_RATE_GAP_DAYS` days before it (a weekend or holiday),
            else None. The euro is always `EURO_RATE_MILLIONTHS`, dated
            `on_date`. A later rate is never used.
        """
        if currency == EURO:
            return RateFound(on_date, EURO_RATE_MILLIONTHS)
        dates = self.dates_by_currency.get(currency)
        if not dates:
            return None

        # `bisect` finds a position in a sorted list quickly. bisect_right
        # gives the spot just AFTER any equal date, so one step back is the
        # latest rate on or before the date.
        position = bisect.bisect_right(dates, on_date) - 1
        if position < 0:
            return None
        days_old = (on_date - dates[position]).days
        if days_old > FX_MAX_RATE_GAP_DAYS:
            return None
        return RateFound(dates[position], self.rates_by_currency[currency][position])

    def rate_on(self, currency: str, on_date: datetime.date) -> int | None:
        """Find the rate that applies on a date.

        Args:
            currency: Three capital letters.
            on_date: The transaction's date.

        Returns:
            The rate (see `lookup` for the rule), or None when there is none.
        """
        found = self.lookup(currency, on_date)
        if found is None:
            return None
        return found.per_euro_millionths


def load_rate_book(connection: sqlite3.Connection, currencies: set[str]) -> RateBook:
    """Read the stored rates for some currencies.

    Args:
        connection: An open connection from `db.connect()`.
        currencies: The currencies to load (the euro needs no rows).

    Returns:
        A `RateBook` holding them.
    """
    dates_by_currency: dict[str, list[datetime.date]] = {}
    rates_by_currency: dict[str, list[int]] = {}
    for currency in sorted(currencies - {EURO}):
        rows = connection.execute(
            "SELECT rate_date, per_euro_millionths FROM fx_rates"
            " WHERE currency = ? ORDER BY rate_date",
            (currency,),
        ).fetchall()
        dates_by_currency[currency] = [
            datetime.date.fromisoformat(row["rate_date"]) for row in rows
        ]
        rates_by_currency[currency] = [row["per_euro_millionths"] for row in rows]
    return RateBook(dates_by_currency, rates_by_currency)


def _convert_amount(
    amount_cents: int,
    currency: str,
    on_date: datetime.date,
    reporting_currency: str,
    rate_book: RateBook,
) -> int | None:
    """Convert one amount, or say there is no rate.

    Args:
        amount_cents: The amount in its own currency.
        currency: Its currency.
        on_date: The transaction's date.
        reporting_currency: The currency to convert into.
        rate_book: The stored rates.

    Returns:
        The converted cents, or None when either rate is missing.
    """
    if currency == reporting_currency:
        return amount_cents
    from_rate = rate_book.rate_on(currency, on_date)
    to_rate = rate_book.rate_on(reporting_currency, on_date)
    if from_rate is None or to_rate is None:
        return None
    return convert_cents(amount_cents, from_rate, to_rate)


def convert_with_book(
    amount_cents: int,
    currency: str,
    on_date: datetime.date,
    reporting_currency: str,
    rate_book: RateBook,
) -> int | None:
    """Convert one amount using rates already loaded into a `RateBook`.

    Loading the book once and converting many amounts is much faster than
    `convert_on_date`, which reads the rates from the database every time.

    Args:
        amount_cents: The amount in its own currency.
        currency: Its currency.
        on_date: The date whose rate applies.
        reporting_currency: The currency to convert into.
        rate_book: The stored rates, from `load_rate_book`.

    Returns:
        The converted cents, or None when a rate is missing.
    """
    return _convert_amount(
        amount_cents, currency, on_date, reporting_currency, rate_book
    )


def _share_receipts(
    split_pieces: list[dict], reporting_currency: str, rate_book: RateBook
) -> dict[int, int | None]:
    """Convert each split receipt once and share it over its pieces.

    Args:
        split_pieces: Every piece of every receipt that matters, as dicts
            with `transaction_id`, `split_id`, `txn_date`, `currency`,
            `amount_cents`, and `original_amount_cents`.
        reporting_currency: The currency to convert into.
        rate_book: The stored rates.

    Returns:
        A dict from `split_id` to the piece's converted cents (None when the
        receipt has no rate).
    """
    pieces_by_receipt: dict[int, list[dict]] = {}
    for piece in split_pieces:
        pieces_by_receipt.setdefault(piece["transaction_id"], []).append(piece)

    shares: dict[int, int | None] = {}
    for pieces in pieces_by_receipt.values():
        pieces.sort(key=lambda piece: piece["split_id"])
        first = pieces[0]
        converted_total = _convert_amount(
            first["original_amount_cents"],
            first["currency"],
            datetime.date.fromisoformat(first["txn_date"]),
            reporting_currency,
            rate_book,
        )
        if converted_total is None:
            for piece in pieces:
                shares[piece["split_id"]] = None
            continue

        # Share the converted receipt in proportion to the pieces' own sizes,
        # so the pieces add up EXACTLY to the converted receipt.
        weights = [abs(piece["amount_cents"]) for piece in pieces]
        if sum(weights) == 0:
            weights = [1] * len(pieces)
        piece_shares = splits.allocate_proportionally(converted_total, weights)
        for piece, share in zip(pieces, piece_shares, strict=True):
            shares[piece["split_id"]] = share
    return shares


def add_reporting_amounts(
    rows: list[dict],
    split_pieces: list[dict],
    reporting_currency: str,
    rate_book: RateBook,
) -> list[dict]:
    """Add `reporting_currency` and `reporting_amount_cents` to every row.

    This is THE one place conversion happens, so every screen and total agrees.

    Args:
        rows: Effective rows as dicts with `split_id`, `txn_date` (ISO text),
            `currency`, and `amount_cents`.
        split_pieces: Every piece of every split receipt among `rows` (a
            piece needs its siblings, even ones a filter hides).
        reporting_currency: The currency to convert into.
        rate_book: The stored rates.

    Returns:
        Copies of `rows`; the inputs are not changed. `reporting_amount_cents`
        is an int, or None for "no rate". A row already in the reporting
        currency is copied unchanged and needs no rate.
    """
    receipt_shares = _share_receipts(split_pieces, reporting_currency, rate_book)

    converted_rows = []
    for source_row in rows:
        row = dict(source_row)
        row["reporting_currency"] = reporting_currency
        if row["currency"] == reporting_currency:
            row["reporting_amount_cents"] = row["amount_cents"]
        elif row["split_id"] is not None:
            row["reporting_amount_cents"] = receipt_shares[row["split_id"]]
        else:
            row["reporting_amount_cents"] = _convert_amount(
                row["amount_cents"],
                row["currency"],
                datetime.date.fromisoformat(row["txn_date"]),
                reporting_currency,
                rate_book,
            )
        converted_rows.append(row)
    return converted_rows


# --- Working out what to fetch ----------------------------------------------------


def _group_into_runs(unmet_dates: list[datetime.date]) -> list[list[datetime.date]]:
    """Group sorted dates into runs whose neighbours are close together.

    Args:
        unmet_dates: Dates still needing a rate, oldest first.

    Returns:
        Lists of dates; inside one list, neighbours are at most
        `FX_MAX_RATE_GAP_DAYS` days apart.
    """
    runs: list[list[datetime.date]] = []
    for day in unmet_dates:
        if runs and (day - runs[-1][-1]).days <= FX_MAX_RATE_GAP_DAYS:
            runs[-1].append(day)
        else:
            runs.append([day])
    return runs


def plan_rate_requests(
    needed: list[tuple[str, datetime.date]], rate_book: RateBook
) -> list[RateRequest]:
    """Decide which rates to ask the service for.

    Args:
        needed: `(currency, date)` pairs that need a rate.
        rate_book: The rates already stored.

    Returns:
        One request per run of unmet dates, from a week before the first date
        (so the weekend rule can find an earlier rate) to the last date. A
        date already covered by a stored rate is not asked for again, and the
        euro is never requested.
    """
    unmet = [
        (currency, day)
        for currency, day in needed
        if rate_book.rate_on(currency, day) is None
    ]
    return _requests_for(unmet)


def _needs_its_own_rate(
    currency: str, day: datetime.date, rate_book: RateBook, today: datetime.date
) -> bool:
    """Say whether a recent date is still using an older day's rate.

    A date with no rate of its own borrows the latest one up to a week before
    it. That is right for a weekend, but not for a working day whose rate was
    simply not published yet: the source publishes in the afternoon, and a
    sync often runs in the morning. Without this check, such a day would keep
    the borrowed rate for good. Only recent days are checked, because a bank
    holiday never gets a rate and must not be asked for every day for ever.

    Args:
        currency: Three capital letters.
        day: A date that needs a rate.
        rate_book: The rates already stored.
        today: Today's date.

    Returns:
        True when the day's own rate (Friday's, for a weekend) is missing.
    """
    days_old = (today - day).days
    if currency == EURO or not 0 <= days_old <= RECENT_RATE_DAYS:
        return False
    days_past_friday = max(0, day.weekday() - FRIDAY)
    working_day = day - datetime.timedelta(days=days_past_friday)
    found = rate_book.lookup(currency, working_day)
    return found is None or found.rate_date != working_day


def _requests_for(unmet: list[tuple[str, datetime.date]]) -> list[RateRequest]:
    """Turn the dates that need a rate into as few requests as possible.

    Args:
        unmet: `(currency, date)` pairs to ask for, in any order.

    Returns:
        One request per currency and run of close dates. Never the euro.
    """
    unmet_by_currency: dict[str, set[datetime.date]] = {}
    for currency, day in unmet:
        if currency != EURO:
            unmet_by_currency.setdefault(currency, set()).add(day)

    requests = []
    look_back = datetime.timedelta(days=FX_MAX_RATE_GAP_DAYS)
    for currency in sorted(unmet_by_currency):
        for run in _group_into_runs(sorted(unmet_by_currency[currency])):
            requests.append(RateRequest(currency, run[0] - look_back, run[-1]))
    return requests


# --- Reaching the internet (the only place in the app that does) -----------------


def _rate_url(request: RateRequest) -> str:
    """Build the web address for one request.

    Args:
        request: The currency and dates.

    Returns:
        For example `https://api.frankfurter.dev/v1/2025-06-03..2025-06-10?symbols=NZD`.

    Raises:
        ValueError: If the currency is not three capital letters.
    """
    # Only exactly three capital letters may ever be put into a web address.
    if CURRENCY_PATTERN.fullmatch(request.currency) is None:
        raise ValueError("a currency code is three capital letters")
    code = urllib.parse.quote(request.currency)
    first = request.start_date.isoformat()
    last = request.end_date.isoformat()
    return f"{FX_SERVICE_URL}/{first}..{last}?symbols={code}"


_DISTINCT_FOREIGN_ROWS_SQL = (
    "SELECT DISTINCT currency, txn_date FROM v_effective_transactions"
    " WHERE currency <> ?"
)


_MANUAL_FLIGHT_COSTS_SQL = (
    "SELECT DISTINCT manual_cost_currency, depart_date FROM flights"
    " WHERE manual_cost_currency IS NOT NULL AND manual_cost_currency <> ?"
)


_FOREIGN_ESTIMATES_SQL = (
    "SELECT DISTINCT currency, last_day FROM outside_estimates WHERE currency <> ?"
)


def convert_on_date(
    connection: sqlite3.Connection,
    amount_cents: int,
    currency: str,
    on_date: datetime.date,
    reporting_currency: str,
) -> int | None:
    """Convert one amount at the rate of a given date.

    Used for amounts that are not bank rows, such as a flight's manual cost.

    Args:
        connection: An open connection from `db.connect()`.
        amount_cents: The amount in its own currency.
        currency: Its currency (three capital letters).
        on_date: The date whose rate applies.
        reporting_currency: The currency to convert into.

    Returns:
        The converted cents (the same amount when the currencies match), or
        None when there is no stored rate close enough to that date.
    """
    if currency == reporting_currency:
        return amount_cents
    rate_book = load_rate_book(connection, {currency, reporting_currency})
    return _convert_amount(
        amount_cents, currency, on_date, reporting_currency, rate_book
    )


def _latest_rate(rate_book: RateBook, currency: str) -> int | None:
    """Find the newest stored rate for a currency, however old it is.

    Args:
        rate_book: The stored rates.
        currency: Three capital letters.

    Returns:
        The newest rate, `EURO_RATE_MILLIONTHS` for the euro, or None when the
        currency has no stored rate.
    """
    if currency == EURO:
        return EURO_RATE_MILLIONTHS
    rates = rate_book.rates_by_currency.get(currency)
    if not rates:
        return None

    # Rates are loaded oldest first, so the last one is the newest.
    return rates[-1]


def convert_at_latest_rate(
    connection: sqlite3.Connection,
    amount_cents: int,
    currency: str,
    reporting_currency: str,
) -> int | None:
    """Convert an estimate that has no date of its own, at the newest stored rate.

    Everything that really happened converts at its own date. A resale estimate is
    a guess about a future sale, which has no rate yet, so it uses the newest rate
    stored. `FX_MAX_RATE_GAP_DAYS` doesn't apply, because an old rate is still a
    better guess than none.

    Args:
        connection: An open connection from `db.connect()`.
        amount_cents: The amount in its own currency.
        currency: Its currency (three capital letters).
        reporting_currency: The currency to convert into.

    Returns:
        The converted cents (the same amount when the currencies match), or None
        when either currency has no stored rate.
    """
    if currency == reporting_currency:
        return amount_cents
    rate_book = load_rate_book(connection, {currency, reporting_currency})
    from_rate = _latest_rate(rate_book, currency)
    to_rate = _latest_rate(rate_book, reporting_currency)
    if from_rate is None or to_rate is None:
        return None
    return convert_cents(amount_cents, from_rate, to_rate)


# Brokerage activity dates whose currency differs from the reporting currency.
# This reads `investment_activity` directly, which the constitution allows:
# brokerage history is not spending or income.
_FOREIGN_ACTIVITY_SQL = (
    "SELECT DISTINCT currency, activity_date FROM investment_activity"
    " WHERE currency != ? AND amount_cents IS NOT NULL"
)


# The currencies the household's accounts are held in, and every date on which
# money left an account. Transfer matching converts a money-in amount at the
# money-out date's rate, so those dates need a rate for every account currency.
# Brokerage rows are read here only for their dates (constitution: brokerage
# history is not spending or income); no amount is added up.
_ACCOUNT_CURRENCIES_SQL = "SELECT DISTINCT currency FROM accounts"
_MONEY_OUT_DATES_SQL = (
    "SELECT DISTINCT txn_date AS out_date FROM v_effective_transactions"
    " WHERE amount_cents < 0"
    " UNION"
    " SELECT DISTINCT activity_date FROM investment_activity"
    " WHERE amount_cents IS NOT NULL AND amount_cents < 0"
)


# The days of saved balances and holdings in another currency.
# Only the dates and codes are read; these amounts are never spending or income.
_FOREIGN_SNAPSHOTS_SQL = (
    "SELECT currency, as_of_date FROM balance_snapshots WHERE currency <> ?1"
    " UNION"
    " SELECT currency, as_of_date FROM holding_snapshots WHERE currency <> ?1"
)


def _transfer_rates_needed(
    connection: sqlite3.Connection,
) -> list[tuple[str, datetime.date]]:
    """List the rates that cross-currency transfer matching needs.

    Only dates and currency codes are ever sent to the rate service. The
    100.00 minimum used by matching is not applied here: this module cannot
    import `transfers`, and asking for a few extra dates is harmless.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A need for every account currency on every money-out date, or an empty
        list when the accounts all use one currency (nothing to convert).
    """
    currencies = [row[0] for row in connection.execute(_ACCOUNT_CURRENCIES_SQL)]
    if len(currencies) < 2:
        return []

    needed = []
    for row in connection.execute(_MONEY_OUT_DATES_SQL):
        day = datetime.date.fromisoformat(row["out_date"])
        for currency in currencies:
            needed.append((currency, day))
    return needed


def _rates_needed(
    connection: sqlite3.Connection, reporting_currency: str
) -> list[tuple[str, datetime.date]]:
    """List the (currency, date) pairs the household's rows need rates for.

    Args:
        connection: An open connection from `db.connect()`.
        reporting_currency: The currency to convert into.

    Returns:
        For each foreign row date, a need for the row's currency and for the
        reporting currency on that same date, plus the rates transfer matching
        needs when the accounts hold more than one currency.
    """
    needed = []
    for row in connection.execute(_DISTINCT_FOREIGN_ROWS_SQL, (reporting_currency,)):
        day = datetime.date.fromisoformat(row["txn_date"])
        needed.append((row["currency"], day))
        needed.append((reporting_currency, day))

    # A flight's manual cost (points, a gifted ticket) is converted on the
    # departure date, so those dates need rates too.
    for row in connection.execute(_MANUAL_FLIGHT_COSTS_SQL, (reporting_currency,)):
        day = datetime.date.fromisoformat(row["depart_date"])
        needed.append((row["manual_cost_currency"], day))
        needed.append((reporting_currency, day))

    # A typed estimate is converted on its last day.
    for row in connection.execute(_FOREIGN_ESTIMATES_SQL, (reporting_currency,)):
        day = datetime.date.fromisoformat(row["last_day"])
        needed.append((row["currency"], day))
        needed.append((reporting_currency, day))

    # Brokerage rows are converted on their own activity date too.
    for row in connection.execute(_FOREIGN_ACTIVITY_SQL, (reporting_currency,)):
        day = datetime.date.fromisoformat(row["activity_date"])
        needed.append((row["currency"], day))
        needed.append((reporting_currency, day))

    # Saved balances and holdings are converted on their own day.
    for row in connection.execute(_FOREIGN_SNAPSHOTS_SQL, (reporting_currency,)):
        day = datetime.date.fromisoformat(row["as_of_date"])
        needed.append((row["currency"], day))
        needed.append((reporting_currency, day))

    # Cross-currency transfer matching converts at the money-out date's rate.
    needed.extend(_transfer_rates_needed(connection))
    return needed


def store_rates(
    connection: sqlite3.Connection,
    currency: str,
    rates: list[tuple[datetime.date, int]],
    fetched_at: str,
) -> int:
    """Store new rates; an existing rate is never overwritten.

    Args:
        connection: An open connection from `db.connect()`.
        currency: The currency the rates are for.
        rates: `(date, millionths)` pairs.
        fetched_at: When they were fetched, as ISO text.

    Returns:
        How many rates were new.
    """
    stored = 0
    with db.write_transaction(connection):
        for rate_date, millionths in rates:
            cursor = connection.execute(
                "INSERT INTO fx_rates (rate_date, currency, per_euro_millionths,"
                " source, fetched_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT DO NOTHING",
                (rate_date.isoformat(), currency, millionths, RATE_SOURCE, fetched_at),
            )
            stored += cursor.rowcount
    return stored


def fetch_missing_rates(
    connection: sqlite3.Connection,
    reporting_currency: str,
    download: Callable[[str], str] = web.download_text,
    now: datetime.datetime | None = None,
) -> FetchResult:
    """Fetch and store the rates the household's rows still need.

    Called after an upload, when the reporting currency changes, and from the
    "Get exchange rates" button. A sync uses `fetch_rates_after_sync` instead.
    A failure is reported in the result, never raised, and nothing is logged.

    Args:
        connection: An open connection from `db.connect()`.
        reporting_currency: The currency amounts are converted into.
        download: Fetches a web address as text. Tests pass a fake, so they
            never touch the internet.
        now: The time to record on new rates, or None for the current time.

    Returns:
        How many new rates were stored and which currencies failed.
    """
    needed = _rates_needed(connection, reporting_currency)
    currencies = {currency for currency, _ in needed}
    requests = plan_rate_requests(needed, load_rate_book(connection, currencies))
    return _fetch_and_store(connection, requests, download, now)


def download_rates(address: str) -> str:
    """Download one rate reply for a sync.

    A function of its own so that the tests can replace it in one place and no
    test sync ever reaches the internet.

    Args:
        address: The full web address, holding only dates and a currency code.

    Returns:
        The reply text.

    Raises:
        Anything `web.download_text` raises.
    """
    return web.download_text(address)


def fetch_rates_after_sync(
    connection: sqlite3.Connection,
    download: Callable[[str], str],
    now: datetime.datetime,
) -> FetchResult:
    """Fetch the rates still missing once a bank sync has finished.

    One pass per sync, for both currencies amounts can be shown in. Beyond
    the dates with no rate at all, it asks again for recent days that are
    still borrowing an earlier day's rate. Only dates and currency codes are sent.

    Days after today (the departure of a booked flight with a typed cost, say)
    are left for later: nobody has published their rates yet.

    Args:
        connection: An open connection from `db.connect()`.
        download: Fetches a web address as text.
        now: The time of the sync.

    Returns:
        How many new rates were stored, and which currencies failed: the
        request failed, or it "worked" but some day still has no usable rate.
    """
    today = now.astimezone().date()
    needed = set()
    for reporting_currency in AFTER_SYNC_CURRENCIES:
        for currency, day in _rates_needed(connection, reporting_currency):
            if day <= today:
                needed.add((currency, day))

    currencies = {currency for currency, _ in needed}
    rate_book = load_rate_book(connection, currencies)
    unmet = []
    for currency, day in needed:
        has_no_rate = rate_book.rate_on(currency, day) is None
        if has_no_rate or _needs_its_own_rate(currency, day, rate_book, today):
            unmet.append((currency, day))
    fetched = _fetch_and_store(connection, _requests_for(unmet), download, now)

    # A polite reply with no rates in it is still a failure for those days.
    rate_book = load_rate_book(connection, currencies)
    without_rate = {
        currency for currency, day in needed if rate_book.rate_on(currency, day) is None
    }
    failed = sorted(without_rate.union(fetched.failed_currencies))
    return FetchResult(fetched.rates_stored, failed)


def _fetch_and_store(
    connection: sqlite3.Connection,
    requests: list[RateRequest],
    download: Callable[[str], str],
    now: datetime.datetime | None,
) -> FetchResult:
    """Send each request and store what comes back.

    Args:
        connection: An open connection from `db.connect()`.
        requests: What to ask for.
        download: Fetches a web address as text.
        now: The time to record on new rates, or None for the current time.

    Returns:
        How many new rates were stored and which currencies failed. One
        currency's failure does not stop the others.
    """
    fetched_at = db.timestamp(now)
    stored = 0
    failed: set[str] = set()
    for request in requests:
        try:
            reply = download(_rate_url(request))
            rates = parse_rates_response(reply, request.currency)
        except _FETCH_ERRORS:
            failed.add(request.currency)
            continue
        stored += store_rates(connection, request.currency, rates, fetched_at)
    return FetchResult(stored, sorted(failed))
