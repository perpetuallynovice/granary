"""Tests for the offer to file a shop's other rows the same way (invented data only).

Each test changes one thing about a household in which the offer does appear, and looks
whether it is still there. So every condition is shown to matter.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest

from finance import (
    bulk_categories,
    categories,
    db,
    records,
    refund_links,
    review_choices,
    same_shop,
    settings,
    splits,
)
from finance.bulk_categories import RowChoice

DAY = datetime.date(2026, 12, 11)
BAKERY = "BACKHAUS HAFEN"


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """A credit card, on which every purchase waits for a category."""
    return records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


def add(
    connection: sqlite3.Connection,
    card: int,
    text: str,
    cents: int = -500,
    category: str | None = None,
    days_ago: int = 0,
) -> int:
    """Helper: one invented row, filed by hand when a category is given."""
    day = DAY - datetime.timedelta(days=days_ago)
    row = records.add_transaction(connection, card, day, cents, "USD", text)
    if category is not None:
        records.set_override(connection, row, category=category)
    return row


def bakery(connection: sqlite3.Connection, card: int) -> int:
    """Helper: the bakery filed twice, with four more rows waiting.

    Returns:
        The row that was filed last.
    """
    add(connection, card, f"{BAKERY} 01", category="dining", days_ago=30)
    for number in range(4):
        add(connection, card, f"{BAKERY} 1{number}", -510 - number, days_ago=number)
    return add(connection, card, f"{BAKERY} 02", category="dining", days_ago=20)


def offered(connection: sqlite3.Connection, filed: int, *not_now: str) -> list[int]:
    """Helper: the offered transactions, or an empty list without an offer."""
    offer = same_shop.find_offer(connection, (filed, None), not_now)
    return [] if offer is None else [row.row[0] for row in offer.rows]


def test_the_second_time_the_other_four_are_offered(connection, card) -> None:
    """Check: what the offer names, newest first."""
    filed = bakery(connection, card)
    offer = same_shop.find_offer(connection, (filed, None))
    assert (offer.shop_key, offer.category) == (BAKERY, "dining")
    assert [row.description for row in offer.rows] == [
        f"{BAKERY} 10",
        f"{BAKERY} 11",
        f"{BAKERY} 12",
        f"{BAKERY} 13",
    ]
    first = offer.rows[0]
    assert (first.txn_date, first.amount_cents, first.currency) == (
        "2026-12-11",
        -510,
        "USD",
    )


def test_asking_stores_nothing(connection, card) -> None:
    """Check: finding the offer files no row."""
    filed = bakery(connection, card)
    before = list(connection.iterdump())
    assert offered(connection, filed)
    assert list(connection.iterdump()) == before


def test_once_is_not_enough(connection, card) -> None:
    """Check: at least two transactions were filed."""
    filed = add(connection, card, f"{BAKERY} 01", category="dining")
    add(connection, card, f"{BAKERY} 02")
    assert offered(connection, filed) == []


def test_two_pieces_of_one_receipt_are_one_transaction(connection, card) -> None:
    """Check: a broken-up receipt counts once."""
    receipt = add(connection, card, f"{BAKERY} 01", -1000)
    add(connection, card, f"{BAKERY} 02")
    pieces = [splits.SplitPiece(-600, "dining"), splits.SplitPiece(-400, "dining")]
    first, _second = splits.split_transaction(connection, receipt, pieces)
    assert same_shop.find_offer(connection, (receipt, first)) is None
    # A second receipt makes two.
    filed = add(connection, card, f"{BAKERY} 03", category="dining")
    assert len(offered(connection, filed)) == 1


@pytest.mark.parametrize("special", categories.SPECIAL_CATEGORIES)
def test_no_offer_without_a_real_category(connection, card, special: str) -> None:
    """Check: "uncategorized" decides nothing, and a transfer is no habit."""
    add(connection, card, f"{BAKERY} 01", category=special)
    add(connection, card, f"{BAKERY} 02")
    filed = add(connection, card, f"{BAKERY} 03", category=special)
    assert offered(connection, filed) == []


def test_two_categories_are_no_answer(connection, card) -> None:
    """Check: also when the other one was for money coming back."""
    filed = bakery(connection, card)
    other = add(connection, card, f"{BAKERY} 03", category="gifts")
    assert offered(connection, filed) == offered(connection, other) == []
    records.set_override(connection, other, category="dining")
    assert len(offered(connection, filed)) == 4
    add(connection, card, f"{BAKERY} 04", 500, category="gifts")
    assert offered(connection, filed) == []


def test_the_first_word_alone_is_not_the_shop(connection, card) -> None:
    """Check: "Cat Cafe" and "Cat Hospital"."""
    add(connection, card, "CAT CAFE", category="dining")
    filed = add(connection, card, "CAT CAFE", category="dining")
    add(connection, card, "CAT HOSPITAL")
    assert offered(connection, filed) == []
    waiting = add(connection, card, "CAT CAFE")
    assert offered(connection, filed) == [waiting]


def test_a_payment_that_names_no_shop(connection, card) -> None:
    """Check: PayPal without a shop, and a text without letters."""
    for text in ("PAYPAL", "12345"):
        add(connection, card, text, category="misc")
        filed = add(connection, card, text, category="misc")
        add(connection, card, text)
        assert offered(connection, filed) == []


def test_money_must_go_the_same_way(connection, card) -> None:
    """Check: both among the waiting rows and among the filed ones."""
    filed = bakery(connection, card)
    refund = add(connection, card, f"{BAKERY} 20", 500)
    assert refund not in offered(connection, filed)
    # Money in filed once: one money out and one money in are not two of a kind.
    records.set_override(connection, refund, category="dining")
    add(connection, card, f"{BAKERY} 21", 700)
    assert offered(connection, refund) == []


def test_not_now_and_dont_ask_again(connection, card, tmp_path: Path) -> None:
    """Check: that the second one outlives a restart."""
    filed = bakery(connection, card)
    assert offered(connection, filed, BAKERY) == []
    assert len(offered(connection, filed, "ANOTHER SHOP")) == 4

    same_shop.stop_offering(connection, BAKERY)
    same_shop.stop_offering(connection, BAKERY)
    assert offered(connection, filed) == []
    assert same_shop.list_not_offered(connection) == [BAKERY]
    file = connection.execute("PRAGMA database_list").fetchone()["file"]
    again = db.connect(Path(file))
    assert same_shop.list_not_offered(again) == [BAKERY]
    again.close()

    same_shop.offer_again(connection, [BAKERY, "NEVER STOPPED"])
    assert same_shop.list_not_offered(connection) == []
    assert len(offered(connection, filed)) == 4


def test_the_switch(connection, card) -> None:
    """Check: off means no offers, and on brings them back."""
    filed = bakery(connection, card)
    settings.set_offering_same_shop(connection, False)
    assert offered(connection, filed) == []
    settings.set_offering_same_shop(connection, True)
    assert len(offered(connection, filed)) == 4


def test_only_a_hand_choice_leads_to_an_offer(connection, card) -> None:
    """Check: a waiting row, and one that is gone."""
    bakery(connection, card)
    waiting = add(connection, card, f"{BAKERY} 30")
    assert offered(connection, waiting) == []
    assert offered(connection, 9999) == []


def test_a_linked_refund_counts_with_its_own_category(connection, card) -> None:
    """Check: what a refund takes over from its purchase is not a hand choice."""
    for days_ago in (3, 2):
        filed = add(connection, card, "TOY BARN", 900, "gifts", days_ago)
    waiting = add(connection, card, "TOY BARN", 300)
    purchase = add(connection, card, "OTHER SHOP", -900, "misc", 9)
    refund_links.link(connection, (filed, None), (purchase, None))
    assert offered(connection, filed) == [waiting]


def test_file_three_of_four_and_undo(connection, card) -> None:
    """Check: one Undo takes back exactly what was filed."""
    filed = bakery(connection, card)
    offer = same_shop.find_offer(connection, (filed, None))
    sql = "SELECT * FROM v_effective_transactions ORDER BY transaction_id"
    before = [tuple(row) for row in connection.execute(sql)]
    ticked = [RowChoice(row.row, offer.category) for row in offer.rows[1:]]
    result = review_choices.accept(connection, ticked)
    assert result.saved == 3
    left = offered(connection, filed)
    assert left == [offer.rows[0].row[0]]
    bulk_categories.undo_change(connection, result.note)
    assert [tuple(row) for row in connection.execute(sql)] == before
