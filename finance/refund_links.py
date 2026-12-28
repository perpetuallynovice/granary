"""Linking a refund to the purchase it cancels, and undoing that.

How it fits the app: a refund often comes weeks or months after the purchase. Without a
link it lowers the month it arrived in. With one it counts where its purchase counts:
same month, category, person, place, flight and item, so the two cancel out. The refund
window on the Transactions page (`app/components/refund_window.py`) calls this file.

A link stores only which two rows belong together (`refund_links`, `schema.sql`). The
view `v_effective_transactions` does the rest each time it is read. No bank row and no
choice made by hand is changed, so unlinking restores every figure exactly.

A purchase that was broken up into pieces has no single category. For "the whole receipt
came back" the refund is broken up too, in proportion to what is left of each piece and
exact to the cent, and each part is linked to its piece (`link_to_receipt`). Unlinking
puts it together again.

Every function that changes something does so in one database *transaction*: a group of
changes that is kept or undone as a whole.
"""

import datetime
import hashlib
import sqlite3
from dataclasses import dataclass

from finance import (
    categories,
    change_preview,
    db,
    deleted_guards,
    fx,
    queries,
    refund_guards,
    refund_suggestions,
    shop_memory,
    splits,
)
from finance.refund_guards import RowRef

GONE_MESSAGE = "This row changed meanwhile. Close the window and look again."
LINK_GONE_MESSAGE = "That link no longer exists."
SAME_ROW_MESSAGE = "A row cannot be linked to itself."
ALREADY_LINKED_MESSAGE = "This refund is already linked to a purchase."
PURCHASE_DELETED_MESSAGE = (
    "This refund is linked to a deleted purchase. Restore that one first, then unlink"
    " the two."
)
NOT_MONEY_IN_MESSAGE = "Only money coming in can be a refund."
NOT_MONEY_OUT_MESSAGE = "A purchase must be money going out."
PAIRED_MESSAGE = "One of these rows is part of a transfer. Undo the transfer first."
TRANSFER_CATEGORY_MESSAGE = (
    "One of these rows has the category transfer. Give it another category first."
)
RESALE_MESSAGE = (
    "This money is linked to an item as a sale. Unlink it from the item first."
)
HIDDEN_MESSAGE = (
    "One of these rows is hidden as a possible duplicate. Decide that on the"
    " Duplicates page first."
)
PIECE_FIRST_MESSAGE = "This row is broken up. Link one of its pieces instead."
REFUND_IS_A_PIECE_MESSAGE = (
    "This refund is a piece of a broken-up row, so it cannot be shared over a whole"
    " receipt. Choose which piece came back."
)

# Who a row counts under. The person filter and "paid by" charts go by the first, the
# People page by the second.
PAID_BY = "paid_by"
FUNDED_BY = "funded_by"
# What else decides a figure: shared or personal, the Map, the cost of a flight or an
# item, and what a category also holds as an extra.
_OTHER_DECIDING_COLUMNS = (
    "for_whom",
    "for_people",
    "place_id",
    "omit_from_map",
    "flight_id",
    "item_id",
    "extra_categories",
)

NOTES_SEPARATOR = "; "
_DATA_VERSION_SQL = "PRAGMA data_version"
# A part of a shared refund with something of its own: a value, or no link
# made by sharing (then the piece itself was added by hand). An item is not possible:
# the database refuses one on a linked refund.
_PART_BY_HAND_SQL = (
    "SELECT 1 FROM transaction_splits AS part WHERE parent_transaction_id = ?"
    " AND (category IS NOT NULL OR for_whom IS NOT NULL OR place_id IS NOT NULL"
    " OR for_people IS NOT NULL"
    " OR omit_from_map IS NOT NULL OR extras_by_hand = 1"
    " OR NOT EXISTS (SELECT 1 FROM refund_links"
    " WHERE refund_split_id = part.split_id AND made_by_sharing = 1))"
)

# Read from the view BEFORE links, because the question is about the row's own category.
_ROW_SQL = (
    "SELECT v.amount_cents, v.category, v.item_role, v.transfer_pair_id"
    " FROM v_transactions_before_links AS v"
    " WHERE v.transaction_id = ? AND v.split_id IS ?"
)
_INSERT_LINK_SQL = (
    "INSERT INTO refund_links (refund_transaction_id, refund_split_id,"
    " purchase_transaction_id, purchase_split_id, made_by_sharing, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?)"
)
_CLEAR_NO_PURCHASE_SQL = (
    "DELETE FROM refunds_without_purchase WHERE transaction_id = ? AND split_id IS ?"
)
# Is this refund linked to a purchase that is deleted now? Such a link rests.
_PURCHASE_IS_DELETED_SQL = (
    "SELECT 1 FROM refund_links AS link JOIN deleted_transactions AS gone"
    " ON gone.transaction_id = link.purchase_transaction_id"
    " WHERE link.refund_transaction_id = ? AND link.refund_split_id IS ?"
)
# The links a row is in, on either side.
_LINKS_OF_SQL = (
    "SELECT * FROM refund_links"
    " WHERE (refund_transaction_id = ?1 AND refund_split_id IS ?2)"
    " OR (purchase_transaction_id = ?1 AND purchase_split_id IS ?2)"
)
_SHOWN_ROW_SQL = (
    "SELECT txn_date, amount_cents, currency, description, account_name,"
    " refund_link_on_hold FROM v_effective_transactions"
    " WHERE transaction_id = ? AND split_id IS ?"
)


class RefundLinkError(ValueError):
    """A link was refused; nothing was saved. The message is written for the screen."""


@dataclass(frozen=True)
class LinkedRow:
    """The row on the other side of a refund link, for the linked window.

    Attributes:
        refund_link_id: The link, for `unlink`.
        row: `(transaction_id, split_id)` of the other row.
        txn_date: Its own date, `YYYY-MM-DD`.
        amount_cents: Its amount, in its own currency.
        currency: That currency's code.
        description: The bank's text.
        account_name: Its account.
        is_on_hold: True while one of the two rows is a transfer, so the link does
            nothing. (A link with a deleted row is on hold too, but not listed.)
        made_by_sharing: True when the refund was shared over a whole receipt.
            Unlinking one part then unlinks them all.
        stays_apart: True for such a refund when unlinking cannot put its parts
            together again, because something was set by hand on one of them.
    """

    refund_link_id: int
    row: RowRef
    txn_date: str
    amount_cents: int
    currency: str
    description: str
    account_name: str
    is_on_hold: bool
    made_by_sharing: bool
    stays_apart: bool


@dataclass(frozen=True)
class PersonChange:
    """A refund that would count under another person once it is linked.

    Attributes:
        field: `paid_by` or `funded_by`. A row on which nobody is chosen as "Funded by"
            is funded by who paid it, like on the People page.
        person_before: The id of the set of people it counts under now.
        person_after: Who it would count under.
    """

    field: str
    person_before: str
    person_after: str


@dataclass(frozen=True)
class LinkPreview:
    """What a link would do, for the refund window. Nothing is stored yet.

    Attributes:
        changes: Every month and category whose income or spending would change.
        earlier_years: The changed years before the current one, such as `(2025,)`.
        purchase_currency: The currency of the three amounts below.
        refund_cents: The refund in that currency; None without an exchange rate.
        left_before_cents: What is left of the purchase now, before this link; None when
            it cannot be worked out.
        more_than_left_cents: How much the refund is bigger than that, or 0.
        left_is_approximate: True when an amount above was converted.
        has_no_rate: True when the refund has no exchange rate, so the changes are
            listed in its own currency and stay out of the converted figures.
        people: Where the refund would count under another person. It can do so while no
            month and no category changes.
        moves_something_else: True when its place, "No location", flight, item,
            extra categories, or shared or personal would change. The Map or an item's
            cost, for example, can then change.
    """

    changes: tuple[change_preview.MonthChange, ...]
    earlier_years: tuple[int, ...]
    purchase_currency: str
    refund_cents: int | None
    left_before_cents: int | None
    more_than_left_cents: int
    left_is_approximate: bool
    has_no_rate: bool
    people: tuple[PersonChange, ...]
    moves_something_else: bool

    @property
    def changes_no_figure(self) -> bool:
        """True when the link would only connect the two rows."""
        return not (self.changes or self.people or self.moves_something_else)

    @property
    def fingerprint(self) -> str:
        """A short code that stands for exactly these changes and what is left.

        The window hands it back with Link. If the changes are different by then (the
        purchase was broken up in another window, say), so is the code.
        """
        # `repr` writes the changes as one text; a hash turns a text into a short code.
        shown = repr(
            (
                self.changes,
                self.left_before_cents,
                self.more_than_left_cents,
                self.people,
                self.moves_something_else,
            )
        )
        return hashlib.sha256(shown.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _pieces_of(connection: sqlite3.Connection, transaction_id: int) -> list[int]:
    """List the ids of a row's pieces, in order; empty when it is not broken up."""
    rows = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE parent_transaction_id = ?"
        " ORDER BY piece_number",
        (transaction_id,),
    ).fetchall()
    return [row["split_id"] for row in rows]


def _read_side(connection: sqlite3.Connection, row: RowRef) -> sqlite3.Row:
    """Read one side of a link and refuse what can be on neither side.

    Args:
        connection: An open connection from `db.connect()`.
        row: The refund, or the purchase.

    Returns:
        Its amount, own category and item role.

    Raises:
        RefundLinkError: If the row is broken up, hidden, gone, or a transfer.
    """
    found = connection.execute(_ROW_SQL, row).fetchone()
    if found is None:
        raise RefundLinkError(_why_not_in_the_view(connection, row))
    if found["transfer_pair_id"] is not None:
        raise RefundLinkError(PAIRED_MESSAGE)
    if found["category"] == categories.TRANSFER_NAME:
        raise RefundLinkError(TRANSFER_CATEGORY_MESSAGE)
    return found


def _why_not_in_the_view(connection: sqlite3.Connection, row: RowRef) -> str:
    """Say why the view does not show a row."""
    transaction_id, split_id = row
    if deleted_guards.is_deleted(connection, transaction_id):
        return deleted_guards.DELETED_MESSAGE
    if split_id is None and _pieces_of(connection, transaction_id):
        return PIECE_FIRST_MESSAGE
    hidden = connection.execute(
        "SELECT 1 FROM possible_duplicates"
        " WHERE transaction_id = ? AND status IN ('waiting', 'confirmed')",
        (transaction_id,),
    ).fetchone()
    return GONE_MESSAGE if hidden is None else HIDDEN_MESSAGE


def _check_refund(connection: sqlite3.Connection, refund: RowRef) -> int:
    """Refuse a row that cannot be linked as a refund.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)`.

    Returns:
        Its amount in cents, more than zero.

    Raises:
        RefundLinkError: Saying what to do first.
    """
    deleted_guards.refuse_deleted(connection, refund[0], RefundLinkError)
    if connection.execute(_PURCHASE_IS_DELETED_SQL, refund).fetchone():
        raise RefundLinkError(PURCHASE_DELETED_MESSAGE)
    if refund_guards.is_linked_refund(connection, refund):
        raise RefundLinkError(ALREADY_LINKED_MESSAGE)
    row = _read_side(connection, refund)
    if row["amount_cents"] <= 0:
        raise RefundLinkError(NOT_MONEY_IN_MESSAGE)
    if row["item_role"] is not None:
        raise RefundLinkError(RESALE_MESSAGE)
    return row["amount_cents"]


# ---------------------------------------------------------------------------
# Linking
# ---------------------------------------------------------------------------


def link(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase: RowRef,
    now: datetime.datetime | None = None,
) -> int:
    """Link a refund to the row or piece it cancels.

    An earlier "No purchase" answer is cleared. A purchase can have several refunds, and
    a refund may be bigger than the purchase: the window warns, and this allows it.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        purchase: `(transaction_id, split_id)` of the money out. For a broken-up receipt
            this is one piece; `link_to_receipt` does the whole.
        now: The time to record (tests pass a fixed one).

    Returns:
        The new `refund_link_id`.

    Raises:
        RefundLinkError: If the two cannot be linked. Nothing is stored.
    """
    with db.write_transaction(connection):
        return _link_in_open_transaction(connection, refund, purchase, now)


def _link_in_open_transaction(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase: RowRef,
    now: datetime.datetime | None,
    made_by_sharing: bool = False,
) -> int:
    """Check and store one link, inside a transaction the caller opened.

    Args:
        connection: An open connection, inside a write transaction.
        refund: The money in.
        purchase: The money out.
        now: The time to record.
        made_by_sharing: True when the refund was broken up for this.

    Returns:
        The new `refund_link_id`.

    Raises:
        RefundLinkError: If the two cannot be linked.
    """
    if refund[0] == purchase[0]:
        raise RefundLinkError(SAME_ROW_MESSAGE)
    _check_refund(connection, refund)
    if _read_side(connection, purchase)["amount_cents"] >= 0:
        raise RefundLinkError(NOT_MONEY_OUT_MESSAGE)
    # The trigger `refund_link_clears_no_purchase` removes a "No purchase" answer.
    cursor = connection.execute(
        _INSERT_LINK_SQL, (*refund, *purchase, int(made_by_sharing), db.timestamp(now))
    )
    return int(cursor.lastrowid)


def link_to_receipt(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase_transaction_id: int,
    now: datetime.datetime | None = None,
) -> list[int]:
    """Link a refund to a whole broken-up receipt, shared over its pieces.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, None)` of the money in. A piece cannot be shared.
        purchase_transaction_id: The receipt.
        now: The time to record.

    Returns:
        The new links' ids, in the order of the pieces.

    Raises:
        RefundLinkError: If it cannot be done. Nothing is stored, not even the break-up.
    """
    with db.write_transaction(connection):
        return _share_in_open_transaction(
            connection, refund, purchase_transaction_id, now
        )


def _refund_in(
    connection: sqlite3.Connection, refund: RowRef, currency: str
) -> tuple[int | None, bool]:
    """Convert a refund into its purchase's currency, to compare the two.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        currency: The purchase's currency.

    Returns:
        The cents (None without an exchange rate), and whether they were converted.
    """
    row = connection.execute(
        "SELECT amount_cents, currency, txn_date FROM v_transactions_before_links"
        " WHERE transaction_id = ? AND split_id IS ?",
        refund,
    ).fetchone()
    rate_book = fx.load_rate_book(connection, {row["currency"], currency})
    cents = refund_suggestions.in_currency(row, currency, rate_book)
    return cents, row["currency"] != currency


def _weights_for_sharing(
    pieces: list[refund_suggestions.PieceLeft], refund_cents: int | None
) -> list[int]:
    """Decide in which proportions a refund goes to the pieces of a receipt.

    Example: 60.00 Groceries and 40.00 Home goods, and the 40.00 came back already. A
    refund of 50.00 then goes to Groceries only. A refund of 70.00 is 10.00 more than
    what is left, and that extra is shared 6 to 4: 66.00 and 4.00.

    Args:
        pieces: The pieces, with what is left of each.
        refund_cents: The refund in the receipt's currency; None without a rate.

    Returns:
        One whole number per piece, not all of them zero.
    """
    sizes = [piece.size_cents for piece in pieces]
    left = [piece.left_cents for piece in pieces if piece.left_cents is not None]
    # Not known for some piece, or nothing left at all: only the sizes say anything.
    if len(left) < len(pieces) or sum(left) == 0:
        return sizes
    if refund_cents is None or refund_cents <= sum(left):
        return left

    # Every piece gets all that is left of it, and its share of the extra.
    extra = splits.allocate_proportionally(refund_cents - sum(left), sizes)
    return [own + more for own, more in zip(left, extra, strict=True)]


def _shares_of_receipt(
    connection: sqlite3.Connection, refund: RowRef, purchase_transaction_id: int
) -> list[tuple[int, int]]:
    """Share a refund over a receipt's pieces, by what is left of each.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, None)` of the money in.
        purchase_transaction_id: The receipt.

    Returns:
        `(piece's split_id, cents)` pairs that add up to the refund exactly. A piece
        that is a transfer gets nothing, and neither does one whose share is 0 cents,
        such as a piece that came back in full already.

    Raises:
        RefundLinkError: If the receipt is not broken up any more, or is all transfer.
    """
    found = refund_suggestions.left_of_pieces(connection, purchase_transaction_id)
    if found is None:
        raise RefundLinkError(GONE_MESSAGE)
    pieces, currency = found
    in_receipt_currency, _is_converted = _refund_in(connection, refund, currency)
    weights = _weights_for_sharing(pieces, in_receipt_currency)

    # The refund's own cents are shared, in its own currency, so the parts add up to it
    # exactly. In one currency a refund that is too big gives each piece its weight.
    refund_cents = _check_refund(connection, refund)
    shares = splits.allocate_proportionally(refund_cents, weights)
    return [
        (piece.split_id, share)
        for piece, share in zip(pieces, shares, strict=True)
        if share != 0
    ]


def _share_in_open_transaction(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase_transaction_id: int,
    now: datetime.datetime | None,
) -> list[int]:
    """Do the work of `link_to_receipt` inside a transaction the caller opened.

    Args:
        connection: An open connection, inside a write transaction.
        refund: The money in, a whole row.
        purchase_transaction_id: The receipt.
        now: The time to record.

    Returns:
        The new links' ids.

    Raises:
        RefundLinkError: If it cannot be done; the caller's transaction rolls back.
    """
    transaction_id, split_id = refund
    if split_id is not None:
        raise RefundLinkError(REFUND_IS_A_PIECE_MESSAGE)
    if transaction_id == purchase_transaction_id:
        raise RefundLinkError(SAME_ROW_MESSAGE)
    _check_refund(connection, refund)
    shares = _shares_of_receipt(connection, refund, purchase_transaction_id)

    # Only one piece gets anything (a one-cent refund, say): nothing to break up.
    if len(shares) == 1:
        purchase = (purchase_transaction_id, shares[0][0])
        return [_link_in_open_transaction(connection, refund, purchase, now)]

    # The parts have no category of their own: they follow their purchase's piece.
    connection.execute(_CLEAR_NO_PURCHASE_SQL, refund)
    parts = [splits.SplitPiece(cents) for _piece, cents in shares]
    try:
        part_ids = splits.split_in_open_transaction(
            connection, transaction_id, parts, now
        )
    except splits.SplitError as error:
        # A split that is refused becomes a refused link.
        raise RefundLinkError(str(error)) from error
    link_ids = []
    for part_id, (piece_id, _cents) in zip(part_ids, shares, strict=True):
        link_ids.append(
            _link_in_open_transaction(
                connection,
                (transaction_id, part_id),
                (purchase_transaction_id, piece_id),
                now,
                made_by_sharing=True,
            )
        )
    return link_ids


# ---------------------------------------------------------------------------
# Unlinking and "No purchase"
# ---------------------------------------------------------------------------


def read_link(connection: sqlite3.Connection, refund_link_id: int) -> tuple:
    """Read what tells one link from every other, for an Undo later.

    The id alone is not enough: SQLite gives the highest id out again once its row is
    deleted, so later the same id can belong to another refund's link.

    Args:
        connection: An open connection from `db.connect()`.
        refund_link_id: The link.

    Returns:
        Its two rows and when it was made; empty when there is no such link.
    """
    found = connection.execute(
        "SELECT refund_transaction_id, refund_split_id, purchase_transaction_id,"
        " purchase_split_id, created_at FROM refund_links WHERE refund_link_id = ?",
        (refund_link_id,),
    ).fetchone()
    return () if found is None else tuple(found)


def unlink(
    connection: sqlite3.Connection, refund_link_id: int, expected: tuple | None = None
) -> bool:
    """Remove a link, so both rows count on their own again.

    Args:
        connection: An open connection from `db.connect()`.
        refund_link_id: The link. For a refund that was shared over a receipt, any of
            its links stands for all of them.
        expected: What `read_link` said when the link was made, or None to remove
            whatever has this id now (a person is looking at it).

    Returns:
        True when everything is as before the link; False when a shared refund stays
        broken up, because something was set by hand on one of its parts since.

    Raises:
        RefundLinkError: If the link is gone already, or the refund is deleted. When
            only the purchase is deleted, the refund may leave it.
    """
    with db.write_transaction(connection):
        found = connection.execute(
            "SELECT refund_transaction_id, made_by_sharing FROM refund_links"
            " WHERE refund_link_id = ?",
            (refund_link_id,),
        ).fetchone()
        is_another = expected is not None and (
            read_link(connection, refund_link_id) != expected
        )
        if found is None or is_another:
            raise RefundLinkError(LINK_GONE_MESSAGE)
        refund_id = found["refund_transaction_id"]
        deleted_guards.refuse_deleted(connection, refund_id, RefundLinkError)
        if found["made_by_sharing"]:
            return _undo_sharing(connection, found["refund_transaction_id"])
        connection.execute(
            "DELETE FROM refund_links WHERE refund_link_id = ?", (refund_link_id,)
        )
    return True


def _undo_sharing(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Remove every link made by sharing a refund, and put the refund together again.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The refund that was broken up.

    Returns:
        False when it stays broken up.
    """
    pieces = _pieces_of(connection, transaction_id)
    stays_apart = _has_parts_by_hand(connection, transaction_id)
    connection.execute(
        "DELETE FROM refund_links WHERE refund_transaction_id = ?"
        " AND made_by_sharing = 1",
        (transaction_id,),
    )
    # Then the row stays broken up, so nothing set by hand is lost.
    if stays_apart:
        _suggest_for_parts(connection, transaction_id)
        return False

    remembered = _remembered_by_parts(connection, transaction_id)
    notes = _notes_of_parts(connection, transaction_id)

    # Undoing a break-up drops the pieces' flight links. When the refund was on a flight
    # as a whole before, all its parts are on that one flight; it goes back there.
    flights = connection.execute(
        "SELECT DISTINCT flight_id, COUNT(*) OVER () AS linked FROM flight_links"
        " WHERE transaction_id = ? AND split_id IS NOT NULL",
        (transaction_id,),
    ).fetchall()
    splits.undo_split_in_open_transaction(connection, transaction_id)
    if len(flights) == 1 and flights[0]["linked"] == len(pieces):
        connection.execute(
            "INSERT INTO flight_links (flight_id, transaction_id) VALUES (?, ?)",
            (flights[0]["flight_id"], transaction_id),
        )
    if remembered is not None:
        connection.execute(
            "INSERT INTO category_suggestions (transaction_id, category, source)"
            " VALUES (?, ?, ?)",
            (transaction_id, remembered, shop_memory.MEMORY_SOURCE),
        )
    if notes is not None:
        connection.execute(
            "INSERT INTO overrides (transaction_id, notes) VALUES (?, ?)"
            " ON CONFLICT (transaction_id) DO UPDATE SET notes = excluded.notes",
            (transaction_id, notes),
        )
    return True


def _has_parts_by_hand(connection: sqlite3.Connection, transaction_id: int) -> bool:
    """Say whether something was set by hand on the parts of a shared refund.

    Sharing makes parts that have only an amount, a link, and the flight the whole
    refund was on. Anything else on a part was put there by hand since.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The refund that was broken up.

    Returns:
        True when putting the parts together would lose one of those.
    """
    found = connection.execute(_PART_BY_HAND_SQL, (transaction_id,)).fetchone()
    if found is not None:
        return True

    # A whole refund's flight went to every part. Anything else (one part on a flight,
    # or two different flights) was chosen by hand.
    parts = _pieces_of(connection, transaction_id)
    flights = [
        row["flight_id"]
        for row in connection.execute(
            "SELECT flight_id FROM flight_links"
            " WHERE transaction_id = ? AND split_id IS NOT NULL",
            (transaction_id,),
        )
    ]
    all_on_one = len(flights) == len(parts) and len(set(flights)) == 1
    return bool(flights) and not all_on_one


def _suggest_for_parts(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Give a whole refund's suggested categories to its parts that have none.

    They stay apart now. Without the answer of shop memory or Claude they would be
    uncategorized, and so perhaps income.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The refund, still broken up.
    """
    connection.execute(
        "INSERT INTO category_suggestions (transaction_id, split_id, category, source,"
        " note, knows_merchant, deciding_clue, saved_at, how_decided)"
        " SELECT whole.transaction_id, part.split_id, whole.category, whole.source,"
        " whole.note, whole.knows_merchant, whole.deciding_clue, whole.saved_at,"
        " whole.how_decided"
        " FROM category_suggestions AS whole JOIN transaction_splits AS part"
        " ON part.parent_transaction_id = whole.transaction_id"
        " WHERE whole.transaction_id = ? AND whole.split_id IS NULL"
        " AND part.category IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM category_suggestions AS own"
        " WHERE own.split_id = part.split_id AND own.source = whole.source)",
        (transaction_id,),
    )


def _remembered_by_parts(
    connection: sqlite3.Connection, transaction_id: int
) -> str | None:
    """Find the category that shop memory gave the parts of a shared refund.

    Each run of shop memory replaces all its answers. A run while the refund was in
    parts answered for the parts, and the whole row's own answer went. All parts are
    from one shop, so theirs is the whole row's answer now.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The refund, still broken up.

    Returns:
        The category, or None when no run came in between or it had no answer.
    """
    found = connection.execute(
        "SELECT category FROM category_suggestions"
        " WHERE transaction_id = ? AND split_id IS NOT NULL AND source = ? LIMIT 1",
        (transaction_id, shop_memory.MEMORY_SOURCE),
    ).fetchone()
    return None if found is None else found["category"]


def _notes_of_parts(connection: sqlite3.Connection, transaction_id: int) -> str | None:
    """Gather the notes typed on the parts of a shared refund, so none is lost.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The refund, still broken up.

    Returns:
        The whole row's own note and each different note of a part, joined; None when
        no part has one, so the row's note can stay as it is.
    """
    rows = connection.execute(
        "SELECT notes FROM transaction_splits"
        " WHERE parent_transaction_id = ? AND notes <> '' ORDER BY piece_number",
        (transaction_id,),
    ).fetchall()
    if not rows:
        return None
    own = connection.execute(
        "SELECT notes FROM overrides WHERE transaction_id = ? AND notes <> ''",
        (transaction_id,),
    ).fetchall()
    # A dict keeps the order and holds each different text once.
    different = dict.fromkeys(row["notes"] for row in [*own, *rows])
    return NOTES_SEPARATOR.join(different)


def mark_no_purchase(
    connection: sqlite3.Connection,
    refund: RowRef,
    now: datetime.datetime | None = None,
) -> bool:
    """Remember that some money in has no purchase, so none is suggested again.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        now: The time to record.

    Returns:
        False when it was marked already, so this press changed nothing.

    Raises:
        RefundLinkError: If the row is linked, or cannot be a refund.
    """
    with db.write_transaction(connection):
        _check_refund(connection, refund)
        # A second window may have said it already: once is enough.
        cleared = connection.execute(_CLEAR_NO_PURCHASE_SQL, refund)
        connection.execute(
            "INSERT INTO refunds_without_purchase (transaction_id, split_id,"
            " created_at) VALUES (?, ?, ?)",
            (*refund, db.timestamp(now)),
        )
    return cleared.rowcount == 0


def clear_no_purchase(connection: sqlite3.Connection, refund: RowRef) -> None:
    """Take back "No purchase", so the app may suggest one again.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.

    Raises:
        RefundLinkError: If the row is deleted.
    """
    deleted_guards.refuse_deleted(connection, refund[0], RefundLinkError)
    connection.execute(_CLEAR_NO_PURCHASE_SQL, refund)


# ---------------------------------------------------------------------------
# What the windows show
# ---------------------------------------------------------------------------


def list_links_of(connection: sqlite3.Connection, row: RowRef) -> list[LinkedRow]:
    """List the rows linked to a row: a refund's purchase, or a purchase's refunds.

    Args:
        connection: An open connection from `db.connect()`.
        row: `(transaction_id, split_id)`, on either side.

    Returns:
        The other rows, oldest first; empty when the row is in no link. A row that is
        deleted is not among them.
    """
    linked = []
    for found in connection.execute(_LINKS_OF_SQL, row).fetchall():
        refund = (found["refund_transaction_id"], found["refund_split_id"])
        purchase = (found["purchase_transaction_id"], found["purchase_split_id"])
        other = purchase if row == refund else refund
        shown = connection.execute(_SHOWN_ROW_SQL, other).fetchone()
        if shown is None:
            continue
        # Only the refund's own row says whether the link is on hold.
        refund_row = connection.execute(_SHOWN_ROW_SQL, refund).fetchone()
        linked.append(
            LinkedRow(
                refund_link_id=found["refund_link_id"],
                row=other,
                txn_date=shown["txn_date"],
                amount_cents=shown["amount_cents"],
                currency=shown["currency"],
                description=shown["description"],
                account_name=shown["account_name"],
                is_on_hold=bool(refund_row["refund_link_on_hold"]),
                made_by_sharing=bool(found["made_by_sharing"]),
                stays_apart=bool(found["made_by_sharing"])
                and _has_parts_by_hand(connection, refund[0]),
            )
        )
    linked.sort(key=lambda one: (one.txn_date, one.refund_link_id))
    return linked


def is_whole_receipt(connection: sqlite3.Connection, purchase: RowRef) -> bool:
    """Say whether a purchase stands for a whole broken-up receipt.

    Args:
        connection: An open connection from `db.connect()`.
        purchase: `(transaction_id, split_id)`.

    Returns:
        True when no piece is named and the row has pieces.
    """
    return purchase[1] is None and bool(_pieces_of(connection, purchase[0]))


def link_purchase(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase: RowRef,
    now: datetime.datetime | None = None,
) -> None:
    """Link a refund to whatever was picked: a row, a piece, or a whole receipt.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        purchase: The pick; a broken-up receipt with None for the piece is the whole.
        now: The time to record.

    Raises:
        RefundLinkError: If the two cannot be linked. Nothing is stored.
    """
    with db.write_transaction(connection):
        _link_or_share(connection, refund, purchase, now)


def _link_or_share(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase: RowRef,
    now: datetime.datetime | None,
) -> int:
    """Choose between a plain link and sharing, inside an open transaction.

    Returns:
        The new link's id. After sharing it is the first of the links, and `unlink`
        takes any of them to mean all.
    """
    if is_whole_receipt(connection, purchase):
        return _share_in_open_transaction(connection, refund, purchase[0], now)[0]
    return _link_in_open_transaction(connection, refund, purchase, now)


def link_as_shown(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase: RowRef,
    fingerprint: str,
    currency: str = queries.DEFAULT_REPORTING_CURRENCY,
) -> int:
    """Link a refund, but only if that still changes what the window showed.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        purchase: As in `link_purchase`.
        fingerprint: `LinkPreview.fingerprint` of the preview on the screen.
        currency: The reporting currency it was shown in.

    Returns:
        The new link's id, with which `unlink` takes it back.

    Raises:
        RefundLinkError: If the two cannot be linked, or something changed since the
            window showed them. Nothing is stored.
    """
    # SQLite changes this number when another connection (a sync, another window) saves
    # something. Looking twice shows that nothing came between the check and the link.
    version_before = connection.execute(_DATA_VERSION_SQL).fetchone()[0]
    now_shown = preview_link(connection, refund, purchase, currency)
    if now_shown.fingerprint != fingerprint:
        raise RefundLinkError(GONE_MESSAGE)
    with db.write_transaction(connection):
        if connection.execute(_DATA_VERSION_SQL).fetchone()[0] != version_before:
            raise RefundLinkError(GONE_MESSAGE)
        return _link_or_share(connection, refund, purchase, None)


def preview_link(
    connection: sqlite3.Connection,
    refund: RowRef,
    purchase: RowRef,
    currency: str = queries.DEFAULT_REPORTING_CURRENCY,
    today: datetime.date | None = None,
) -> LinkPreview:
    """Work out what a link would change, and store nothing.

    The link is really made, the figures are read, and everything is undone
    (`change_preview`). So the numbers are the charts' own.

    Args:
        connection: An open connection from `db.connect()`.
        refund: `(transaction_id, split_id)` of the money in.
        purchase: As in `link_purchase`.
        currency: The reporting currency of the charts.
        today: The current date (tests pass a fixed one).

    Returns:
        The preview.

    Raises:
        RefundLinkError: If the two cannot be linked.
    """
    left = refund_suggestions.money_left(connection, purchase)
    before, after = change_preview.rows_before_and_after(
        connection,
        lambda: _link_or_share(connection, refund, purchase, None),
        (refund[0], purchase[0]),
        currency,
    )
    if left is None:
        # The trial above refuses such a purchase with a reason; this is only for a row
        # that changed between the two reads.
        raise RefundLinkError(GONE_MESSAGE)

    changes = change_preview.changes_by_month(before, after)
    refund_cents, is_converted = _refund_in(connection, refund, left.currency)
    more_than_left = 0
    if refund_cents is not None and left.left_cents is not None:
        # A purchase refunded in full already has 0 left, never less than that.
        more_than_left = max(0, refund_cents - max(0, left.left_cents))

    # A year before this one is closed: the user has looked at its figures already.
    this_year = (today or datetime.date.today()).year
    years = {int(change.month[:4]) for change in changes}
    return LinkPreview(
        changes=tuple(changes),
        earlier_years=tuple(sorted(year for year in years if year < this_year)),
        purchase_currency=left.currency,
        refund_cents=refund_cents,
        left_before_cents=left.left_cents,
        more_than_left_cents=more_than_left,
        left_is_approximate=left.is_approximate or is_converted,
        has_no_rate=any(not change.is_converted for change in changes),
        people=_people_changes(before, after, refund),
        moves_something_else=_moves_something_else(before, after, refund),
    )


def _refund_before_and_after(
    before: list[dict], after: list[dict], refund: RowRef
) -> tuple[dict, list[dict]]:
    """Pick the refund out of the rows of a trial link.

    Args:
        before: The rows of the refund and its purchase, without the link.
        after: The same with the link.
        refund: `(transaction_id, split_id)` of the money in.

    Returns:
        The refund's row before, and its row after. A refund that was shared over a
        receipt has several rows after: its parts.
    """
    transaction_id, split_id = refund
    old = next(
        row for row in before if (row["transaction_id"], row["split_id"]) == refund
    )
    new = [
        row
        for row in after
        if row["transaction_id"] == transaction_id
        and (split_id is None or row["split_id"] == split_id)
    ]
    return old, new


def _people_changes(
    before: list[dict], after: list[dict], refund: RowRef
) -> tuple[PersonChange, ...]:
    """Say where a refund would count under another person.

    Args:
        before: As in `_refund_before_and_after`.
        after: The same with the link.
        refund: The money in.

    Returns:
        At most one entry for "paid by" and one for "funded by". The pieces of a receipt
        all have the receipt's people, so there is never more than one new person.
    """
    old, new_rows = _refund_before_and_after(before, after, refund)
    new = new_rows[0]
    changes = []
    if old["paid_by"] != new["paid_by"]:
        changes.append(PersonChange(PAID_BY, old["paid_by"], new["paid_by"]))
    # The People page's own rule: who funded it, or else who paid it.
    old_funder, new_funder = queries.counted_person(old), queries.counted_person(new)
    if old_funder != new_funder:
        changes.append(PersonChange(FUNDED_BY, old_funder, new_funder))
    return tuple(changes)


def _moves_something_else(
    before: list[dict], after: list[dict], refund: RowRef
) -> bool:
    """Say whether a link changes a figure that has no month line and no person.

    Args:
        before: As in `_refund_before_and_after`.
        after: The same with the link.
        refund: The money in.

    Returns:
        True when one of `_OTHER_DECIDING_COLUMNS` of the refund would change.
    """
    old, new_rows = _refund_before_and_after(before, after, refund)
    return any(
        old[column] != new[column]
        for new in new_rows
        for column in _OTHER_DECIDING_COLUMNS
    )
