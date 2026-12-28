"""Reading one SimpleFIN account's balance and holdings.

Every account in a SimpleFIN reply carries, beside its transactions:

* `balance` and `available-balance`: amounts written as text (`"1234.56"`).
* `balance-date`: when the bank says that balance was true, in Unix seconds.
* `holdings`: for an investment account, a list of what it holds. Each has
  `shares`, `market_value` and `cost_basis` as text, plus `currency`, `symbol`
  and `description`.

A holding also has `purchase_price` and `created`. They are left out on purpose:
the app has no use for them.

This is read APART from the transactions, so a bad transaction never costs the
day's balance. The rule is the same one as everywhere in these readers: a value
of the wrong shape is refused, never guessed at and never rounded. One holding
that cannot be read refuses the whole list, because a list with a share missing
would look like a sale.
"""

import datetime

from finance.sync import snapshots
from finance.sync.reply_shapes import (
    CENT_DECIMAL_PLACES,
    ShapeError,
    exact_units,
    is_currency,
    is_seconds,
    is_text,
    utc_day,
)

# A share count is kept to 0.00000001 of a share.
SHARE_DECIMAL_PLACES = 8

# A balance may be dated this many days after today, because the bank's clock
# (read in UTC) can already be on tomorrow. A date further ahead is a mistake,
# and it would look like the newest balance for years.
DAYS_AHEAD_ALLOWED = 1


def _as_of_date(account: dict, today: datetime.date) -> datetime.date:
    """Read the day a balance was true.

    Args:
        account: One entry of the reply's `accounts`.
        today: Today's date.

    Returns:
        The UTC day of `balance-date`.

    Raises:
        ShapeError: If there is no time (0 counts as none), or it lies in the
            future.
    """
    moment = account.get("balance-date")
    if not is_seconds(moment) or moment == 0:
        raise ShapeError("its balance has no date")
    day = utc_day(moment)
    if day > today + datetime.timedelta(days=DAYS_AHEAD_ALLOWED):
        raise ShapeError("its balance is dated in the future")
    return day


def _optional_cents(value: object, what: str) -> int | None:
    """Read an amount that the reply may leave out.

    Args:
        value: The value, where None and empty text mean "not given".
        what: What the amount is, for the message.

    Returns:
        Whole cents, or None when it was not given.

    Raises:
        ShapeError: If something is there but it is not an exact amount.
    """
    if value is None or value == "":
        return None
    return exact_units(value, CENT_DECIMAL_PLACES, what)


def _optional_text(value: object, what: str) -> str:
    """Read a label that the reply may leave out, as text (`""` if so).

    Args:
        value: The value from the reply.
        what: What the label is, for the message.

    Returns:
        The text without surrounding spaces.

    Raises:
        ShapeError: If something is there but it is not text.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ShapeError(f"{what} is not text")
    return value.strip()


def _read_holding(holding: object) -> snapshots.HoldingReading:
    """Read one holding.

    Args:
        holding: One entry of an account's `holdings`.

    Returns:
        The holding, with exact whole numbers.

    Raises:
        ShapeError: Naming the field that is wrong.
    """
    if not isinstance(holding, dict):
        raise ShapeError("it is not an object")
    symbol = _optional_text(holding.get("symbol"), "its symbol")
    description = _optional_text(holding.get("description"), "its name")
    if not is_text(symbol) and not is_text(description):
        raise ShapeError("it has no symbol and no name")
    if not is_currency(holding.get("currency")):
        raise ShapeError("its currency is not a three-letter code")
    return snapshots.HoldingReading(
        symbol=symbol,
        description=description,
        shares_hundred_millionths=exact_units(
            holding.get("shares"), SHARE_DECIMAL_PLACES, "its share count"
        ),
        market_value_cents=exact_units(
            holding.get("market_value"), CENT_DECIMAL_PLACES, "its market value"
        ),
        cost_basis_cents=_optional_cents(holding.get("cost_basis"), "its cost basis"),
        currency=holding["currency"],
    )


def _read_holdings(account: dict) -> list[snapshots.HoldingReading] | None:
    """Read all of an account's holdings, or refuse all of them.

    Args:
        account: One entry of the reply's `accounts`.

    Returns:
        The holdings in the reply's order, or None when the reply has no
        `holdings` at all (which is not the same as an empty list).

    Raises:
        ShapeError: Naming the first bad holding by position.
    """
    entries = account.get("holdings")
    if entries is None:
        return None
    if not isinstance(entries, list):
        raise ShapeError("its holdings are not a list")

    readings = []
    for position, entry in enumerate(entries, start=1):
        try:
            readings.append(_read_holding(entry))
        except ShapeError as error:
            raise ShapeError(f"holding {position}: {error}") from None
    return readings


def read_snapshot(account: dict, today: datetime.date) -> snapshots.AccountSnapshot:
    """Read one account's balance and holdings.

    The two are judged separately: an unreadable holding keeps the balance, and
    an unreadable balance keeps the holdings. Without a date neither is kept,
    because a value with no day is of no use.

    Args:
        account: One entry of the reply's `accounts`, whose own fields (ID and
            currency) have already been checked.
        today: Today's date.

    Returns:
        The snapshot, with a problem for each part that was refused.
    """
    problems: list[snapshots.Problem] = []

    as_of = None
    balance = available = None
    try:
        as_of = _as_of_date(account, today)
        balance = exact_units(
            account.get("balance"), CENT_DECIMAL_PLACES, "its balance"
        )
        available = _optional_cents(
            account.get("available-balance"), "its available balance"
        )
    except ShapeError as error:
        # An available balance that cannot be read refuses the balance too.
        balance = None
        problems.append(snapshots.Problem(snapshots.BALANCE_UNREADABLE, str(error)))

    holdings = None
    try:
        holdings = _read_holdings(account)
        # An empty list needs no date; a real one does.
        if holdings and as_of is None:
            raise ShapeError("its holdings have no date")
    except ShapeError as error:
        holdings = None
        problems.append(snapshots.Problem(snapshots.HOLDINGS_UNREADABLE, str(error)))

    return snapshots.AccountSnapshot(
        currency=account["currency"],
        as_of_date=as_of,
        balance_cents=balance,
        available_cents=available,
        holdings=holdings,
        problems=tuple(problems),
    )
