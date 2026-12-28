"""Looking for transfers: which two rows could be the two halves of one movement.

A *transfer* is money moving from one of our accounts to another (a card
payment, a move to savings, money sent to a brokerage account). It is not
spending and not income, so it must be kept out of both. The app finds
transfers by looking for two rows that look like the two halves of one
movement. Two rows are a **candidate pair** when:

1. one is money out and one is money in,
2. they are in two different accounts,
3. either they are in the same currency and the amounts are exactly opposite
   (-500.00 and +500.00), or they are in different currencies and the amounts
   are close after converting (a *cross-currency candidate*, see below),
4. their dates are at most `TRANSFER_WINDOW_DAYS` apart, in either order,
5. at least one of them is a bank row (two brokerage rows never pair), and
6. the pair is not already on record (confirmed or rejected).

A **cross-currency candidate** is a money-out row and a money-in row in
different currencies, each at least 100.00 in its own currency, whose amounts
are within 3% of each other once the money-in amount is converted at the
money-out date's stored rate (the gap is measured in *basis points*: hundredths
of a percent, so 300 basis points is 3%). Because that is only a guess, a
cross-currency candidate is never applied automatically: it always waits for
the user's choice. Matching never fetches rates; it only uses the ones stored.

A row is either a **bank row** (from `transactions`, read through the view) or
a **brokerage cash movement**: a row of `investment_activity` that the
Investments page puts in its "Money in or out" group (Funds Received, Wire
Sent, or a Journal of cash). Both kinds go into ONE list and are judged
together, so neither kind can win a tie. Only the bank half of a pair is ever
affected: it becomes a `transfer` and leaves spending and income. The amounts
of brokerage rows are only compared here, never added up.

A same-currency candidate is **clear** when neither of its rows is in any other
candidate (of either kind); clear pairs are applied at once. Every other
candidate, and every cross-currency candidate, is **ambiguous**: the
app never guesses, so ambiguous candidates wait on the Transfers page
until the user picks one or says "not a pair".

A row with a **mark** always waits. A person has said what the money of
a marked brokerage row was, or that the money in a bank row was a gift. So the app never
pairs such a row by itself, also when it has only one candidate: the person decides.

Bank rows with a category chosen by hand, and broken-up rows, are not looked at, with
one exception: next to **marked money**. A person who sees wages arrive in checking
gives them a category; when the wages are also marked where they arrived first, the same
money would count twice. So such a row and a marked row, or a wire from an account with
marked deposits, are a candidate that waits for the person. Without any mark nothing
changes.

How it fits the app: `transfers.py` stores and undoes pairs, and asks here for the
candidates. `brokerage_marks.py` asks too, because a marked row counts nowhere while it
may be half of a transfer. This file only reads.

A **row key** tells rows apart when counting and grouping. Bank row 4 and
brokerage row 4 are different rows that happen to share a number, so a key is
`("bank", 4)` or `("brokerage", 4)`.

The matching itself is plain Python on lists (`find_candidate_pairs`,
`find_cross_currency_candidates`, `separate_clear_pairs`), so tests need no
database. SQL date maths would need
`julianday`, which returns floating-point numbers; Python `date` objects are
exact and clearer.
"""

import datetime
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass

from finance import brokerage_moves, fx, investments, money

# Seven calendar days, so a Friday transfer still pairs with a Monday or
# Tuesday arrival over a weekend or a holiday.
TRANSFER_WINDOW_DAYS = 7

# A cross-currency candidate must be within 3% after converting. A *basis
# point* is a hundredth of a percent, so 300 basis points is 3%. Whole numbers
# are used so no floating-point maths touches money.
CROSS_CURRENCY_TOLERANCE_BASIS_POINTS = 300

BASIS_POINTS_PER_WHOLE = 10_000

# Each row of a cross-currency candidate must be at least 100.00 in its own
# currency (in cents). Small amounts are too easily "close" by accident.
CROSS_CURRENCY_MIN_CENTS = 10_000

# The first part of a row key (see the module docstring).
ROW_KIND_BANK = "bank"

ROW_KIND_BROKERAGE = "brokerage"

# A row key names one row: `("bank", id)` or `("brokerage", id)`.
RowKey = tuple[str, int | None]


def _row_key(transaction_id: int | None, activity_id: int | None) -> RowKey:
    """Name a row by its bank id or, when it has none, its brokerage id.

    Args:
        transaction_id: The bank row's id, or None.
        activity_id: The brokerage row's id, or None.

    Returns:
        `("brokerage", activity_id)` when an activity id is given, otherwise
        `("bank", transaction_id)`.
    """
    if activity_id is not None:
        return (ROW_KIND_BROKERAGE, activity_id)
    return (ROW_KIND_BANK, transaction_id)


# A dataclass is a class whose fields are declared as simple annotations;
# Python writes the boring `__init__` for us. `frozen=True` makes it read-only.
@dataclass(frozen=True)
class PairableRow:
    """The few facts about a row that matching needs.

    Attributes:
        transaction_id: The bank row's id; None for a brokerage row.
        account_id: Which account it is in.
        txn_date: Its date (the activity date for a brokerage row).
        amount_cents: Whole cents; negative is money out of this account.
        currency: Three capital letters.
        activity_id: The brokerage row's id; None for a bank row.
        is_marked: True when a person said what this money was (see the top of the
            file).
    """

    transaction_id: int | None
    account_id: int
    txn_date: datetime.date
    amount_cents: int
    currency: str
    activity_id: int | None = None
    is_marked: bool = False

    @property
    def is_brokerage(self) -> bool:
        """True for a brokerage cash movement, False for a bank row."""
        return self.activity_id is not None

    @property
    def key(self) -> RowKey:
        """The row key, so bank row 4 and brokerage row 4 are never confused."""
        return _row_key(self.transaction_id, self.activity_id)


@dataclass(frozen=True)
class CandidatePair:
    """Two rows that might be the two halves of one transfer.

    Each side names a bank row OR a brokerage row. A bank-to-bank pair is
    `CandidatePair(4, 9)`; a bank row out and a brokerage row in is
    `CandidatePair(4, None, in_activity_id=12)`.

    Attributes:
        out_transaction_id: The money-out bank row, or None.
        in_transaction_id: The money-in bank row, or None.
        out_activity_id: The money-out brokerage row, or None.
        in_activity_id: The money-in brokerage row, or None.
    """

    out_transaction_id: int | None
    in_transaction_id: int | None
    out_activity_id: int | None = None
    in_activity_id: int | None = None

    @property
    def out_key(self) -> RowKey:
        """The row key of the money-out half."""
        return _row_key(self.out_transaction_id, self.out_activity_id)

    @property
    def in_key(self) -> RowKey:
        """The row key of the money-in half."""
        return _row_key(self.in_transaction_id, self.in_activity_id)


@dataclass(frozen=True)
class CrossCurrencyMatch:
    """One cross-currency candidate and the facts the Transfers page shows.

    It is kept apart from `CandidatePair` on purpose: a pair rebuilt from a
    selected grid row must still equal the one detection found.

    Attributes:
        pair: The two rows.
        rate_date: The earlier of the two currencies' rate dates (a rate can
            be a few days older than the transfer, over a weekend).
        gap_basis_points: How far apart the amounts are after converting, in
            hundredths of a percent, rounded once.
    """

    pair: CandidatePair
    rate_date: datetime.date
    gap_basis_points: int


@dataclass(frozen=True)
class CrossCurrencySearch:
    """What `find_cross_currency_candidates` found.

    Attributes:
        matches: The candidates, ordered by the out row's key then the in row's.
        rows_without_rate: Money-out rows that had a possible partner but no
            stored rate, so could not be checked (each counted once).
    """

    matches: list[CrossCurrencyMatch]
    rows_without_rate: int


def _is_candidate(out_row: PairableRow, in_row: PairableRow) -> bool:
    """Decide whether two rows of opposite amounts could be one transfer.

    Args:
        out_row: A money-out row.
        in_row: A money-in row with the opposite amount and the same currency.

    Returns:
        True if they are in different accounts, at most
        `TRANSFER_WINDOW_DAYS` apart, and not both brokerage rows.
    """
    # Money moving between two brokerage accounts is not a bank transfer.
    if out_row.is_brokerage and in_row.is_brokerage:
        return False
    if out_row.account_id == in_row.account_id:
        return False
    days_apart = abs((in_row.txn_date - out_row.txn_date).days)
    return days_apart <= TRANSFER_WINDOW_DAYS


def _make_pair(out_row: PairableRow, in_row: PairableRow) -> CandidatePair:
    """Build the candidate for an out row and an in row.

    Args:
        out_row: The money-out row (bank or brokerage).
        in_row: The money-in row (bank or brokerage).

    Returns:
        A `CandidatePair` holding each row's own kind of id.
    """
    return CandidatePair(
        out_transaction_id=out_row.transaction_id,
        in_transaction_id=in_row.transaction_id,
        out_activity_id=out_row.activity_id,
        in_activity_id=in_row.activity_id,
    )


def find_candidate_pairs(
    rows: list[PairableRow],
    known_pairs: set[CandidatePair],
) -> list[CandidatePair]:
    """Find every pair of rows that could be one transfer.

    Args:
        rows: The rows to look at; bank rows and brokerage rows may be mixed.
        known_pairs: Pairs already on record; never proposed again.

    Returns:
        The candidates, ordered by the out row's key then the in row's key.
    """
    # Group the money-out rows by (currency, size of the amount). A money-in
    # row then only needs to look in one group instead of at every row.
    out_rows_by_size: dict[tuple[str, int], list[PairableRow]] = {}
    for row in rows:
        if row.amount_cents < 0:
            size = (row.currency, -row.amount_cents)
            out_rows_by_size.setdefault(size, []).append(row)

    candidates = []
    for in_row in rows:
        if in_row.amount_cents <= 0:
            continue
        for out_row in out_rows_by_size.get((in_row.currency, in_row.amount_cents), []):
            pair = _make_pair(out_row, in_row)
            if pair in known_pairs:
                continue
            if _is_candidate(out_row, in_row):
                candidates.append(pair)

    candidates.sort(key=lambda pair: (pair.out_key, pair.in_key))
    return candidates


@dataclass(frozen=True)
class _Conversion:
    """The facts about converting one pair's money-in amount (internal).

    Attributes:
        gap_cents: How far the converted money-in amount is from the money-out
            amount, in cents (never negative).
        rate_date: The earlier of the two rate dates used.
    """

    gap_cents: int
    rate_date: datetime.date


def _group_money_in_by_date(
    rows: list[PairableRow],
) -> dict[datetime.date, list[PairableRow]]:
    """Group the big enough money-in rows by date (a *date bucket*).

    A money-out row then only looks in the 15 buckets near its own date
    instead of at every row.

    Args:
        rows: Every row; bank and brokerage rows may be mixed.

    Returns:
        `{date: money-in rows of at least CROSS_CURRENCY_MIN_CENTS}`.
    """
    buckets: dict[datetime.date, list[PairableRow]] = {}
    for row in rows:
        if row.amount_cents >= CROSS_CURRENCY_MIN_CENTS:
            buckets.setdefault(row.txn_date, []).append(row)
    return buckets


def _could_pair_before_rates(
    out_row: PairableRow, in_row: PairableRow, known_pairs: set[CandidatePair]
) -> bool:
    """Check every cross-currency rule that does not need an exchange rate.

    Args:
        out_row: A money-out row of at least the minimum size.
        in_row: A money-in row of at least the minimum size, within the window.
        known_pairs: Pairs already on record.

    Returns:
        True if the rows are in different currencies and accounts, are not two
        brokerage rows, and are not already on record.
    """
    if out_row.currency == in_row.currency:
        return False
    if out_row.account_id == in_row.account_id:
        return False
    if out_row.is_brokerage and in_row.is_brokerage:
        return False
    return _make_pair(out_row, in_row) not in known_pairs


def _convert_pair(
    out_row: PairableRow, in_row: PairableRow, rate_book: fx.RateBook
) -> _Conversion | None:
    """Convert the money-in amount into the money-out currency.

    Both rates are the ones for the MONEY-OUT date: that is the day the money
    left, so it is the fair day to compare the two amounts.

    Args:
        out_row: The money-out row.
        in_row: The money-in row.
        rate_book: Stored rates.

    Returns:
        The gap in cents and the earlier rate date, or None when either
        currency has no stored rate near the money-out date.
    """
    out_rate = rate_book.lookup(out_row.currency, out_row.txn_date)
    in_rate = rate_book.lookup(in_row.currency, out_row.txn_date)
    if out_rate is None or in_rate is None:
        return None
    converted_cents = fx.convert_cents(
        in_row.amount_cents, in_rate.per_euro_millionths, out_rate.per_euro_millionths
    )
    return _Conversion(
        gap_cents=abs(converted_cents + out_row.amount_cents),
        rate_date=min(out_rate.rate_date, in_rate.rate_date),
    )


def _within_tolerance(gap_cents: int, out_size_cents: int) -> bool:
    """Say whether a gap is within the cross-currency tolerance.

    Args:
        gap_cents: The gap after converting, in cents.
        out_size_cents: The money-out amount as a positive size.

    Returns:
        True if the gap is at most 3% of the money-out amount. Compared with
        whole-number multiplication, so no division rounds the answer.
    """
    allowed = out_size_cents * CROSS_CURRENCY_TOLERANCE_BASIS_POINTS
    return gap_cents * BASIS_POINTS_PER_WHOLE <= allowed


def _candidates_near(
    out_row: PairableRow, buckets: dict[datetime.date, list[PairableRow]]
) -> list[PairableRow]:
    """Collect the money-in rows within the window of a money-out row.

    Args:
        out_row: The money-out row.
        buckets: Money-in rows by date, from `_group_money_in_by_date`.

    Returns:
        The rows from `TRANSFER_WINDOW_DAYS` before to after the out date.
    """
    nearby = []
    for offset in range(-TRANSFER_WINDOW_DAYS, TRANSFER_WINDOW_DAYS + 1):
        day = out_row.txn_date + datetime.timedelta(days=offset)
        nearby.extend(buckets.get(day, []))
    return nearby


def _matches_for_out_row(
    out_row: PairableRow,
    buckets: dict[datetime.date, list[PairableRow]],
    known_pairs: set[CandidatePair],
    rate_book: fx.RateBook,
) -> tuple[list[CrossCurrencyMatch], bool]:
    """Find the cross-currency partners of one money-out row.

    Args:
        out_row: A money-out row of at least the minimum size.
        buckets: Money-in rows by date.
        known_pairs: Pairs already on record.
        rate_book: Stored rates.

    Returns:
        `(matches, missing_rate)`. `missing_rate` is True when some otherwise
        possible partner could not be checked for lack of a stored rate.
    """
    out_size = -out_row.amount_cents
    matches = []
    missing_rate = False
    for in_row in _candidates_near(out_row, buckets):
        if not _could_pair_before_rates(out_row, in_row, known_pairs):
            continue
        conversion = _convert_pair(out_row, in_row, rate_book)
        if conversion is None:
            missing_rate = True
            continue
        if not _within_tolerance(conversion.gap_cents, out_size):
            continue
        gap_basis_points = money.divide_rounding_half_away(
            conversion.gap_cents * BASIS_POINTS_PER_WHOLE, out_size
        )
        pair = _make_pair(out_row, in_row)
        matches.append(CrossCurrencyMatch(pair, conversion.rate_date, gap_basis_points))
    return matches, missing_rate


def find_cross_currency_candidates(
    rows: list[PairableRow],
    known_pairs: set[CandidatePair],
    rate_book: fx.RateBook,
) -> CrossCurrencySearch:
    """Find pairs in different currencies whose amounts nearly agree.

    Pure: it reads no database and never reaches the internet.

    Args:
        rows: The rows to look at; bank rows and brokerage rows may be mixed.
        known_pairs: Pairs already on record; never proposed again.
        rate_book: The stored exchange rates.

    Returns:
        The matches (ordered by the out row's key then the in row's) and how
        many money-out rows could not be checked for lack of a rate.
    """
    buckets = _group_money_in_by_date(rows)
    matches: list[CrossCurrencyMatch] = []
    rows_without_rate = 0
    for out_row in rows:
        if -out_row.amount_cents < CROSS_CURRENCY_MIN_CENTS:
            continue
        found, missing_rate = _matches_for_out_row(
            out_row, buckets, known_pairs, rate_book
        )
        matches.extend(found)
        if missing_rate:
            rows_without_rate += 1

    matches.sort(key=lambda match: (match.pair.out_key, match.pair.in_key))
    return CrossCurrencySearch(matches, rows_without_rate)


def separate_clear_pairs(
    candidates: list[CandidatePair],
    cross_currency: list[CrossCurrencyMatch] | tuple = (),
    marked: Collection[RowKey] = (),
) -> tuple[list[CandidatePair], list[CandidatePair]]:
    """Split candidates into clear ones and ambiguous ones.

    Args:
        candidates: The result of `find_candidate_pairs` (same currency).
        cross_currency: The matches from `find_cross_currency_candidates`.
        marked: The keys of the rows with a mark.

    Returns:
        `(clear, ambiguous)`. A same-currency candidate is clear when neither
        of its rows has a mark or is in any other candidate, of either kind. A
        cross-currency candidate is never clear. The ambiguous list holds the
        other same-currency candidates in input order, then the
        cross-currency ones.
    """
    cross_pairs = [match.pair for match in cross_currency]

    # Count how many candidates (of either kind) each row is in.
    counts: dict[RowKey, int] = {}
    for pair in candidates + cross_pairs:
        for key in (pair.out_key, pair.in_key):
            counts[key] = counts.get(key, 0) + 1

    clear = []
    ambiguous = []
    for pair in candidates:
        only_candidate = counts[pair.out_key] == 1 and counts[pair.in_key] == 1
        has_mark = pair.out_key in marked or pair.in_key in marked
        if only_candidate and not has_mark:
            clear.append(pair)
        else:
            ambiguous.append(pair)
    ambiguous.extend(cross_pairs)
    return clear, ambiguous


# Rows that may be paired, read from the view (never the raw table). Each
# condition has a reason:
#   split_id IS NULL        a split receipt is pieces, not one movement
#   transfer_pair_id IS NULL it is not already in a confirmed pair
#   amount_cents <> 0       a zero amount has no opposite
#   item_id IS NULL         linking a row to an item says it is a purchase,
#                           cost, or sale, not a transfer
#   NOT EXISTS (...)        it is not linked as a refund or as its purchase, also
#                           while that link is on hold
#   hand category           a correction made by hand beats detection,
#                           except a hand 'transfer' mark, which
#                           only says the same thing detection would
_PAIRABLE_ROWS_SQL = (
    "SELECT transaction_id, account_id, txn_date, amount_cents, currency,"
    " EXISTS (SELECT 1 FROM overrides"
    "   WHERE overrides.transaction_id = v_effective_transactions.transaction_id"
    "   AND overrides.gift_for IS NOT NULL) AS is_marked"
    " FROM v_effective_transactions"
    " WHERE split_id IS NULL AND transfer_pair_id IS NULL AND amount_cents <> 0"
    " AND item_id IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM refund_links"
    "   WHERE refund_links.refund_transaction_id"
    "         = v_effective_transactions.transaction_id"
    "   OR refund_links.purchase_transaction_id"
    "      = v_effective_transactions.transaction_id)"
    " AND (category_source <> 'hand' OR category = 'transfer')"
    " ORDER BY transaction_id"
)

# The bank rows that the query above leaves out because somebody gave them a category
# or broke them up. A broken-up row is one movement again: its pieces are added up here
# only to compare the amount. The other reasons to leave a row out hold for these too.
_SORTED_BY_HAND_SQL = (
    "SELECT transaction_id, account_id, txn_date,"
    " SUM(amount_cents) AS amount_cents, currency, 0 AS is_marked"
    " FROM v_effective_transactions"
    " WHERE transfer_pair_id IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM refund_links"
    "   WHERE refund_links.refund_transaction_id"
    "         = v_effective_transactions.transaction_id"
    "   OR refund_links.purchase_transaction_id"
    "      = v_effective_transactions.transaction_id)"
    " AND (split_id IS NOT NULL"
    "      OR (category_source = 'hand' AND category <> 'transfer'))"
    " GROUP BY transaction_id"
    " HAVING MAX(item_id) IS NULL AND SUM(amount_cents) <> 0"
    " ORDER BY transaction_id"
)

_KNOWN_PAIRS_SQL = (
    "SELECT out_transaction_id, in_transaction_id, out_activity_id, in_activity_id"
    " FROM transfer_pairs"
)

# Brokerage rows that could be one half of a transfer. This is the second of
# the constitution's raw reads ("transfer matching ... only to find the other
# half of a bank transfer"): the amounts are compared, never summed. Each
# condition has a reason:
#   amount_cents IS NOT NULL   a row with no cash amount has no opposite
#   amount_cents <> 0          a zero amount has no opposite
#   NOT EXISTS (...)           the row is not already in a confirmed pair
# The row's description text is never read. Which actions count as cash
# movements is decided in Python by `investments.action_group`, so this page
# and the Investments page always agree.
_BROKERAGE_CASH_ROWS_SQL = (
    "SELECT activity_id, account_id, activity_date, action, symbol,"
    " quantity_ten_thousandths, amount_cents, currency,"
    " EXISTS (SELECT 1 FROM brokerage_marks"
    "   WHERE brokerage_marks.activity_id = investment_activity.activity_id)"
    " AS is_marked"
    " FROM investment_activity"
    " WHERE amount_cents IS NOT NULL AND amount_cents <> 0"
    " AND NOT EXISTS (SELECT 1 FROM transfer_pairs"
    "   WHERE transfer_pairs.status = 'confirmed'"
    "   AND (transfer_pairs.out_activity_id = investment_activity.activity_id"
    "        OR transfer_pairs.in_activity_id = investment_activity.activity_id))"
    " ORDER BY activity_id"
)


def _read_bank_rows(connection: sqlite3.Connection, sql: str) -> list[PairableRow]:
    """Read bank rows that may be paired.

    Args:
        connection: An open connection from `db.connect()`.
        sql: `_PAIRABLE_ROWS_SQL` or `_SORTED_BY_HAND_SQL`.

    Returns:
        The rows, as `PairableRow` values.
    """
    rows = []
    for row in connection.execute(sql).fetchall():
        rows.append(
            PairableRow(
                transaction_id=row["transaction_id"],
                account_id=row["account_id"],
                txn_date=datetime.date.fromisoformat(row["txn_date"]),
                amount_cents=row["amount_cents"],
                currency=row["currency"],
                is_marked=bool(row["is_marked"]),
            )
        )
    return rows


def _read_brokerage_cash_movements(
    connection: sqlite3.Connection,
) -> list[PairableRow]:
    """Read the brokerage rows that could be half of a bank transfer.

    A *brokerage cash movement* is money moved into or out of a brokerage or
    retirement account (Funds Received, Wire Sent, a cash Journal). Buying
    shares, dividends, fees and share journals are not.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The movements, as `PairableRow` values with an `activity_id` and no
        `transaction_id`.
    """
    rows = []
    for row in connection.execute(_BROKERAGE_CASH_ROWS_SQL).fetchall():
        group = investments.action_group(
            row["action"],
            row["symbol"],
            row["quantity_ten_thousandths"],
            row["amount_cents"],
        )
        if group != investments.GROUP_MONEY:
            continue
        rows.append(
            PairableRow(
                transaction_id=None,
                account_id=row["account_id"],
                txn_date=datetime.date.fromisoformat(row["activity_date"]),
                amount_cents=row["amount_cents"],
                currency=row["currency"],
                activity_id=row["activity_id"],
                is_marked=bool(row["is_marked"]),
            )
        )
    return rows


def _read_known_pairs(connection: sqlite3.Connection) -> set[CandidatePair]:
    """Read every pair already on record, confirmed or rejected.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        A set of `CandidatePair` (a frozen dataclass can live in a set).
    """
    known = set()
    for row in connection.execute(_KNOWN_PAIRS_SQL).fetchall():
        known.add(
            CandidatePair(
                out_transaction_id=row["out_transaction_id"],
                in_transaction_id=row["in_transaction_id"],
                out_activity_id=row["out_activity_id"],
                in_activity_id=row["in_activity_id"],
            )
        )
    return known


@dataclass(frozen=True)
class CandidateSet:
    """Every current candidate, sorted into what happens to it.

    Attributes:
        clear: Same-currency candidates whose rows are in no other candidate.
        ambiguous: Every other same-currency candidate, then every
            cross-currency candidate.
        cross_currency: The facts about each cross-currency candidate.
        rows_without_rate: Money-out rows that could not be checked for lack
            of a stored rate.
    """

    clear: list[CandidatePair]
    ambiguous: list[CandidatePair]
    cross_currency: dict[CandidatePair, CrossCurrencyMatch]
    rows_without_rate: int


def _beside_marked_money(
    connection: sqlite3.Connection,
    movements: list[PairableRow],
    known: set[CandidatePair],
) -> tuple[list[CandidatePair], list[CrossCurrencyMatch]]:
    """Find bank rows sorted by hand that may be the other half of marked money.

    Args:
        connection: An open connection from `db.connect()`.
        movements: The brokerage rows, from `_read_brokerage_cash_movements`.
        known: Pairs already on record.

    Returns:
        The candidates in one currency, and those in two. Both are empty at once while
        nothing is marked. All of them wait for a person.
    """
    if not brokerage_moves.has_marks(connection):
        return [], []
    counted = brokerage_moves.counted_accounts(
        brokerage_moves.read_money_rows(connection)
    )
    rows = [
        row
        for row in movements
        if row.is_marked or (row.amount_cents < 0 and row.account_id in counted)
    ]
    rows += _read_bank_rows(connection, _SORTED_BY_HAND_SQL)
    rate_book = fx.load_rate_book(connection, {row.currency for row in rows})
    search = find_cross_currency_candidates(rows, known, rate_book)

    # Two bank rows sorted by hand are no candidate, as everywhere.
    same = [
        pair for pair in find_candidate_pairs(rows, known) if _has_brokerage_half(pair)
    ]
    cross = [match for match in search.matches if _has_brokerage_half(match.pair)]
    return same, cross


def _has_brokerage_half(pair: CandidatePair) -> bool:
    """Say whether one half of a pair is a brokerage row."""
    return pair.out_activity_id is not None or pair.in_activity_id is not None


def current_candidates(connection: sqlite3.Connection) -> CandidateSet:
    """Work out the clear and ambiguous candidates right now.

    Bank rows and brokerage cash movements go into ONE list, so a bank row
    with a savings partner and a brokerage partner is in two candidates and
    both wait for the user (neither kind wins a tie). Stored exchange rates are
    read but never fetched: matching makes no internet call.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The candidates, sorted.
    """
    movements = _read_brokerage_cash_movements(connection)
    rows = [*_read_bank_rows(connection, _PAIRABLE_ROWS_SQL), *movements]
    known = _read_known_pairs(connection)

    currencies = {row.currency for row in rows}
    rate_book = fx.load_rate_book(connection, currencies)
    search = find_cross_currency_candidates(rows, known, rate_book)

    same_currency = find_candidate_pairs(rows, known)
    clear, ambiguous = separate_clear_pairs(
        same_currency, search.matches, {row.key for row in rows if row.is_marked}
    )
    by_hand, by_hand_cross = _beside_marked_money(connection, movements, known)
    return CandidateSet(
        clear=clear,
        ambiguous=[*ambiguous, *by_hand, *(match.pair for match in by_hand_cross)],
        cross_currency={
            match.pair: match for match in [*search.matches, *by_hand_cross]
        },
        rows_without_rate=search.rows_without_rate,
    )
