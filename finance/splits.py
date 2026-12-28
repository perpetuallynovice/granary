"""Splitting a transaction into pieces, and dividing money fairly.

A split breaks one bank row (say a -84.17 supermarket receipt) into pieces
(groceries, household, gifts). The reports read `v_effective_transactions`,
which shows the pieces INSTEAD of the parent, so nothing is counted twice.

The exact-sum guarantee works in two layers: Python checks the pieces first
for clear messages, then, inside one database transaction, the sum of what was
actually STORED is re-read and compared with the parent. Any mismatch rolls
everything back.

The helpers `split_evenly` and `allocate_proportionally` use the "largest
remainder" method: give everyone the rounded-down share, then hand out the
leftover cents one at a time. Integer math only, never floats.
"""

import datetime
import sqlite3
from dataclasses import dataclass

from finance import (
    categories,
    cost_for,
    db,
    deleted_guards,
    extra_lists,
    refund_guards,
    shop_memory,
    split_history,
)
from finance.money import format_cents, require_whole_cents
from finance.records import is_in_confirmed_pair

MINIMUM_PIECES = 2

# A row in a confirmed transfer pair is one half of a movement of money, so it
# cannot also be broken up into spending pieces.
TRANSFER_ROW_MESSAGE = (
    "This row is part of a transfer. Undo the transfer before breaking it up."
)


# Shown when a second window (another laptop, another tab) saved or undid this
# split after this window was opened. See `split_transaction`.
CHANGED_WHILE_OPEN_MESSAGE = (
    "This split changed while the window was open. Close it and open it again "
    "to see the latest pieces."
)


class SplitError(ValueError):
    """A split was refused; nothing was saved."""


# A dataclass is a class whose fields are declared as simple annotations;
# Python writes the boring `__init__` for us. `frozen=True` makes it read-only.
@dataclass(frozen=True)
class SplitPiece:
    """One piece of a split, as the caller describes it.

    Attributes:
        amount_cents: Whole cents, same sign as the parent.
        category: Optional category for this piece.
        notes: Optional note for this piece.
        for_whom: Optional `shared` or `personal`.
        currency: Optional; if given it must equal the parent's currency.
        replaces_split_id: When editing an existing split, the old piece this
            line came from. Its item link is given to the new piece, because
            pieces get new ids on every save. None for a brand new line.
        for_people: Whom this piece is for, as ids of single people; empty when it is
            for whoever the whole receipt is for.
    """

    amount_cents: int
    category: str | None = None
    notes: str | None = None
    for_whom: str | None = None
    currency: str | None = None
    replaces_split_id: int | None = None
    for_people: tuple[str, ...] = ()


@dataclass(frozen=True)
class SplitMismatch:
    """A split parent whose pieces do not add up to it.

    Attributes:
        transaction_id: The parent transaction.
        parent_cents: The parent's amount.
        pieces_cents: The sum of its stored pieces.
        difference_cents: `parent_cents - pieces_cents`.
    """

    transaction_id: int
    parent_cents: int
    pieces_cents: int
    difference_cents: int


# ---------------------------------------------------------------------------
# Fair division
# ---------------------------------------------------------------------------


def _check_weights(weights: list[int]) -> int:
    """Validate weights and return their sum.

    Args:
        weights: Non-negative whole numbers.

    Returns:
        The sum of the weights (always positive).

    Raises:
        ValueError: If empty, containing a negative, or summing to zero.
    """
    if not weights:
        raise ValueError("weights must not be empty")
    for weight in weights:
        require_whole_cents(weight, "weight")
        if weight < 0:
            raise ValueError("weights must not be negative")
    weight_sum = sum(weights)
    if weight_sum == 0:
        raise ValueError("weights must not all be zero")
    return weight_sum


def _positions_by_largest_remainder(remainders: list[int]) -> list[int]:
    """List positions from largest remainder to smallest, ties to the earlier.

    Args:
        remainders: One remainder per share.

    Returns:
        Positions (0, 1, 2, ...) in the order leftover cents are handed out.
    """
    positions = list(range(len(remainders)))
    positions.sort(key=lambda position: (-remainders[position], position))
    return positions


def allocate_proportionally(total_cents: int, weights: list[int]) -> list[int]:
    """Share a total in proportion to weights; the shares sum EXACTLY.

    Example: 500 cents over weights 1000, 2000, 3000. Rounded-down shares are
    83, 166, 250 (sum 499). One cent is left over; the second weight has the
    largest remainder, so it gets it: 83, 167, 250.

    Args:
        total_cents: The amount to share (may be negative).
        weights: Non-negative whole numbers with a positive sum.

    Returns:
        One share per weight. Each has the total's sign (or is zero).

    Raises:
        TypeError: If the total or a weight is not a whole number.
        ValueError: If the weights are empty, negative, or all zero.
    """
    require_whole_cents(total_cents, "total_cents")
    weight_sum = _check_weights(weights)

    # Work on the size of the total and put the sign back at the end, so
    # negative amounts behave exactly like positive ones.
    magnitude = abs(total_cents)
    shares = [magnitude * weight // weight_sum for weight in weights]
    remainders = [magnitude * weight % weight_sum for weight in weights]

    # Hand the leftover cents to the largest remainders, one cent each.
    leftover_cents = magnitude - sum(shares)
    order = _positions_by_largest_remainder(remainders)
    for position in order[:leftover_cents]:
        shares[position] += 1

    sign = -1 if total_cents < 0 else 1
    return [sign * share for share in shares]


def split_evenly(total_cents: int, parts: int) -> list[int]:
    """Split an amount into `parts` pieces that add up EXACTLY to the total.

    Equal weights give the extra cents to the first pieces, so 10000 cents
    three ways is 3334, 3333, 3333.

    Args:
        total_cents: The amount in cents.
        parts: How many pieces. Must be at least 1.

    Returns:
        `parts` integers summing to `total_cents`.

    Raises:
        ValueError: If `parts` is less than 1.
    """
    if parts < 1:
        raise ValueError("parts must be at least 1")
    return allocate_proportionally(total_cents, [1] * parts)


def spread_shared_cost(line_cents: list[int], shared_cents: int) -> list[int]:
    """Add a shared cost (such as tax) to lines in proportion to their size.

    Example: lines of 4000 and 6000 cents and 825 cents of tax. The tax is
    shared 330 and 495, so the lines become 4330 and 6495, which add up to
    10825 exactly (the sharing uses `allocate_proportionally`).

    Args:
        line_cents: The lines' amounts as sizes (zero or more, no signs).
        shared_cents: The shared amount to spread. Must be more than zero.

    Returns:
        The lines with their share added, in the same order.

    Raises:
        SplitError: If the shared amount is not positive, or every line is
            zero (there would be nothing to share it in proportion to).
    """
    if shared_cents <= 0:
        raise SplitError("The shared cost must be more than 0.00.")
    if not any(line_cents):
        raise SplitError("Give at least one line an amount before sharing a cost.")

    shares = allocate_proportionally(shared_cents, line_cents)
    return [line + share for line, share in zip(line_cents, shares, strict=True)]


# ---------------------------------------------------------------------------
# Saving and undoing splits
# ---------------------------------------------------------------------------


def _load_parent(
    connection: sqlite3.Connection, transaction_id: int
) -> tuple[int, str]:
    """Look up a transaction's amount and currency.

    Args:
        connection: An open connection.
        transaction_id: The transaction to find.

    Returns:
        A tuple of (amount in cents, currency).

    Raises:
        SplitError: If there is no such transaction, or it is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id, SplitError)
    row = connection.execute(
        "SELECT amount_cents, currency FROM transactions WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        raise SplitError(f"transaction {transaction_id} does not exist")
    return row["amount_cents"], row["currency"]


def _check_one_piece(
    piece: SplitPiece, parent_cents: int, parent_currency: str
) -> None:
    """Refuse a single piece that is not valid for its parent.

    Args:
        piece: The piece to check.
        parent_cents: The parent's amount.
        parent_currency: The parent's currency.

    Raises:
        SplitError: For a non-whole, zero, wrong-sign, or wrong-currency piece.
    """
    try:
        require_whole_cents(piece.amount_cents, "piece amount")
    except TypeError as error:
        raise SplitError(str(error)) from error
    if piece.amount_cents == 0:
        raise SplitError("a piece cannot be zero")
    if (piece.amount_cents > 0) != (parent_cents > 0):
        raise SplitError(
            f"piece {format_cents(piece.amount_cents)} has a different sign "
            f"from the transaction {format_cents(parent_cents)}"
        )
    if piece.currency is not None and piece.currency != parent_currency:
        raise SplitError(
            f"piece currency {piece.currency} differs from the "
            f"transaction's {parent_currency}"
        )


def _check_pieces(
    parent_cents: int, parent_currency: str, pieces: list[SplitPiece]
) -> None:
    """Run every Python-side check on a list of pieces.

    Args:
        parent_cents: The parent's amount.
        parent_currency: The parent's currency.
        pieces: The proposed pieces.

    Raises:
        SplitError: If the list as a whole or any piece is invalid.
    """
    if len(pieces) < MINIMUM_PIECES:
        raise SplitError(f"a split needs at least {MINIMUM_PIECES} pieces")
    if parent_cents == 0:
        raise SplitError("a transaction of 0.00 cannot be split")
    for piece in pieces:
        _check_one_piece(piece, parent_cents, parent_currency)


def _check_total(parent_cents: int, pieces_total_cents: int) -> None:
    """Refuse pieces whose total differs from the parent.

    Args:
        parent_cents: The parent's amount.
        pieces_total_cents: The pieces' total.

    Raises:
        SplitError: Naming both totals and the difference.
    """
    if parent_cents == pieces_total_cents:
        return
    difference = format_cents(abs(parent_cents - pieces_total_cents))
    raise SplitError(
        f"pieces total {format_cents(pieces_total_cents)} but the transaction "
        f"is {format_cents(parent_cents)} (difference {difference})"
    )


def _insert_pieces(
    connection: sqlite3.Connection, transaction_id: int, pieces: list[SplitPiece]
) -> list[int]:
    """Insert pieces numbered 1..N and return their new ids.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The parent transaction.
        pieces: The pieces to store, in the user's order.

    Returns:
        The new `split_id`s in order.
    """
    split_ids = []
    for piece_number, piece in enumerate(pieces, start=1):
        cursor = connection.execute(
            "INSERT INTO transaction_splits (parent_transaction_id, piece_number,"
            " amount_cents, category, notes, for_whom, for_people)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                transaction_id,
                piece_number,
                piece.amount_cents,
                piece.category,
                piece.notes,
                piece.for_whom,
                _set_for(connection, transaction_id, piece),
            ),
        )
        split_ids.append(int(cursor.lastrowid))
    return split_ids


def _set_for(
    connection: sqlite3.Connection, transaction_id: int, piece: SplitPiece
) -> str | None:
    """Work out what is stored for whom a piece is for.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The parent transaction.
        piece: The piece; its place in the list does not matter.

    Returns:
        The id of a set of people, or None when the piece follows the receipt.
    """
    if not piece.for_people:
        return None
    # The piece has no id yet. Any number that is not None says "a piece", which is all
    # that is needed to find what counts without a choice.
    new_piece = (transaction_id, 0)
    return cost_for.set_to_store(connection, new_piece, piece.for_people)


def _people_in(connection: sqlite3.Connection, set_id: str | None) -> set[str]:
    """Give the people of a stored choice; nobody when nothing was chosen."""
    rows = connection.execute(
        "SELECT person_id FROM person_set_members WHERE set_id = ?", (set_id,)
    )
    return {row["person_id"] for row in rows}


@dataclass(frozen=True)
class CarriedRefundLink:
    """One refund link of a piece, as it was before the piece got a new id.

    Attributes:
        refund_link_id: The link's id. The copy keeps it, so a window that is open on
            the link still finds it.
        is_refund: True when the piece is the refund, False when it is the purchase.
        partner: The row or piece on the other side.
        made_by_sharing: 1 when the app broke the refund up for this link.
        created_at: When it was linked.
    """

    refund_link_id: int
    is_refund: bool
    partner: refund_guards.RowRef
    made_by_sharing: int
    created_at: str


@dataclass(frozen=True)
class CarriedState:
    """Everything a piece inherits from the piece (or row) it replaces.

    Pieces get brand new ids on every save, so anything attached to a piece
    (links, a place correction, "No location") is read first, then written back
    onto the new piece.

    Attributes:
        item_link: `(item_id, role)` of its item link, or None.
        flight_id: The flight its ticket link points at, or None.
        place_id: The piece's own place correction, or None.
        omit_from_map: The piece's own "No location" setting (0, 1, or None to
            follow the receipt).
        hand_extras: The extra categories set by hand on the piece itself, or None
            when none were set there.
        shown: The categories the old piece showed, or None for a new line.
        refund_links: The refund links the piece is in: one when it is a refund, any
            number when it is a purchase.
        no_purchase_since: When the user answered "No purchase" for it, or None.
        remembered: For a part of a shared refund, the category shop memory gave it, or
            None. Unlinking gives that answer back to the whole row.
    """

    item_link: tuple[int, str] | None = None
    flight_id: int | None = None
    place_id: int | None = None
    omit_from_map: int | None = None
    hand_extras: tuple[str, ...] | None = None
    shown: extra_lists.ShownCategories | None = None
    refund_links: tuple[CarriedRefundLink, ...] = ()
    no_purchase_since: str | None = None
    remembered: str | None = None


def _piece_state(
    connection: sqlite3.Connection, transaction_id: int, split_id: int
) -> CarriedState:
    """Read what one existing piece has attached to it.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt the piece belongs to.
        split_id: The piece.

    Returns:
        Its item link, flight link, place, "No location", extra categories,
        refund links, and "No purchase" answer.
    """
    piece = connection.execute(
        "SELECT s.place_id, s.omit_from_map, l.item_id, l.role, f.flight_id"
        " FROM transaction_splits AS s"
        " LEFT JOIN item_links AS l ON l.split_id = s.split_id"
        " LEFT JOIN flight_links AS f ON f.split_id = s.split_id"
        " WHERE s.split_id = ?",
        (split_id,),
    ).fetchone()
    has_item = piece["item_id"] is not None
    no_purchase = connection.execute(
        "SELECT created_at FROM refunds_without_purchase WHERE split_id = ?",
        (split_id,),
    ).fetchone()
    return CarriedState(
        item_link=(piece["item_id"], piece["role"]) if has_item else None,
        flight_id=piece["flight_id"],
        place_id=piece["place_id"],
        omit_from_map=piece["omit_from_map"],
        hand_extras=extra_lists.read_hand_list(connection, transaction_id, split_id),
        shown=extra_lists.read_shown(connection, transaction_id, split_id),
        refund_links=_refund_links_of_piece(connection, split_id),
        no_purchase_since=None if no_purchase is None else no_purchase["created_at"],
        remembered=_remembered_by_shared_part(connection, split_id),
    )


def _remembered_by_shared_part(
    connection: sqlite3.Connection, split_id: int
) -> str | None:
    """Read what shop memory says about a part of a refund shared over a receipt.

    Args:
        connection: An open connection, inside a write transaction.
        split_id: The piece.

    Returns:
        The category; None for any other piece, or when there is no answer.
    """
    found = connection.execute(
        "SELECT category FROM category_suggestions WHERE split_id = ?1 AND source = ?2"
        " AND EXISTS (SELECT 1 FROM refund_links"
        " WHERE refund_split_id = ?1 AND made_by_sharing = 1)",
        (split_id, shop_memory.MEMORY_SOURCE),
    ).fetchone()
    return None if found is None else found["category"]


def _refund_links_of_piece(
    connection: sqlite3.Connection, split_id: int
) -> tuple[CarriedRefundLink, ...]:
    """Read the refund links a piece is in, on either side.

    Args:
        connection: An open connection, inside a write transaction.
        split_id: The piece.

    Returns:
        The links; empty for a piece in none.
    """
    rows = connection.execute(
        "SELECT * FROM refund_links WHERE refund_split_id = ?1"
        " OR purchase_split_id = ?1 ORDER BY refund_link_id",
        (split_id,),
    ).fetchall()
    links = []
    for row in rows:
        is_refund = row["refund_split_id"] == split_id
        partner_side = "purchase" if is_refund else "refund"
        partner = (
            row[f"{partner_side}_transaction_id"],
            row[f"{partner_side}_split_id"],
        )
        links.append(
            CarriedRefundLink(
                row["refund_link_id"],
                is_refund,
                partner,
                row["made_by_sharing"],
                row["created_at"],
            )
        )
    return tuple(links)


def _whole_row_state(
    connection: sqlite3.Connection, transaction_id: int
) -> CarriedState:
    """Read the links on the unsplit row itself.

    A first split gives each piece the row's item link and flight link. The
    row's place and "No location" stay on the row's override, which every piece
    already follows.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The transaction about to be split.

    Returns:
        The row's item link and flight link (either may be None).
    """
    item = connection.execute(
        "SELECT item_id, role FROM item_links"
        " WHERE transaction_id = ? AND split_id IS NULL",
        (transaction_id,),
    ).fetchone()
    flight = connection.execute(
        "SELECT flight_id FROM flight_links"
        " WHERE transaction_id = ? AND split_id IS NULL",
        (transaction_id,),
    ).fetchone()
    return CarriedState(
        item_link=None if item is None else (item["item_id"], item["role"]),
        flight_id=None if flight is None else flight["flight_id"],
    )


def _split_ids_of(connection: sqlite3.Connection, transaction_id: int) -> list[int]:
    """List the ids of a receipt's stored pieces (empty when it is not split)."""
    rows = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE parent_transaction_id = ?",
        (transaction_id,),
    )
    return [row["split_id"] for row in rows]


def _states_to_carry(
    connection: sqlite3.Connection, transaction_id: int, pieces: list[SplitPiece]
) -> list[CarriedState]:
    """Work out what each NEW piece inherits.

    A first split gives the row's own links to every piece. An edit gives
    each line the state of the old piece it replaces; a line replacing nothing
    starts with nothing.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt being saved.
        pieces: The new pieces, in order.

    Returns:
        One `CarriedState` per new piece.

    Raises:
        SplitError: If a line names a piece that is not a current piece of
            this receipt, or names the same piece twice.
    """
    old_ids = _split_ids_of(connection, transaction_id)
    if not old_ids:
        # First split of a whole row: every piece inherits the row's links.
        return [_whole_row_state(connection, transaction_id)] * len(pieces)

    named_ids = [p.replaces_split_id for p in pieces if p.replaces_split_id]
    unknown = [split_id for split_id in named_ids if split_id not in old_ids]
    if unknown or len(set(named_ids)) != len(named_ids):
        raise SplitError(
            "A line was linked to a piece that is not part of this receipt, "
            "or to the same piece twice."
        )
    old_states = {
        split_id: _piece_state(connection, transaction_id, split_id)
        for split_id in named_ids
    }
    return [old_states.get(piece.replaces_split_id, CarriedState()) for piece in pieces]


def _remove_links_of_receipt(
    connection: sqlite3.Connection, transaction_id: int
) -> None:
    """Delete every link that points at the receipt or at one of its pieces.

    Links point at pieces, so they must go BEFORE the pieces do.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
    """
    connection.execute(
        "DELETE FROM item_links WHERE transaction_id = ?", (transaction_id,)
    )
    connection.execute(
        "DELETE FROM flight_links WHERE transaction_id = ?", (transaction_id,)
    )
    # Only a kept piece can have one here: the checks refused every other case.
    connection.execute(
        "DELETE FROM refund_links"
        " WHERE refund_transaction_id = ?1 OR purchase_transaction_id = ?1",
        (transaction_id,),
    )


def _store_refund_links(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int,
    state: CarriedState,
) -> None:
    """Recreate a piece's refund links and "No purchase" answer on the new piece.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        split_id: The new piece.
        state: What the piece inherited.
    """
    if state.no_purchase_since is not None:
        connection.execute(
            "INSERT INTO refunds_without_purchase (transaction_id, split_id,"
            " created_at) VALUES (?, ?, ?)",
            (transaction_id, split_id, state.no_purchase_since),
        )
    for link in state.refund_links:
        own = (transaction_id, split_id)
        refund, purchase = (
            (own, link.partner) if link.is_refund else (link.partner, own)
        )
        # The other side may be deleted: its link rests, but goes along all the same.
        # The database lets nobody link a deleted row, so its mark steps aside for a
        # moment. Nobody sees that, because all of this is one transaction.
        mark = deleted_guards.lift_mark(connection, link.partner[0])
        connection.execute(
            "INSERT INTO refund_links (refund_link_id, refund_transaction_id,"
            " refund_split_id, purchase_transaction_id, purchase_split_id,"
            " made_by_sharing, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                link.refund_link_id,
                *refund,
                *purchase,
                link.made_by_sharing,
                link.created_at,
            ),
        )
        if mark is not None:
            deleted_guards.put_mark_back(connection, mark)


def _store_carried_states(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_ids: list[int],
    carried: list[CarriedState],
) -> None:
    """Give each new piece the state it inherited.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        split_ids: The new pieces' ids, in order.
        carried: The inherited state of each piece, in the same order.
    """
    for split_id, state in zip(split_ids, carried, strict=True):
        if state.item_link is not None:
            item_id, role = state.item_link
            connection.execute(
                "INSERT INTO item_links (transaction_id, split_id, item_id, role)"
                " VALUES (?, ?, ?, ?)",
                (transaction_id, split_id, item_id, role),
            )
        if state.flight_id is not None:
            connection.execute(
                "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
                " VALUES (?, ?, ?)",
                (state.flight_id, transaction_id, split_id),
            )
        connection.execute(
            "UPDATE transaction_splits SET place_id = ?, omit_from_map = ?"
            " WHERE split_id = ?",
            (state.place_id, state.omit_from_map, split_id),
        )
        _store_refund_links(connection, transaction_id, split_id, state)
        if state.remembered is not None:
            connection.execute(
                "INSERT INTO category_suggestions"
                " (transaction_id, split_id, category, source) VALUES (?, ?, ?, ?)",
                (
                    transaction_id,
                    split_id,
                    state.remembered,
                    shop_memory.MEMORY_SOURCE,
                ),
            )
        _store_carried_extras(connection, transaction_id, split_id, state)


def _store_carried_extras(
    connection: sqlite3.Connection,
    transaction_id: int,
    split_id: int,
    state: CarriedState,
) -> None:
    """Give a kept piece the extra categories its old piece had.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        split_id: The new piece.
        state: What the piece inherited.
    """
    if state.hand_extras is not None:
        extra_lists.store_hand_list(
            connection, transaction_id, split_id, state.hand_extras
        )
    # A piece without a category of its own follows the receipt, extras included, so
    # nothing may be fixed onto it.
    own_category = connection.execute(
        "SELECT category FROM transaction_splits WHERE split_id = ?", (split_id,)
    ).fetchone()["category"]
    if state.shown is None or own_category is None:
        return
    now = extra_lists.read_shown(connection, transaction_id, split_id)
    if now is None:
        return
    # A piece that is (or was) a transfer or uncategorized shows no extras at all, so
    # there is nothing to compare; its stored list, if any, was copied above.
    if {state.shown.primary, now.primary} & set(categories.SPECIAL_CATEGORIES):
        return

    # A line that followed the receipt and is now given a category of its own would
    # lose the extras it showed, so they are kept as its own list.
    # A line given one of its extras as its category swaps the two, as on any row.
    wanted = state.shown.extras
    if now.primary in wanted:
        wanted = extra_lists.swapped(
            connection, state.shown.primary, wanted, now.primary
        )
    if now.extras != wanted:
        extra_lists.store_hand_list(connection, transaction_id, split_id, wanted)


def _refuse_if_in_transfer(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Raise `SplitError` if the row is in a confirmed transfer pair.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The transaction about to be split.

    Raises:
        SplitError: If a confirmed pair holds this row.
    """
    if is_in_confirmed_pair(connection, transaction_id):
        raise SplitError(TRANSFER_ROW_MESSAGE)


def _refuse_if_a_refund_link_would_go(
    connection: sqlite3.Connection, transaction_id: int, pieces: list[SplitPiece]
) -> None:
    """Refuse a save that would lose a refund link.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The row being saved.
        pieces: The new pieces.

    Raises:
        SplitError: If the row is linked as a whole, or a linked piece is not among
            the new ones. A kept piece takes its links along.
    """
    if refund_guards.is_linked_whole(connection, transaction_id):
        raise _linked_error(connection, transaction_id, refund_guards.BREAK_UP_MESSAGE)
    _refuse_if_a_linked_refund_changes(connection, transaction_id, pieces)
    kept_ids = {piece.replaces_split_id for piece in pieces}
    for split_id in _split_ids_of(connection, transaction_id):
        if split_id not in kept_ids and refund_guards.is_linked_piece(
            connection, split_id
        ):
            raise _linked_error(
                connection, transaction_id, refund_guards.REMOVE_PIECE_MESSAGE, split_id
            )


def _linked_error(
    connection: sqlite3.Connection,
    transaction_id: int,
    message: str,
    split_id: int | None = None,
) -> SplitError:
    """Make the error for a refund link that is in the way."""
    return SplitError(
        refund_guards.refusal_for_link(connection, transaction_id, message, split_id)
    )


def _refuse_if_a_linked_refund_changes(
    connection: sqlite3.Connection, transaction_id: int, pieces: list[SplitPiece]
) -> None:
    """Refuse another category, or another "For", on a piece that is a refund.

    Such a piece shows its purchase's values, so the change would be stored and not be
    seen. Its amount and its note are its own.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The row being saved.
        pieces: The new pieces.

    Raises:
        SplitError: If a line changes what the refund takes from its purchase.
    """
    for piece in pieces:
        old_id = piece.replaces_split_id
        if old_id is None:
            continue
        stored = connection.execute(
            "SELECT category, for_whom, for_people FROM transaction_splits"
            " WHERE split_id = ?",
            (old_id,),
        ).fetchone()
        if stored is None:
            continue
        for_people = _set_for(connection, transaction_id, piece)
        if set(piece.for_people or ()) == _people_in(connection, stored["for_people"]):
            # Nobody changed it. What is stored for the same people can be different by
            # now, because a change of the household changes who everybody is.
            for_people = stored["for_people"]
        wanted = {
            "category": piece.category,
            "for_whom": piece.for_whom,
            "for_people": for_people,
        }
        for field, value in wanted.items():
            if value == stored[field]:
                continue
            row = (transaction_id, old_id)
            refusal = refund_guards.refusal_for_edit(connection, row, field)
            if refusal is not None:
                raise SplitError(refusal)


def _refuse_if_changed_since(
    connection: sqlite3.Connection, transaction_id: int, expected_version: int | None
) -> None:
    """Refuse an action based on a split that someone else has since changed.

    A window remembers which history version it opened (0 when the row was not
    split). If the current version is a different one, another window saved
    or undid first, and this action would overwrite that work unseen.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        expected_version: The version the window opened, or None to skip the
            check (sample data and older code do not track it).

    Raises:
        SplitError: With `CHANGED_WHILE_OPEN_MESSAGE` if the versions differ.
    """
    if expected_version is None:
        return
    current = split_history.current_version_number(connection, transaction_id)
    if current != expected_version:
        raise SplitError(CHANGED_WHILE_OPEN_MESSAGE)


def split_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    pieces: list[SplitPiece],
    now: datetime.datetime | None = None,
    expected_version: int | None = None,
) -> list[int]:
    """Save pieces for a transaction, replacing any existing pieces.

    Everything happens in one database transaction, so a refused or failed
    save leaves the previous state exactly as it was. The work itself is in
    `split_in_open_transaction`.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The transaction to split.
        pieces: The pieces; they must add up exactly to the parent.
        now: The save time to record (tests pass a fixed one).
        expected_version: The history version the caller's window opened
            (0 for a row that was not split). If it is no longer the current
            version, the save is refused. None skips the check.

    Returns:
        The new `split_id`s in order.

    Raises:
        SplitError: If the pieces are invalid, do not sum to the parent, or the
            whole row is a transfer, or a refund link would be lost.
        sqlite3.IntegrityError: If the database refuses a piece (rolled back).
    """
    with db.write_transaction(connection):
        return split_in_open_transaction(
            connection, transaction_id, pieces, now, expected_version
        )


def split_in_open_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    pieces: list[SplitPiece],
    now: datetime.datetime | None = None,
    expected_version: int | None = None,
) -> list[int]:
    """Do the work of `split_transaction` inside a transaction the caller opened.

    A database transaction cannot be opened inside another one. Linking a refund to a
    whole receipt splits the refund AND links its pieces, all or nothing, so it opens
    one transaction for both and calls this. The caller must let an error through, so
    that everything is rolled back.

    Item links, flight links, place corrections, "No location" and refund
    links follow the pieces, and a new history version is written (see
    `split_history`; it records none of the Map's columns).

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The transaction to split.
        pieces: The pieces; they must add up exactly to the parent.
        now: The save time to record (tests pass a fixed one).
        expected_version: As in `split_transaction`.

    Returns:
        The new `split_id`s in order.

    Raises:
        SplitError: As in `split_transaction`.
        sqlite3.IntegrityError: If the database refuses a piece.
    """
    parent_cents, parent_currency = _load_parent(connection, transaction_id)
    _check_pieces(parent_cents, parent_currency, pieces)
    _refuse_if_in_transfer(connection, transaction_id)
    _refuse_if_changed_since(connection, transaction_id, expected_version)
    _refuse_if_a_refund_link_would_go(connection, transaction_id, pieces)

    # The old version ends first, while the old links still exist, so the history can
    # record what they were.
    saved_at = db.timestamp(now)
    split_history.end_current_version(
        connection, transaction_id, split_history.REPLACED, saved_at
    )
    split_ids = _replace_pieces(connection, transaction_id, pieces)
    split_history.start_version(connection, transaction_id, saved_at)

    # Re-read the STORED sum inside the transaction. Raising here makes the open
    # transaction roll back everything, including the deleted pieces.
    stored_total = connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM transaction_splits"
        " WHERE parent_transaction_id = ?",
        (transaction_id,),
    ).fetchone()[0]
    _check_total(parent_cents, stored_total)
    return split_ids


def _replace_pieces(
    connection: sqlite3.Connection, transaction_id: int, pieces: list[SplitPiece]
) -> list[int]:
    """Swap a receipt's pieces for new ones, which keep what the old ones had.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The receipt.
        pieces: The checked new pieces.

    Returns:
        The new `split_id`s in order.
    """
    # Links follow the pieces: read them, remove them (they point at the old pieces),
    # replace the pieces, then give the new pieces their links.
    carried = _states_to_carry(connection, transaction_id, pieces)
    _remove_links_of_receipt(connection, transaction_id)
    connection.execute(
        "DELETE FROM transaction_splits WHERE parent_transaction_id = ?",
        (transaction_id,),
    )
    split_ids = _insert_pieces(connection, transaction_id, pieces)
    _store_carried_states(connection, transaction_id, split_ids, carried)
    return split_ids


def undo_split(
    connection: sqlite3.Connection,
    transaction_id: int,
    now: datetime.datetime | None = None,
    expected_version: int | None = None,
) -> int:
    """Remove all pieces so the transaction counts once again.

    The pieces' item and flight links go with them, so the row comes back
    unlinked. The
    history keeps the version, marked as undone, with the links it had.
    Overrides are not touched.

    Args:
        connection: An open connection from `db.connect()`.
        transaction_id: The split transaction.
        now: The time to record (tests pass a fixed one).
        expected_version: The history version the caller's window opened; if
            it is no longer current the undo is refused. None skips the check.

    Returns:
        How many pieces were removed.

    Raises:
        SplitError: If the transaction does not exist, is not split, or has a piece
            in a refund link.
    """
    with db.write_transaction(connection):
        return undo_split_in_open_transaction(
            connection, transaction_id, now, expected_version
        )


def undo_split_in_open_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    now: datetime.datetime | None = None,
    expected_version: int | None = None,
) -> int:
    """Do the work of `undo_split` inside a transaction the caller opened.

    Args:
        connection: An open connection, inside a write transaction.
        transaction_id: The split transaction.
        now: The time to record.
        expected_version: As in `undo_split`.

    Returns:
        How many pieces were removed.

    Raises:
        SplitError: As in `undo_split`.
    """
    _load_parent(connection, transaction_id)
    _refuse_if_changed_since(connection, transaction_id, expected_version)
    if refund_guards.is_linked(connection, transaction_id):
        raise _linked_error(
            connection, transaction_id, refund_guards.UNDO_BREAK_UP_MESSAGE
        )

    split_history.end_current_version(
        connection, transaction_id, split_history.UNDONE, db.timestamp(now)
    )
    _remove_links_of_receipt(connection, transaction_id)
    cursor = connection.execute(
        "DELETE FROM transaction_splits WHERE parent_transaction_id = ?",
        (transaction_id,),
    )
    if cursor.rowcount == 0:
        raise SplitError(f"transaction {transaction_id} is not split; nothing to undo")
    return cursor.rowcount


# ---------------------------------------------------------------------------
# Integrity check
# ---------------------------------------------------------------------------


def find_split_mismatches(connection: sqlite3.Connection) -> list[SplitMismatch]:
    """List split parents whose pieces do not add up to them.

    A safety net: on data made through `split_transaction` this is always
    empty. It exists to catch damage from anything that bypassed it.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One `SplitMismatch` per bad parent, ordered by transaction id.
    """
    rows = connection.execute(
        "SELECT t.transaction_id, t.amount_cents AS parent_cents,"
        " SUM(s.amount_cents) AS pieces_cents"
        " FROM transactions AS t"
        " JOIN transaction_splits AS s ON s.parent_transaction_id = t.transaction_id"
        " GROUP BY t.transaction_id"
        " HAVING SUM(s.amount_cents) <> t.amount_cents"
        " ORDER BY t.transaction_id"
    ).fetchall()

    mismatches = []
    for row in rows:
        mismatches.append(
            SplitMismatch(
                transaction_id=row["transaction_id"],
                parent_cents=row["parent_cents"],
                pieces_cents=row["pieces_cents"],
                difference_cents=row["parent_cents"] - row["pieces_cents"],
            )
        )
    return mismatches
