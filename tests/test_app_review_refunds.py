"""Tests for Refunds on the Review page, in the list and on cards (invented data only).

The refund window itself is tested in `test_app_refund_window.py`; here it is about
which rows are listed, that nothing is linked without the window, and Undo.
"""

import datetime
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from conftest import seed_test_categories
from dash.exceptions import PreventUpdate
from household import TWO
from test_app_review import TAB, answer, draw, find, page, text_of
from test_app_review_card import by_type, controls

from app.components import (
    refund_callbacks,
    review_actions,
    review_card,
    review_session,
    review_view,
)
from app.components import refund_window as window
from app.components import review_card_callbacks as cards
from app.components.review_view import ReviewView
from app.components.transactions_grid import transaction_rows
from app.database import open_connection
from finance import queries, records, refund_links, refund_suggestions, review_queue

LIST = ReviewView("refunds")
CARDS = ReviewView("refunds", is_cards=True)
MARCH = datetime.date(2026, 3, 12)
APRIL = datetime.date(2026, 4, 2)


@pytest.fixture
def shop(data_page: object) -> dict[str, int]:
    """Two refunds with a likely purchase, and money in without one."""
    review_session._tabs.clear()
    rows = {
        "purchase": (MARCH, -12000, "EXAMPLE SHOES", "shopping"),
        "refund": (APRIL, 4000, "EXAMPLE SHOES", None),
        "bought": (MARCH, -2500, "OTHER SHOP", "misc"),
        # Decided by hand already, so it does not wait; it is still a likely refund.
        "back": (datetime.date(2026, 4, 9), 2500, "OTHER SHOP", "misc"),
        "wages": (APRIL, 300000, "EXAMPLE WAGES", None),
    }
    with open_connection() as connection:
        seed_test_categories(connection)
        account = records.add_account(
            connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
        )
        ids = {}
        for name, (day, cents, text, category) in rows.items():
            ids[name] = records.add_transaction(
                connection, account, day, cents, "USD", text
            )
            if category is not None:
                records.set_override(connection, ids[name], category=category)
    return ids


def rows_and_totals() -> list[dict]:
    """Helper: every row of the view, which every figure of the app is added from."""
    with open_connection() as connection:
        found = connection.execute("SELECT * FROM v_effective_transactions")
        return [dict(row) for row in found]


def links() -> int:
    """Helper: how many refunds are linked."""
    with open_connection() as connection:
        return connection.execute("SELECT COUNT(*) FROM refund_links").fetchone()[0]


def set_pressed(
    monkeypatch: pytest.MonkeyPatch, module: object, button_id: object
) -> None:
    """Helper: say which button Dash reports as pressed."""
    pressed = SimpleNamespace(triggered_id=button_id, triggered=[{"value": 1}])
    monkeypatch.setattr(module, "ctx", pressed)


def shown_link(opened: tuple) -> str:
    """Helper: what Link carries after the window drew the purchase."""
    chosen, options, refund, currency = opened[3], opened[2], opened[10], opened[11]
    values = refund_callbacks.show_purchase(chosen, options, True, refund, currency)
    assert values[2] is False
    return values[3]


def test_the_same_rows_as_the_mark_on_transactions(shop: dict) -> None:
    """Check: waiting or not, with the purchase beside each."""
    with open_connection() as connection:
        frame = queries.get_transactions(
            connection, queries.Filters(MARCH, datetime.date(2026, 12, 31))
        )
        likely = refund_suggestions.find_for_rows(connection, frame.to_dict("records"))
    marked = {
        row["row_key"]
        for row in transaction_rows(frame, suggestions=likely, household=TWO)
        if row["likely_refund"]
    }
    rows = find(draw(LIST), review_view.GRID_ID).rowData
    assert {row["row_key"] for row in rows} == marked
    assert [(row["description"], row["suggestion"]) for row in rows] == [
        ("OTHER SHOP", "OTHER SHOP, 2026-03-12?"),
        ("EXAMPLE SHOES", "EXAMPLE SHOES, 2026-03-12?"),
    ]


def test_money_in_shows_only_waiting_money_in(shop: dict) -> None:
    """Check: in the list and on the cards."""
    rows = find(draw(ReviewView("money-in")), review_view.GRID_ID).rowData
    assert rows and all(row["amount_cents"] > 0 for row in rows)
    assert "OTHER SHOP" not in [row["description"] for row in rows]
    body = draw(ReviewView("money-in", is_cards=True))
    assert f"{len(rows)} left" in text_of(body)


def test_a_refunds_card(shop: dict) -> None:
    """Check: what the card says, with exactly these controls."""
    body = draw(CARDS)
    text = text_of(find(body, review_card.CARD_ID))
    assert "Likely purchase OTHER SHOP, Mar 12" in text
    assert "Same shop, about the same amount." in text
    kinds = [one.id["type"] for one in controls(find(body, review_card.CARD_ID))]
    assert kinds == [
        review_card.ORDER_TYPE,
        review_card.PROGRESS_TYPE,
        review_card.PURCHASE_TYPE,
        review_card.NO_PURCHASE_TYPE,
        review_card.DELAY_TYPE,
    ]
    # The resale window is only on Transactions, so its link is not here.
    assert "I sold something instead" not in text_of(body)


def test_oldest_first_turns_the_refunds_round(shop: dict) -> None:
    """Check: 057, the order also works on Refunds."""
    with open_connection() as connection:
        newest_first = review_queue.read_queue(connection, "refunds", False)
        oldest_first = review_queue.read_queue(
            connection, "refunds", False, oldest_first=True
        )
    dates = [row.txn_date for row in oldest_first]
    assert len(dates) > 1 and dates == sorted(dates)
    assert {row.row_key for row in oldest_first} == {
        row.row_key for row in newest_first
    }


def test_link_from_the_list_and_undo(shop: dict, monkeypatch) -> None:
    """Check: the window first, then Link, then Undo."""
    before = rows_and_totals()
    click = {"rowId": str(shop["refund"]), "colId": "suggestion", "value": 5}
    opened = page().open_refund_window(click)
    assert opened[0] is True and opened[1].startswith("Refund 40.00 USD")
    link = shown_link(opened)
    # So far nothing is stored.
    assert links() == 0 and rows_and_totals() == before

    set_pressed(monkeypatch, page(), page().refund_id(window.LINK_ID))
    is_open, message, *rest = page().save_refund_window(
        1, None, link, str(shop["refund"]), "USD", asdict(LIST), TAB
    )
    saved = answer(tuple(rest))
    assert (is_open, message, links()) == (False, None, 1)
    assert saved["done"] == "Linked to its purchase."
    assert [row["description"] for row in saved["rows"]] == ["OTHER SHOP"]
    assert rows_and_totals() != before

    undone = answer(page().undo_in_the_list(1, saved["undo"], asdict(LIST), TAB))
    assert undone["done"] == "Undone." and len(undone["rows"]) == 2
    assert links() == 0 and rows_and_totals() == before


def test_a_refusal_keeps_the_window_open(shop: dict, monkeypatch) -> None:
    """Check: the row was linked in another window; the reason shows in this one."""
    click = {"rowId": str(shop["refund"]), "colId": "suggestion"}
    link = shown_link(page().open_refund_window(click))
    with open_connection() as connection:
        refund_links.link(connection, (shop["refund"], None), (shop["bought"], None))
    set_pressed(monkeypatch, page(), page().refund_id(window.LINK_ID))
    is_open, message, *rest = page().save_refund_window(
        1, None, link, str(shop["refund"]), "USD", asdict(LIST), TAB
    )
    assert is_open is True and text_of(message)
    assert all(one is page().dash.no_update for one in rest)
    # The list was old: the window does not open for a row that is linked.
    with pytest.raises(PreventUpdate):
        page().open_refund_window(click)


def test_nothing_happens_without_a_click(shop: dict, monkeypatch) -> None:
    """Check: another cell, freshly drawn buttons, and Link with nothing chosen."""
    for click in (None, {"rowId": "1", "colId": "arrow"}):
        with pytest.raises(PreventUpdate):
            page().open_refund_window(click)
    set_pressed(monkeypatch, page(), page().refund_id(window.LINK_ID))
    for clicks, link in ((None, "x"), (1, None)):
        with pytest.raises(PreventUpdate):
            page().save_refund_window(
                clicks, None, link, str(shop["refund"]), "USD", asdict(LIST), TAB
            )


def test_no_purchase_from_the_window(shop: dict, monkeypatch) -> None:
    """Check: in the list, and that Undo asks again."""
    set_pressed(monkeypatch, page(), page().refund_id(window.NO_PURCHASE_ID))
    _open, _message, *rest = page().save_refund_window(
        None, 1, None, str(shop["back"]), "USD", asdict(LIST), TAB
    )
    saved = answer(tuple(rest))
    assert saved["done"] == "No purchase: not asked again."
    assert [row["description"] for row in saved["rows"]] == ["EXAMPLE SHOES"]
    undone = answer(page().undo_in_the_list(1, saved["undo"], asdict(LIST), TAB))
    assert len(undone["rows"]) == 2


def test_the_card_links_only_through_the_window(shop: dict, monkeypatch) -> None:
    """Check: on a card, then Link, the next card, and Undo."""
    before = rows_and_totals()
    card = find(draw(CARDS), review_card.CARD_ID)
    set_pressed(monkeypatch, cards, by_type(card, review_card.PURCHASE_TYPE).id)
    opened = cards.open_refund_window([1])
    assert opened[0] is True and opened[10] == str(shop["back"])
    assert links() == 0

    link = shown_link(opened)
    set_pressed(monkeypatch, cards, cards.refund_id(window.LINK_ID))
    is_open, _message, after = cards.save_refund_window(
        1, None, link, str(shop["back"]), "USD", asdict(CARDS), TAB, ["2"]
    )
    assert (is_open, links()) == (False, 1)
    assert "EXAMPLE SHOES" in text_of(after) and "1 left" in text_of(after)
    assert "Linked to its purchase." in text_of(after)

    set_pressed(monkeypatch, cards, by_type(after, review_card.UNDO_TYPE).id)
    back = cards.undo_on_card([1], asdict(CARDS), TAB, ["2"])
    assert "OTHER SHOP" in text_of(back)
    assert links() == 0 and rows_and_totals() == before


def test_no_purchase_and_delay_on_a_card(shop: dict, monkeypatch) -> None:
    """Check: on Refunds, each with Undo."""
    before = rows_and_totals()
    card = find(draw(CARDS), review_card.CARD_ID)
    for kind, press, words in (
        (
            review_card.NO_PURCHASE_TYPE,
            cards.no_purchase_on_card,
            "No purchase: not asked again.",
        ),
        (review_card.DELAY_TYPE, cards.delay_card, "OTHER SHOP delayed."),
    ):
        set_pressed(monkeypatch, cards, by_type(card, kind).id)
        after = press([1], asdict(CARDS), TAB, ["2"])
        assert words in text_of(after)
        assert by_type(after, review_card.PURCHASE_TYPE).id["row"] == str(
            shop["refund"]
        )
        set_pressed(monkeypatch, cards, by_type(after, review_card.UNDO_TYPE).id)
        back = cards.undo_on_card([1], asdict(CARDS), TAB, ["2"])
        assert by_type(back, review_card.PURCHASE_TYPE).id["row"] == str(shop["back"])
    assert rows_and_totals() == before


def test_undo_never_removes_another_links(shop: dict) -> None:
    """Check: SQLite gives a deleted link's id to the next one."""
    refund, bought = (shop["refund"], None), (shop["bought"], None)
    with open_connection() as connection:
        shown = refund_links.preview_link(connection, refund, bought, "USD")
        link = window.link_value(str(shop["bought"]), shown)
        outcome = review_actions.link_refund(
            connection, str(shop["refund"]), link, "USD"
        )
        [old_id] = connection.execute("SELECT refund_link_id FROM refund_links")
        # Another tab removes the link and makes one of its own, at another moment.
        refund_links.unlink(connection, old_id[0])
        later = datetime.datetime(2030, 1, 1)
        new_id = refund_links.link(connection, refund, bought, later)
        assert new_id == old_id[0]
        answered = review_actions.undo(connection, TAB, outcome.undo_code)
        assert answered.is_refused and answered.text == refund_links.LINK_GONE_MESSAGE
    assert links() == 1


def test_undo_leaves_a_mark_that_another_tab_made(shop: dict) -> None:
    """Check: the second "No purchase" changes nothing, so it offers no Undo."""
    key = str(shop["refund"])
    with open_connection() as connection:
        assert review_actions.say_no_purchase(connection, key).undo_code
        assert review_actions.say_no_purchase(connection, key).undo_code is None
        assert review_actions.stop_offering(connection, "SHOP").undo_code
        assert review_actions.stop_offering(connection, "SHOP").undo_code is None
