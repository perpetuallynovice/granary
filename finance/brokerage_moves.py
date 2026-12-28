"""Reading the money of brokerage accounts, and where it went between them.

How it fits the app: `brokerage_marks.py` reads here which deposits and wires there are.
`transfer_search.py` asks which accounts hold money that was counted as income already,
because a wire from there must not count as income a second time. Both need the same
answers, so these stand in a file of their own.

A *journal* is what Schwab calls a move between two accounts at Schwab.
"""

import datetime
import sqlite3
from collections.abc import Iterable

from finance import investments

# The raw read that the constitution allows for this: brokerage rows with cash, each
# with its mark and whether it is half of a confirmed transfer. Whether a row is money
# from outside at all is decided in Python, by `investments.action_group`.
_ROWS_SQL = (
    "SELECT activity.activity_id, activity.account_id, activity.activity_date,"
    " activity.action, activity.symbol, activity.quantity_ten_thousandths,"
    " activity.description, activity.amount_cents, activity.currency,"
    " accounts.name AS account_name, accounts.owner, accounts.account_type,"
    " mark.kind, mark.category, mark.gift_for, mark.sent_to,"
    " EXISTS (SELECT 1 FROM transfer_pairs AS pair"
    "   WHERE pair.status = 'confirmed'"
    "   AND activity.activity_id IN (pair.out_activity_id, pair.in_activity_id))"
    " AS is_paired"
    " FROM investment_activity AS activity"
    " JOIN accounts ON accounts.account_id = activity.account_id"
    " LEFT JOIN brokerage_marks AS mark ON mark.activity_id = activity.activity_id"
    " WHERE activity.activity_date BETWEEN ? AND ?"
    " AND activity.amount_cents IS NOT NULL AND activity.amount_cents <> 0"
    " ORDER BY activity.activity_date, activity.activity_id"
)
# The kinds of a mark that say: this money was counted as income.
_COUNTED_KINDS = ("income", "gift")


def has_marks(connection: sqlite3.Connection) -> bool:
    """Say whether any brokerage row has a mark."""
    return connection.execute("SELECT 1 FROM brokerage_marks").fetchone() is not None


def read_money_rows(
    connection: sqlite3.Connection,
    since: datetime.date = datetime.date.min,
    until: datetime.date = datetime.date.max,
) -> list[sqlite3.Row]:
    """Read the money that came into the brokerage accounts or left them.

    Args:
        connection: An open connection from `db.connect()`.
        since: The first day.
        until: The last day.

    Returns:
        The rows with their marks, oldest first. Trades, dividends and fees are not
        among them.
    """
    days = (since.isoformat(), until.isoformat())
    return [row for row in connection.execute(_ROWS_SQL, days) if _is_money(row)]


def _is_money(row: sqlite3.Row) -> bool:
    """Say whether a brokerage row is money from or to the outside."""
    group = investments.action_group(
        row["action"],
        row["symbol"],
        row["quantity_ten_thousandths"],
        row["amount_cents"],
    )
    return group == investments.GROUP_MONEY


# --- Moves between two brokerage accounts ---------------------------------------


def _pair_journals(coming: list[sqlite3.Row], leaving: list[sqlite3.Row]) -> set[int]:
    """Find which journals of one day and size are each other's other half.

    A pair needs money in and money out in two different accounts. As many pairs as
    possible are made: when a row finds only partners that are taken, the row that took
    one looks for another. (This is known as finding "augmenting paths".)

    Args:
        coming: The rows with money in. Rows that come first are paired first.
        leaving: The rows with money out, likewise.

    Returns:
        The numbers of all rows that have a partner.
    """
    partner_of: dict[int, sqlite3.Row] = {}

    def find_partner(row: sqlite3.Row, seen: set[int]) -> bool:
        """Give a row with money in a partner, moving others if that helps."""
        for other in leaving:
            number = other["activity_id"]
            if other["account_id"] == row["account_id"] or number in seen:
                continue
            seen.add(number)
            if number not in partner_of or find_partner(partner_of[number], seen):
                partner_of[number] = row
                return True
        return False

    for row in coming:
        find_partner(row, set())
    return set(partner_of) | {row["activity_id"] for row in partner_of.values()}


def _group_journals(
    rows: Iterable[sqlite3.Row],
) -> list[tuple[list[sqlite3.Row], list[sqlite3.Row]]]:
    """Put the journals of one day, currency and size together.

    Returns:
        For each group the rows with money in and the rows with money out. Rows without
        a mark come first, so that a mark stays as long as it can.
    """
    journals: dict[tuple, tuple[list, list]] = {}
    for row in sorted(rows, key=lambda row: (row["kind"] is not None, row[0])):
        if row["is_paired"] or row["action"].strip() != investments.ACTION_JOURNAL:
            continue
        cents = row["amount_cents"]
        key = (row["activity_date"], row["currency"], abs(cents))
        coming, leaving = journals.setdefault(key, ([], []))
        (coming if cents > 0 else leaving).append(row)
    return list(journals.values())


def find_moves(rows: Iterable[sqlite3.Row]) -> set[int]:
    """Find the journals that only moved money between two brokerage accounts.

    Args:
        rows: From `read_money_rows`. Half of a confirmed transfer is never a move.

    Returns:
        Their numbers.
    """
    moved: set[int] = set()
    for coming, leaving in _group_journals(rows):
        moved |= _pair_journals(coming, leaving)
    return moved


def counted_accounts(rows: Iterable[sqlite3.Row]) -> set[int]:
    """Find the accounts that hold money which was counted as income already.

    That is every account with a deposit marked as income or a gift, and every account
    that such money may have moved on to. When several journals of one day have the same
    size, nobody can tell which belongs to which, so all of them count here.

    Args:
        rows: From `read_money_rows`, of all days.

    Returns:
        The numbers of the accounts.
    """
    rows = list(rows)
    moved = find_moves(rows)
    found = {row["account_id"] for row in rows if row["kind"] in _COUNTED_KINDS}
    steps = []
    for coming, leaving in _group_journals(rows):
        from_accounts = {r["account_id"] for r in leaving if r["activity_id"] in moved}
        to_accounts = {r["account_id"] for r in coming if r["activity_id"] in moved}
        steps.append((from_accounts, to_accounts))

    # Money can move on again, so look until no account is added any more.
    count_before = -1
    while len(found) != count_before:
        count_before = len(found)
        for from_accounts, to_accounts in steps:
            if from_accounts & found:
                found |= to_accounts
    return found
