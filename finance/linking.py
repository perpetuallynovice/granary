"""Linking a purchase to its sale: plan first, then apply.

The link picker lets a person click "Link to Income" on a row, pick another
row (or an item, or a whole split receipt), and confirm. Some picks need a
question first (what to call a new item? which of two items to keep?), so
linking is two steps:

1. `plan_link` READS the database and says what would happen. It never writes,
   so closing the window never leaves anything half done.
2. `apply_link` works the plan out AGAIN inside one write transaction and
   refuses if it no longer matches what the window showed (for example
   somebody linked the row in another tab). Then it makes every change at once.

Terms: the SOURCE is the row or piece whose link cell was clicked. The PICKED
thing is the chosen result: an item, a whole row, one piece, or a whole split
receipt (all of its pieces). Money in is always linked as a `sale`; money out
is linked as a `purchase`, `cost`, or `fee`, chosen in the window.

The decision table (source's item -> what was picked -> plan):

    any      | the source itself, or a row in a transfer | refused
    none     | item I                                    | join I
    I        | item I                                    | already
    J        | item I (not J)                            | merge I and J
    none     | row/piece, unlinked                       | new_item
    none     | row/piece in item I                       | join I (source joins)
    I        | row/piece, unlinked                       | join I (picked joins)
    I        | row/piece in I                            | already
    J        | row/piece in I (not J)                    | merge I and J
    none or I| whole receipt                             | join or new_item; pieces
             |                                           | in another item ->
             |                                           | move_pieces (ask first)

Linking never changes a row's amount, date, currency, description, or category.
"""

import sqlite3
from dataclasses import dataclass

from finance import db, deleted_guards, items, refund_guards
from finance.records import is_in_confirmed_pair

KIND_ITEM = "item"
KIND_ROW = "row"
KIND_PIECE = "piece"
KIND_RECEIPT = "receipt"

PLAN_REFUSED = "refused"
PLAN_ALREADY = "already"
PLAN_JOIN = "join"
PLAN_NEW_ITEM = "new_item"
PLAN_MERGE = "merge"
PLAN_MOVE_PIECES = "move_pieces"

# What a new item is called when the money-out description is empty.
FALLBACK_ITEM_NAME = "New item"
MONEY_OUT_ROLES = (items.PURCHASE, items.COST, items.FEE)

STALE_MESSAGE = "This changed while the window was open. Search again."
SAME_ROW_MESSAGE = "A row cannot be linked to itself."
TRANSFER_MESSAGE = "A row that is part of a transfer cannot be linked."
SAME_DIRECTION_MESSAGE = "Pick something going the other way: money out to money in."
MIXED_PIECES_MESSAGE = (
    "This receipt's pieces already belong to different items. "
    "Link its pieces one at a time."
)
ALREADY_MESSAGE = "These are already linked to the same item."


class LinkError(ValueError):
    """A link was refused; nothing changed."""


@dataclass(frozen=True)
class LinkTarget:
    """Something that can be linked or picked.

    Attributes:
        kind: `item`, `row`, `piece`, or `receipt`.
        item_id: Set for an item.
        transaction_id: Set for a row, piece, or receipt.
        split_id: Set for a piece.
    """

    kind: str
    item_id: int | None = None
    transaction_id: int | None = None
    split_id: int | None = None

    def key(self) -> str:
        """Write the target as text, such as `item-4` or `piece-17-52`.

        The picker grid uses this text as each result's row ID.

        Returns:
            The key.
        """
        if self.kind == KIND_ITEM:
            return f"item-{self.item_id}"
        if self.kind == KIND_ROW:
            return f"row-{self.transaction_id}"
        if self.kind == KIND_PIECE:
            return f"piece-{self.transaction_id}-{self.split_id}"
        return f"receipt-{self.transaction_id}"

    @classmethod
    def from_key(cls, text: str) -> LinkTarget:
        """Read a key made by `key()`.

        Args:
            text: For example `row-17`.

        Returns:
            The target.

        Raises:
            ValueError: If the text is not a key.
        """
        parts = str(text).split("-")
        try:
            numbers = [int(part) for part in parts[1:]]
        except ValueError as error:
            raise ValueError("not a link target key") from error
        kind = parts[0]
        if kind == KIND_ITEM and len(numbers) == 1:
            return cls(kind, item_id=numbers[0])
        if kind in (KIND_ROW, KIND_RECEIPT) and len(numbers) == 1:
            return cls(kind, transaction_id=numbers[0])
        if kind == KIND_PIECE and len(numbers) == 2:
            return cls(kind, transaction_id=numbers[0], split_id=numbers[1])
        raise ValueError("not a link target key")


@dataclass(frozen=True)
class LinkPlan:
    """What a link would do, and what the window must ask first.

    Attributes:
        kind: `refused`, `already`, `join`, `new_item`, `merge`, or
            `move_pieces`.
        message: Plain words for the window.
        target_item_id: The item that ends up holding the links, if known.
        merge_item_ids: The two items to choose between, for a merge.
        suggested_name: A name for a new item.
        pieces_to_move: How many pieces would leave another item.
        role_needed: True when a money-out row is being linked, so the window
            must ask for its role.
        suggested_role: The role to preselect when one is needed.
    """

    kind: str
    message: str
    target_item_id: int | None = None
    merge_item_ids: tuple[int, int] | None = None
    suggested_name: str | None = None
    pieces_to_move: int = 0
    role_needed: bool = False
    suggested_role: str | None = None


@dataclass(frozen=True)
class LinkResult:
    """What a finished link did.

    Attributes:
        item_id: The item the rows now belong to.
        message: A plain sentence.
    """

    item_id: int
    message: str


@dataclass(frozen=True)
class _Party:
    """One row or piece involved in a link, as the database holds it now."""

    transaction_id: int
    split_id: int | None
    amount_cents: int
    description: str
    item_id: int | None


# ---------------------------------------------------------------------------
# Reading the database
# ---------------------------------------------------------------------------


def _party(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None
) -> _Party:
    """Read one row or piece with its current item.

    Args:
        connection: An open connection.
        transaction_id: The transaction.
        split_id: The piece, or None for the whole row.

    Returns:
        The party.

    Raises:
        LinkError: If the row or piece no longer exists, or the row is deleted.
    """
    deleted_guards.refuse_deleted(connection, transaction_id, LinkError)
    if split_id is None:
        row = connection.execute(
            "SELECT t.description, t.amount_cents AS amount, l.item_id"
            " FROM transactions AS t"
            " LEFT JOIN item_links AS l ON l.transaction_id = t.transaction_id"
            "   AND l.split_id IS NULL"
            " WHERE t.transaction_id = ?",
            (transaction_id,),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT t.description, s.amount_cents AS amount, l.item_id"
            " FROM transaction_splits AS s"
            " JOIN transactions AS t ON t.transaction_id = s.parent_transaction_id"
            " LEFT JOIN item_links AS l ON l.split_id = s.split_id"
            " WHERE s.split_id = ? AND s.parent_transaction_id = ?",
            (split_id, transaction_id),
        ).fetchone()
    if row is None:
        raise LinkError(STALE_MESSAGE)
    return _Party(
        transaction_id, split_id, int(row["amount"]), row["description"], row["item_id"]
    )


def _receipt_parties(
    connection: sqlite3.Connection, transaction_id: int
) -> list[_Party]:
    """Read every piece of a split receipt.

    Args:
        connection: An open connection.
        transaction_id: The receipt.

    Returns:
        One party per piece, in order. Empty if it is not split.
    """
    rows = connection.execute(
        "SELECT split_id FROM transaction_splits WHERE parent_transaction_id = ?"
        " ORDER BY piece_number",
        (transaction_id,),
    ).fetchall()
    return [_party(connection, transaction_id, row["split_id"]) for row in rows]


def source_target(transaction_id: int, split_id: int | None) -> LinkTarget:
    """Describe the clicked row or piece as a link target.

    Args:
        transaction_id: The clicked transaction.
        split_id: The clicked piece, or None for a whole row.

    Returns:
        A `row` or `piece` target.
    """
    if split_id is None:
        return LinkTarget(KIND_ROW, transaction_id=transaction_id)
    return LinkTarget(KIND_PIECE, transaction_id=transaction_id, split_id=split_id)


def _item_exists(connection: sqlite3.Connection, item_id: int | None) -> bool:
    """Say whether an item still exists."""
    row = connection.execute(
        "SELECT 1 FROM items WHERE item_id = ?", (item_id,)
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def _picked_parties(connection: sqlite3.Connection, picked: LinkTarget) -> list[_Party]:
    """Read the rows or pieces a pick stands for (none for an item).

    Args:
        connection: An open connection.
        picked: The chosen result.

    Returns:
        One party for a row or piece, every piece for a receipt, nothing for
        an item.
    """
    if picked.kind == KIND_ROW:
        return [_party(connection, picked.transaction_id, None)]
    if picked.kind == KIND_PIECE:
        return [_party(connection, picked.transaction_id, picked.split_id)]
    if picked.kind == KIND_RECEIPT:
        parties = _receipt_parties(connection, picked.transaction_id)
        if not parties:
            raise LinkError(STALE_MESSAGE)
        return parties
    return []


def _refusal(
    connection: sqlite3.Connection,
    source: LinkTarget,
    source_party: _Party,
    picked: LinkTarget,
    picked_parties: list[_Party],
) -> str | None:
    """Say why a pick cannot be linked at all, if it cannot.

    Args:
        connection: An open connection.
        source: The clicked row or piece.
        source_party: The source as the database holds it.
        picked: The chosen result.
        picked_parties: What the pick stands for.

    Returns:
        A plain message, or None when the pick is allowed.
    """
    if picked.kind in (KIND_ROW, KIND_PIECE) and picked == source:
        return SAME_ROW_MESSAGE
    if picked.kind == KIND_RECEIPT and picked.transaction_id == source.transaction_id:
        return SAME_ROW_MESSAGE
    if is_in_confirmed_pair(connection, source.transaction_id):
        return TRANSFER_MESSAGE
    for party in picked_parties:
        if is_in_confirmed_pair(connection, party.transaction_id):
            return TRANSFER_MESSAGE
        if (party.amount_cents > 0) == (source_party.amount_cents > 0):
            return SAME_DIRECTION_MESSAGE
    # A refund linked to its purchase cannot also be a resale. A purchase that was
    # refunded in part can still be sold.
    for party in (source_party, *picked_parties):
        row = (party.transaction_id, party.split_id)
        if refund_guards.is_linked_refund(connection, row):
            return refund_guards.refusal_for_link(
                connection,
                party.transaction_id,
                refund_guards.RESALE_MESSAGE,
                party.split_id,
            )
    return None


def _money_out_description(source_party: _Party, picked_parties: list[_Party]) -> str:
    """Pick the description a new item should be named after.

    Args:
        source_party: The clicked row or piece.
        picked_parties: What was picked.

    Returns:
        The money-out side's description, or a fallback.
    """
    candidates = [source_party, *picked_parties]
    for party in candidates:
        if party.amount_cents < 0 and party.description.strip():
            return party.description.strip()
    return FALLBACK_ITEM_NAME


def _plan_for_item(
    connection: sqlite3.Connection, source_party: _Party, picked: LinkTarget
) -> LinkPlan:
    """Plan a pick of an existing item.

    Args:
        connection: An open connection.
        source_party: The clicked row or piece.
        picked: The chosen item.

    Returns:
        The plan.
    """
    if not _item_exists(connection, picked.item_id):
        raise LinkError(STALE_MESSAGE)
    if source_party.item_id == picked.item_id:
        return LinkPlan(PLAN_ALREADY, ALREADY_MESSAGE, picked.item_id)
    if source_party.item_id is not None:
        return _merge_plan(source_party.item_id, picked.item_id)
    return _join_plan(connection, picked.item_id, source_party.amount_cents < 0)


def _merge_plan(first_item_id: int, second_item_id: int) -> LinkPlan:
    """Plan a merge of two items.

    Args:
        first_item_id: One item.
        second_item_id: The other item.

    Returns:
        A `merge` plan; the window asks which item to keep.
    """
    return LinkPlan(
        PLAN_MERGE,
        "These belong to two different items. Choose which item to keep; "
        "the other is merged into it.",
        merge_item_ids=(first_item_id, second_item_id),
    )


def _join_plan(
    connection: sqlite3.Connection, item_id: int, money_out_linked: bool
) -> LinkPlan:
    """Plan joining an existing item.

    Args:
        connection: An open connection.
        item_id: The item that is joined.
        money_out_linked: True when a money-out row will be newly linked (so a
            role is needed).

    Returns:
        A `join` plan.
    """
    role = items.suggested_role(connection, item_id) if money_out_linked else None
    return LinkPlan(
        PLAN_JOIN,
        "This will be linked to the item you picked.",
        target_item_id=item_id,
        role_needed=money_out_linked,
        suggested_role=role,
    )


def _new_item_plan(name: str, money_out_linked: bool) -> LinkPlan:
    """Plan creating a new item.

    Args:
        name: The suggested name.
        money_out_linked: True when a money-out row will be linked.

    Returns:
        A `new_item` plan.
    """
    return LinkPlan(
        PLAN_NEW_ITEM,
        "A new item will be created. Check its name.",
        suggested_name=name,
        role_needed=money_out_linked,
        suggested_role=items.PURCHASE if money_out_linked else None,
    )


def _plan_for_rows(
    connection: sqlite3.Connection,
    source_party: _Party,
    picked_parties: list[_Party],
) -> LinkPlan:
    """Plan a pick of one row or piece.

    Args:
        connection: An open connection.
        source_party: The clicked row or piece.
        picked_parties: The one picked row or piece.

    Returns:
        The plan.
    """
    (other,) = picked_parties
    source_item, other_item = source_party.item_id, other.item_id

    if source_item is not None and other_item is not None:
        if source_item == other_item:
            return LinkPlan(PLAN_ALREADY, ALREADY_MESSAGE, source_item)
        return _merge_plan(source_item, other_item)
    if source_item is None and other_item is None:
        name = _money_out_description(source_party, picked_parties)
        money_out = source_party.amount_cents < 0 or other.amount_cents < 0
        return _new_item_plan(name, money_out)

    # Exactly one side has an item: the other side joins it.
    if source_item is not None:
        return _join_plan(connection, source_item, other.amount_cents < 0)
    return _join_plan(connection, other_item, source_party.amount_cents < 0)


def _receipt_target_item(
    source_party: _Party, picked_parties: list[_Party]
) -> int | None | str:
    """Choose which item a whole receipt's pieces should end up in.

    Args:
        source_party: The clicked row or piece.
        picked_parties: Every piece of the receipt.

    Returns:
        The source's item; else the one item every linked piece shares; None
        when no piece is linked; or "mixed" when pieces sit in different items.
    """
    if source_party.item_id is not None:
        return source_party.item_id
    linked = {party.item_id for party in picked_parties if party.item_id is not None}
    if not linked:
        return None
    if len(linked) == 1:
        return linked.pop()
    return "mixed"


def _plan_for_receipt(
    connection: sqlite3.Connection,
    source_party: _Party,
    picked_parties: list[_Party],
) -> LinkPlan:
    """Plan a pick of a whole split receipt (all of its pieces).

    Args:
        connection: An open connection.
        source_party: The clicked row or piece.
        picked_parties: Every piece of the receipt.

    Returns:
        The plan.
    """
    target = _receipt_target_item(source_party, picked_parties)
    receipt_money_out = picked_parties[0].amount_cents < 0

    if target == "mixed":
        return LinkPlan(PLAN_REFUSED, MIXED_PIECES_MESSAGE)
    if target is None:
        name = _money_out_description(source_party, picked_parties)
        return _new_item_plan(name, receipt_money_out or source_party.amount_cents < 0)

    elsewhere = [p for p in picked_parties if p.item_id not in (None, target)]
    unlinked = [p for p in picked_parties if p.item_id is None]
    if not elsewhere and not unlinked and source_party.item_id == target:
        return LinkPlan(PLAN_ALREADY, ALREADY_MESSAGE, target)
    if elsewhere:
        return _move_plan(connection, target, len(elsewhere), receipt_money_out)
    return _join_plan(connection, target, receipt_money_out)


def _move_plan(
    connection: sqlite3.Connection, item_id: int, count: int, money_out: bool
) -> LinkPlan:
    """Plan moving pieces out of another item.

    Args:
        connection: An open connection.
        item_id: The item the pieces move to.
        count: How many pieces would move.
        money_out: True when the pieces are money out (a role is needed).

    Returns:
        A `move_pieces` plan; the window asks first.
    """
    role = items.suggested_role(connection, item_id) if money_out else None
    noun = "piece belongs" if count == 1 else "pieces belong"
    return LinkPlan(
        PLAN_MOVE_PIECES,
        f"{count} of this receipt's {noun} to another item. "
        "They will move to this item.",
        target_item_id=item_id,
        pieces_to_move=count,
        role_needed=money_out,
        suggested_role=role,
    )


def plan_link(
    connection: sqlite3.Connection, source: LinkTarget, picked: LinkTarget
) -> LinkPlan:
    """Work out what linking `source` to `picked` would do. Never writes.

    Args:
        connection: An open connection from `db.connect()`.
        source: The clicked row or piece.
        picked: The chosen item, row, piece, or whole receipt.

    Returns:
        The plan (see the decision table in the module docstring).

    Raises:
        LinkError: If the source or the pick no longer exists.
        ValueError: If `source` is not a row or piece.
    """
    if source.kind not in (KIND_ROW, KIND_PIECE):
        raise ValueError("the source of a link must be a row or a piece")
    source_party = _party(connection, source.transaction_id, source.split_id)
    picked_parties = _picked_parties(connection, picked)

    refusal = _refusal(connection, source, source_party, picked, picked_parties)
    if refusal is not None:
        return LinkPlan(PLAN_REFUSED, refusal)
    if picked.kind == KIND_ITEM:
        return _plan_for_item(connection, source_party, picked)
    if picked.kind == KIND_RECEIPT:
        return _plan_for_receipt(connection, source_party, picked_parties)
    return _plan_for_rows(connection, source_party, picked_parties)


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------


def _check_answers_fit(
    plan: LinkPlan,
    role: str | None,
    new_item_name: str | None,
    keep_item_id: int | None,
    move_pieces: bool,
) -> None:
    """Refuse answers that do not match the plan worked out just now.

    The window only offers the questions the plan needs, so any mismatch means
    the data changed while the window was open.

    Args:
        plan: The plan worked out inside the write transaction.
        role: The chosen role, or None.
        new_item_name: The typed item name, or None.
        keep_item_id: The item chosen to keep in a merge, or None.
        move_pieces: Whether the "move them" box was ticked.

    Raises:
        LinkError: With the "changed while the window was open" message.
    """
    wants_name = plan.kind == PLAN_NEW_ITEM
    has_name = bool(new_item_name and new_item_name.strip())
    wants_keep = plan.kind == PLAN_MERGE
    keep_fits = wants_keep and keep_item_id in (plan.merge_item_ids or ())
    wants_move = plan.kind == PLAN_MOVE_PIECES

    if wants_name != has_name or wants_keep != (keep_item_id is not None):
        raise LinkError(STALE_MESSAGE)
    if wants_keep and not keep_fits:
        raise LinkError(STALE_MESSAGE)
    if wants_move != move_pieces:
        raise LinkError(STALE_MESSAGE)
    if plan.role_needed and role not in MONEY_OUT_ROLES:
        raise LinkError(STALE_MESSAGE)


def _parties_to_link(
    source_party: _Party, picked_parties: list[_Party], item_id: int
) -> list[_Party]:
    """List the rows and pieces that must be (re)linked to reach `item_id`.

    Args:
        source_party: The clicked row or piece.
        picked_parties: What was picked (empty for an item).
        item_id: The item everything should end up in.

    Returns:
        Every party not already in that item.
    """
    return [p for p in [source_party, *picked_parties] if p.item_id != item_id]


def _link_parties(
    connection: sqlite3.Connection,
    parties: list[_Party],
    item_id: int,
    role: str | None,
) -> None:
    """Link each party to the item, moving it first if it was elsewhere.

    Money in is always a `sale`; money out gets the chosen role.

    Args:
        connection: An open connection, inside a write transaction.
        parties: The rows and pieces to link.
        item_id: The item.
        role: The role for money-out parties.

    Raises:
        LinkError: If the database rules refuse a link.
    """
    for party in parties:
        party_role = items.SALE if party.amount_cents > 0 else role
        try:
            items.unlink_transaction(connection, party.transaction_id, party.split_id)
            items.link_transaction(
                connection,
                party.transaction_id,
                item_id,
                party_role,
                party.split_id,
            )
        except items.ItemError as error:
            raise LinkError(str(error)) from error


def _carry_out(
    connection: sqlite3.Connection,
    plan: LinkPlan,
    source_party: _Party,
    picked_parties: list[_Party],
    role: str | None,
    new_item_name: str | None,
    keep_item_id: int | None,
) -> int:
    """Make the changes a plan describes.

    Args:
        connection: An open connection, inside a write transaction.
        plan: The checked plan.
        source_party: The clicked row or piece.
        picked_parties: What was picked.
        role: The chosen role for money-out parties.
        new_item_name: The name for a new item.
        keep_item_id: The item to keep in a merge.

    Returns:
        The item the rows now belong to.
    """
    if plan.kind == PLAN_MERGE:
        first, second = plan.merge_item_ids
        remove_id = second if keep_item_id == first else first
        items.merge_items_in_open_transaction(connection, keep_item_id, remove_id)
        return keep_item_id

    if plan.kind == PLAN_NEW_ITEM:
        item_id = items.add_item(connection, new_item_name)
    else:
        item_id = plan.target_item_id
    parties = _parties_to_link(source_party, picked_parties, item_id)
    _link_parties(connection, parties, item_id, role)
    return item_id


def apply_link(
    connection: sqlite3.Connection,
    source: LinkTarget,
    picked: LinkTarget,
    role: str | None,
    new_item_name: str | None = None,
    keep_item_id: int | None = None,
    move_pieces: bool = False,
) -> LinkResult:
    """Make the link, all at once or not at all.

    Works the plan out again inside one write transaction and refuses when the
    answers no longer fit it. Never changes a row's amount, date, currency,
    description, or category.

    Args:
        connection: An open connection from `db.connect()`.
        source: The clicked row or piece.
        picked: The chosen item, row, piece, or whole receipt.
        role: `purchase`, `cost`, or `fee` for money-out rows being linked.
        new_item_name: The name, exactly when the plan is `new_item`.
        keep_item_id: The item to keep, exactly when the plan is `merge`.
        move_pieces: True, exactly when the plan is `move_pieces`.

    Returns:
        The item the rows now belong to, and a plain message.

    Raises:
        LinkError: If the link is refused or the plan changed. Nothing
            changed.
    """
    with db.write_transaction(connection):
        plan = plan_link(connection, source, picked)
        if plan.kind == PLAN_REFUSED:
            raise LinkError(plan.message)
        if plan.kind == PLAN_ALREADY:
            return LinkResult(plan.target_item_id, ALREADY_MESSAGE)

        _check_answers_fit(plan, role, new_item_name, keep_item_id, move_pieces)
        source_party = _party(connection, source.transaction_id, source.split_id)
        picked_parties = _picked_parties(connection, picked)
        item_id = _carry_out(
            connection,
            plan,
            source_party,
            picked_parties,
            role,
            new_item_name,
            keep_item_id,
        )
    return LinkResult(item_id, "Linked.")
