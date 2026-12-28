"""Which lines an opened row of the Transactions list shows.

How it fits the app: the list keeps a few columns, and everything else about a
row is in the row itself, which opens with an arrow. Python decides here which
lines apply to a row and puts their names on it, such as `note,group,paid_by`.
The browser only draws them (`app/assets/opened_row.js` and `transactions_list.js`).
`docs/DESIGN.md` says in one line which kinds of row show what.

`full_text`, `account` and `date` are listed for every row, because only the
browser knows whether the window is wide enough to show them already.
"""

from finance.categories import TRANSFER_NAME
from finance.marked_rows import SOURCE_BROKERAGE


def lines_for(row: dict, names_people: bool = True) -> list[str]:
    """Name the lines one grid row shows when it is opened.

    Args:
        row: A grid row from `transaction_rows`, with `category`,
            `amount_cents`, `currency`, `reporting_currency` and the label
            fields (`category_label`, `refund_line`, `item_line`,
            `break_up_label`, `piece_label`, `transfer_label`).
        names_people: False in a household of one. Then no line asks or says who, and a
            gift is a plain yes or no.

    Returns:
        The line names, Details first, then Connect, and "Delete" last, in display
        order.
    """
    if row.get("source") == SOURCE_BROKERAGE:
        return _lines_of_marked_money(row)
    # A transfer is money moving between own accounts: nobody "paid" it, and it
    # is never on the Map.
    is_transfer = row["category"] == TRANSFER_NAME
    lines = ["full_text", "note", "group"]
    if not is_transfer:
        if names_people:
            lines += ["paid_by", "funded_by"]
        if can_say_for_whom(row):
            lines.append("for")
        if row["amount_cents"] > 0:
            lines.append("counts_as")
        if row.get("can_be_gift"):
            lines.append("gift" if names_people else "own_gift")
        lines.append("place")
    if row["category_label"]:
        lines.append("category_from")
    if row["currency"] != row["reporting_currency"]:
        lines.append("converted")
    lines += ["account", "date"]
    # Every row in the list can be deleted.
    return [*lines, *_connect_lines(row), "delete"]


def _lines_of_marked_money(row: dict) -> list[str]:
    """Name the lines of a marked deposit or wire of a brokerage account.

    Nothing about it can be changed here, so its lines are only to be read. The last
    one leads to the page where its mark is changed.
    """
    lines = ["full_text", "group"]
    if row["currency"] != row["reporting_currency"]:
        lines.append("converted")
    return [*lines, "account", "date", "marked"]


def can_say_for_whom(row: dict) -> bool:
    """Say whether a row has the line "For".

    Args:
        row: A grid row. `for_people` is empty for a transfer, for income, and in a
            household of one, where every cost is for that person.

    Returns:
        True for a cost, and for a refund of one.
    """
    return bool(row.get("for_people"))


def _connect_lines(row: dict) -> list[str]:
    """Name the lines of the Connect group.

    Args:
        row: As for `lines_for`.

    Returns:
        The names, in display order; empty when the group has nothing.
    """
    lines = []
    if row["refund_line"]:
        lines.append("refund")
    if row["item_line"]:
        lines.append("item")
    if row["break_up_label"] or row["piece_label"]:
        lines.append("break_up")
    if row["transfer_label"]:
        lines.append("transfer")
    return lines
