"""Finding the purchase a refund most likely belongs to.

How it fits the app: on the Transactions page an unlinked refund with a likely purchase
says "Refund of 2026-03-12?". This file works that out each time the list is read. It
stores nothing and changes no figure: only pressing Link does
(`finance/refund_links.py`).

What is suggested, best first. The purchase is
always on or before the refund's date:

1. the same shop, and what is LEFT of the purchase is close to the refund (within 6%);
2. the same shop, with more left than the refund (part of the purchase came back);
3. another shop, but exactly the same amount in the same currency.

The first two look back a year, the third 90 days. Within a line the newest wins.

Two ideas used below:

- "What is left" of a purchase is its size minus the refunds already linked to it. A
  refund in another currency is converted at the refund's own date first. For a whole
  broken-up receipt it is what is left of each piece, added up. A piece of which too
  much came back counts as nothing left: it takes nothing away from the others.
- "Same shop" means the same *merchant key* (`recurring.merchant_key`): the bank's text
  cleaned of store numbers. A text that names no shop (a bare PayPal payment, or no
  letters at all) is never the same shop as anything.
"""

import datetime
import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import pandas as pd

from finance import categories, fx, recurring
from finance.merchant_text import PAYPAL_MERCHANT
from finance.refund_guards import RowRef

# How far what is left may be from the refund to call the two amounts "close", in
# hundredths of a percent. It is only for suggestions: a wrong one costs a click. The
# transfers keep their own, stricter number, because a wrong transfer takes money out
# of the figures.
SUGGESTION_TOLERANCE_BASIS_POINTS = 600
WHOLE_IN_BASIS_POINTS = 10_000

SAME_SHOP_DAYS = 365
OTHER_SHOP_DAYS = 90

SAME_AMOUNT = "same_amount"
BIGGER_PURCHASE = "bigger_purchase"
SAME_AMOUNT_ELSEWHERE = "same_amount_elsewhere"

# Money out that can be a purchase. The view leaves hidden duplicates out already.
_PURCHASES_SQL = (
    "SELECT transaction_id, split_id, txn_date, amount_cents, currency, description"
    " FROM v_effective_transactions"
    " WHERE amount_cents < 0 AND category <> ? AND transfer_pair_id IS NULL"
)
_PURCHASES_BETWEEN_SQL = _PURCHASES_SQL + " AND txn_date BETWEEN ? AND ?"
_ONE_PURCHASE_SQL = _PURCHASES_SQL + " AND transaction_id = ? ORDER BY piece_number"

# Every refund that already lowers a purchase, with that purchase. `json_each` turns the
# list of ids, given as one text value, into rows.
_REFUNDS_OF_SQL = (
    "SELECT link.purchase_transaction_id, link.purchase_split_id,"
    " refund.txn_date, refund.amount_cents, refund.currency"
    " FROM refund_links AS link JOIN v_effective_transactions AS refund"
    " ON refund.transaction_id = link.refund_transaction_id"
    " AND refund.split_id IS link.refund_split_id"
    " WHERE refund.refund_link_on_hold = 0 AND link.purchase_transaction_id"
    " IN (SELECT value FROM json_each(?))"
)


@dataclass(frozen=True)
class Suggestion:
    """The likely purchase of a refund.

    Attributes:
        purchase: The row or piece. A broken-up receipt is suggested as a whole: its
            transaction with None for the piece.
        txn_date: The purchase's date, `YYYY-MM-DD`.
        reason: `same_amount`, `bigger_purchase`, or `same_amount_elsewhere`.
    """

    purchase: RowRef
    txn_date: str
    reason: str


@dataclass(frozen=True)
class MoneyLeft:
    """What is left of a purchase after the refunds linked to it so far.

    Attributes:
        left_cents: In the purchase's currency, more than zero while something is left.
            None when a missing exchange rate means it cannot be worked out.
        currency: The purchase's currency.
        is_approximate: True when a refund in another currency was converted.
    """

    left_cents: int | None
    currency: str
    is_approximate: bool


@dataclass(frozen=True)
class PieceLeft:
    """One piece of a broken-up receipt, with what is left of it.

    Attributes:
        split_id: The piece.
        size_cents: What it cost, as a positive number.
        left_cents: What is left, 0 when too much came back already. None when a missing
            exchange rate means it cannot be worked out.
    """

    split_id: int
    size_cents: int
    left_cents: int | None


@dataclass
class _Purchase:
    """A purchase while its money left is being worked out.

    Attributes:
        row: The row, or the whole receipt when it is broken up.
        txn_date: Its date.
        currency: Its currency.
        description: The bank's text.
        piece_sizes: What each piece cost, as a positive number, by its `split_id`. A
            row that is not broken up has one entry, under None.
        refunds: The refunds linked to it, or to one of its pieces.
    """

    row: RowRef
    txn_date: datetime.date
    currency: str
    description: str
    piece_sizes: dict[int | None, int] = field(default_factory=dict)
    refunds: list[sqlite3.Row] = field(default_factory=list)

    @property
    def size_cents(self) -> int:
        """What the whole purchase cost, as a positive number."""
        return sum(self.piece_sizes.values())


# --- Which money in gets a suggestion ---------------------------------------------


def may_match_by_amount(row: Mapping[str, object]) -> bool:
    """Say whether another shop's purchase of the same amount may be suggested.

    Only for money that counts as a refund already. Wages, or a friend paying back, can
    equal some purchase by chance.

    Args:
        row: A row of the view, as a dict.

    Returns:
        True for a refund, False for money that is income by default.
    """
    return row["money_in_kind"] == "refund"


def can_have_suggestion(row: Mapping[str, object]) -> bool:
    """Say whether the app may suggest a purchase for a row at all.

    Args:
        row: A row of the view, as a dict (a missing value is None or pandas' NA).

    Returns:
        True for unlinked money in that counts as a refund, or as income only because of
        its account's type, with nothing decided about its category. Never for a
        transfer, a resale, or a row answered "No purchase".
    """
    if row["amount_cents"] <= 0 or row["category"] == categories.TRANSFER_NAME:
        return False
    if pd.notna(row["refund_link_id"]) or pd.notna(row["transfer_pair_id"]):
        return False
    if row["has_no_purchase"] or row["item_role"] == "sale":
        return False
    if may_match_by_amount(row):
        return True
    is_income_by_default = row["money_in_kind"] == "income" and row["kind_is_default"]
    return bool(is_income_by_default and row["category_source"] == "none")


# --- What is left of a purchase ----------------------------------------------------


def _group_purchases(rows: Iterable[sqlite3.Row]) -> dict[int, _Purchase]:
    """Turn money-out rows into purchases, one for each bank row.

    Args:
        rows: Rows of `_PURCHASES_SQL`. The pieces of a receipt are added together; a
            piece that is a transfer is not among them.

    Returns:
        The purchases by transaction id.
    """
    purchases: dict[int, _Purchase] = {}
    for row in rows:
        purchase = purchases.get(row["transaction_id"])
        if purchase is None:
            purchase = _Purchase(
                (row["transaction_id"], None),
                datetime.date.fromisoformat(row["txn_date"]),
                row["currency"],
                row["description"],
            )
            purchases[row["transaction_id"]] = purchase
        purchase.piece_sizes[row["split_id"]] = -row["amount_cents"]
    return purchases


def _add_refunds(
    connection: sqlite3.Connection, purchases: dict[int, _Purchase]
) -> None:
    """Attach the refunds linked so far to each purchase.

    Args:
        connection: An open connection from `db.connect()`.
        purchases: From `_group_purchases`; changed in place.
    """
    ids = json.dumps(sorted(purchases))
    for refund in connection.execute(_REFUNDS_OF_SQL, (ids,)).fetchall():
        purchase = purchases[refund["purchase_transaction_id"]]
        # When only one piece was asked for, its siblings' refunds are not its own.
        if refund["purchase_split_id"] in purchase.piece_sizes:
            purchase.refunds.append(refund)


def _left_by_piece(
    purchase: _Purchase, rate_book: fx.RateBook
) -> dict[int | None, int | None]:
    """Subtract each refund from the piece it is linked to.

    Args:
        purchase: The purchase with its refunds.
        rate_book: The stored exchange rates of every currency involved.

    Returns:
        What is left of each piece, by `split_id`: below zero when too much came back,
        None when a rate is missing.
    """
    left: dict[int | None, int | None] = dict(purchase.piece_sizes)
    for refund in purchase.refunds:
        piece = refund["purchase_split_id"]
        cents = in_currency(refund, purchase.currency, rate_book)
        so_far = left[piece]
        left[piece] = None if cents is None or so_far is None else so_far - cents
    return left


def _left_of(purchase: _Purchase, rate_book: fx.RateBook) -> MoneyLeft:
    """Work out what is left of a whole purchase.

    Args:
        purchase: The purchase with its refunds.
        rate_book: The stored exchange rates of every currency involved.

    Returns:
        What is left. For one row or one piece it can be below zero.
    """
    left = list(_left_by_piece(purchase, rate_book).values())
    if None in left:
        return MoneyLeft(None, purchase.currency, True)
    # A piece below zero must not hide what is left of the other pieces.
    left_cents = left[0] if len(left) == 1 else sum(max(0, cents) for cents in left)
    is_approximate = any(
        refund["currency"] != purchase.currency for refund in purchase.refunds
    )
    return MoneyLeft(left_cents, purchase.currency, is_approximate)


def in_currency(
    row: Mapping[str, object], currency: str, rate_book: fx.RateBook
) -> int | None:
    """Convert a row's amount at the row's own date.

    Args:
        row: Anything with `amount_cents`, `currency` and `txn_date`.
        currency: The currency to convert into.
        rate_book: The stored exchange rates.

    Returns:
        The cents, or None when a rate is missing.
    """
    day = datetime.date.fromisoformat(row["txn_date"])
    return fx.convert_with_book(
        row["amount_cents"], row["currency"], day, currency, rate_book
    )


def _read_purchase(
    connection: sqlite3.Connection, purchase: RowRef
) -> tuple[_Purchase, fx.RateBook] | None:
    """Read one purchase with its refunds, and the exchange rates they need.

    Args:
        connection: An open connection from `db.connect()`.
        purchase: As in `money_left`.

    Returns:
        Both, or None when there is no such purchase (hidden, or a transfer).
    """
    transaction_id, split_id = purchase
    rows = connection.execute(
        _ONE_PURCHASE_SQL, (categories.TRANSFER_NAME, transaction_id)
    ).fetchall()
    if split_id is not None:
        rows = [row for row in rows if row["split_id"] == split_id]
    purchases = _group_purchases(rows)
    if not purchases:
        return None
    _add_refunds(connection, purchases)
    found = purchases[transaction_id]
    currencies = {found.currency} | {refund["currency"] for refund in found.refunds}
    return found, fx.load_rate_book(connection, currencies)


def money_left(connection: sqlite3.Connection, purchase: RowRef) -> MoneyLeft | None:
    """Work out what is left of one purchase.

    Args:
        connection: An open connection from `db.connect()`.
        purchase: The row or piece. A broken-up receipt with None for the piece means
            the whole receipt.

    Returns:
        What is left, or None when there is no such purchase (hidden, or a transfer).
    """
    found = _read_purchase(connection, purchase)
    return None if found is None else _left_of(*found)


def left_of_pieces(
    connection: sqlite3.Connection, transaction_id: int
) -> tuple[list[PieceLeft], str] | None:
    """Work out what is left of each piece of a broken-up receipt.

    `money_left` of the whole receipt adds up the same numbers, so a refund is shared by
    what the window's warning goes by.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The receipt.

    Returns:
        The pieces in order, without one that is a transfer, and the receipt's currency.
        None when it is not broken up (any more), or is all transfer.
    """
    found = _read_purchase(connection, (transaction_id, None))
    if found is None or None in found[0].piece_sizes:
        return None
    purchase, rate_book = found
    pieces = [
        PieceLeft(
            split_id,
            purchase.piece_sizes[split_id],
            left_cents=None if left is None else max(0, left),
        )
        for split_id, left in _left_by_piece(purchase, rate_book).items()
    ]
    return pieces, purchase.currency


# --- Choosing the purchase ------------------------------------------------------------


@dataclass(frozen=True)
class _Candidate:
    """A purchase with something left, ready to be compared with refunds.

    Attributes:
        purchase: The purchase.
        left_cents: What is left of it, more than zero.
    """

    purchase: _Purchase
    left_cents: int


def shop_of(description: str) -> str | None:
    """Name the shop a bank text is from.

    Args:
        description: The bank's text.

    Returns:
        The merchant key, or None when the text names no shop.
    """
    key = recurring.merchant_key(description)
    return None if key in ("", PAYPAL_MERCHANT) else key


def _is_close(left_cents: int, refund_cents: int) -> bool:
    """Say whether two amounts are within 6% of the refund, in whole numbers."""
    difference = abs(left_cents - refund_cents) * WHOLE_IN_BASIS_POINTS
    return difference <= refund_cents * SUGGESTION_TOLERANCE_BASIS_POINTS


def _read_candidates(
    connection: sqlite3.Connection, refunds: list[Mapping[str, object]]
) -> tuple[list[_Candidate], fx.RateBook]:
    """Read every purchase that could belong to one of the refunds, in one read.

    Args:
        connection: An open connection from `db.connect()`.
        refunds: The rows to find a purchase for; at least one.

    Returns:
        The purchases with something left, newest first, and the exchange rates.
    """
    days = [datetime.date.fromisoformat(refund["txn_date"]) for refund in refunds]
    first_day = min(days) - datetime.timedelta(days=SAME_SHOP_DAYS)
    rows = connection.execute(
        _PURCHASES_BETWEEN_SQL,
        (categories.TRANSFER_NAME, first_day.isoformat(), max(days).isoformat()),
    ).fetchall()
    purchases = _group_purchases(rows)
    _add_refunds(connection, purchases)

    currencies = {str(refund["currency"]) for refund in refunds}
    for purchase in purchases.values():
        currencies.add(purchase.currency)
        currencies |= {refund["currency"] for refund in purchase.refunds}
    rate_book = fx.load_rate_book(connection, currencies)

    candidates = []
    for purchase in purchases.values():
        left = _left_of(purchase, rate_book).left_cents
        if left is not None and left > 0:
            candidates.append(_Candidate(purchase, left))
    candidates.sort(
        key=lambda one: (one.purchase.txn_date, one.purchase.row[0]), reverse=True
    )
    return candidates, rate_book


def _pick_same_shop(
    refund: Mapping[str, object], candidates: list[_Candidate], rate_book: fx.RateBook
) -> Suggestion | None:
    """Pick the best purchase from the refund's own shop (lines 1 and 2).

    Args:
        refund: The refund's row.
        candidates: The purchases from the same shop, newest first.
        rate_book: The stored exchange rates.

    Returns:
        The newest purchase with about the same left, else the newest with more left.
    """
    refund_day = datetime.date.fromisoformat(refund["txn_date"])
    bigger = None
    for candidate in candidates:
        purchase = candidate.purchase
        age = (refund_day - purchase.txn_date).days
        if not 0 <= age <= SAME_SHOP_DAYS:
            continue
        refund_cents = in_currency(refund, purchase.currency, rate_book)
        if refund_cents is None:
            continue
        day = purchase.txn_date.isoformat()
        if _is_close(candidate.left_cents, refund_cents):
            return Suggestion(purchase.row, day, SAME_AMOUNT)
        if bigger is None and candidate.left_cents > refund_cents:
            bigger = Suggestion(purchase.row, day, BIGGER_PURCHASE)
    return bigger


def _pick_same_amount(
    refund: Mapping[str, object], candidates: list[_Candidate]
) -> Suggestion | None:
    """Pick the newest purchase of exactly the refund's amount (line 3).

    Args:
        refund: The refund's row.
        candidates: The purchases of this amount and currency, newest first.

    Returns:
        The newest one of the last 90 days with nothing refunded yet, or None.
    """
    refund_day = datetime.date.fromisoformat(refund["txn_date"])
    for candidate in candidates:
        purchase = candidate.purchase
        age = (refund_day - purchase.txn_date).days
        if 0 <= age <= OTHER_SHOP_DAYS and candidate.left_cents == purchase.size_cents:
            day = purchase.txn_date.isoformat()
            return Suggestion(purchase.row, day, SAME_AMOUNT_ELSEWHERE)
    return None


def find_for_rows(
    connection: sqlite3.Connection, rows: Iterable[Mapping[str, object]]
) -> dict[RowRef, Suggestion]:
    """Find the likely purchase of every row that may have one.

    The purchases are read once for the whole list, and only when some row in it may
    have a suggestion.

    Args:
        connection: An open connection from `db.connect()`.
        rows: Rows of the view as dicts, any mix; the others are skipped.

    Returns:
        The suggestions, by `(transaction_id, split_id)`. A row without one is missing.
    """
    refunds = [row for row in rows if can_have_suggestion(row)]
    if not refunds:
        return {}
    candidates, rate_book = _read_candidates(connection, refunds)

    # Two lookup tables, so no refund has to be held against every purchase.
    by_shop: dict[str, list[_Candidate]] = {}
    by_amount: dict[tuple[int, str], list[_Candidate]] = {}
    for candidate in candidates:
        purchase = candidate.purchase
        shop = shop_of(purchase.description)
        if shop is not None:
            by_shop.setdefault(shop, []).append(candidate)
        amount = (purchase.size_cents, purchase.currency)
        by_amount.setdefault(amount, []).append(candidate)

    found = {}
    for refund in refunds:
        shop = shop_of(str(refund["description"]))
        same_shop = by_shop.get(shop, []) if shop is not None else []
        suggestion = _pick_same_shop(refund, same_shop, rate_book)
        if suggestion is None and may_match_by_amount(refund):
            amount = (int(refund["amount_cents"]), str(refund["currency"]))
            suggestion = _pick_same_amount(refund, by_amount.get(amount, []))
        if suggestion is not None:
            found[_row_ref(refund)] = suggestion
    return found


def _row_ref(row: Mapping[str, object]) -> RowRef:
    """Name a row by its transaction and piece, in plain Python numbers."""
    split_id = row["split_id"]
    return int(row["transaction_id"]), None if pd.isna(split_id) else int(split_id)


def find_likely_purchase(
    connection: sqlite3.Connection, refund: RowRef
) -> Suggestion | None:
    """Find the likely purchase of one refund.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.

    Returns:
        The suggestion, or None when there is none or the row is gone.
    """
    row = connection.execute(
        "SELECT * FROM v_effective_transactions"
        " WHERE transaction_id = ? AND split_id IS ?",
        refund,
    ).fetchone()
    if row is None:
        return None
    return find_for_rows(connection, [dict(row)]).get(refund)
