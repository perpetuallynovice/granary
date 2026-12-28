"""Tests for "File the other 4 the same way?" on a card (invented data only).

Which rows are offered is tested in `test_same_shop.py`. Here it is about the question,
the window, and that nothing is filed before its rows were listed and "File" pressed.
"""

import datetime
from dataclasses import asdict

import pytest
from conftest import seed_test_categories
from dash.exceptions import PreventUpdate
from test_app_review import TAB, draw, find, text_of
from test_app_review_card import by_type, set_pressed

from app.components import review_card, review_session, same_shop_callbacks
from app.components import review_card_callbacks as callbacks
from app.components import same_shop_window as window
from app.components.review_view import ReviewView
from app.database import open_connection
from finance import records, same_shop

CARDS = ReviewView(is_cards=True)
VIEW = asdict(CARDS)
BAKERY = "BACKHAUS HAFEN"


@pytest.fixture
def bakery(data_page: object) -> list[int]:
    """Five waiting rows of one bakery, newest first, which was filed by hand once."""
    review_session._tabs.clear()
    with open_connection() as connection:
        seed_test_categories(connection)
        account = records.add_account(connection, "Card", "Test Bank", "p2", "EUR")
        before = datetime.date(2026, 11, 1)
        filed = records.add_transaction(
            connection, account, before, -400, "EUR", f"{BAKERY} 01"
        )
        records.set_override(connection, filed, category="dining")
        return [
            records.add_transaction(
                connection,
                account,
                datetime.date(2026, 12, 20 - number),
                -510 - number,
                "EUR",
                f"{BAKERY} 1{number}",
            )
            for number in range(5)
        ]


def rows_now() -> list[dict]:
    """Helper: every row of the view."""
    with open_connection() as connection:
        found = connection.execute("SELECT * FROM v_effective_transactions")
        return [dict(row) for row in found]


def file_one(monkeypatch: pytest.MonkeyPatch) -> list:
    """Helper: pick "dining" on the first card; gives the next card."""
    pick = by_type(draw(CARDS), review_card.PICK_TYPE)
    set_pressed(monkeypatch, pick.id, "dining")
    return callbacks.choose_on_card([0], ["dining"], VIEW, TAB, ["5"])


def open_window(card: list) -> dict:
    """Helper: press the question; gives what the window shows. Needs `set_pressed`."""
    names = "is_open title options ticked category shop stop message".split()
    values = same_shop_callbacks.open_window([1], TAB)
    return dict(zip(names, values, strict=True))


def test_the_words() -> None:
    """Check: also for one row."""
    assert window.ask_text(4) == "File the other 4 the same way?"
    assert window.ask_text(1) == "File the other one the same way?"
    assert window.title_text("Eating Out") == "File these as Eating Out"
    assert same_shop_callbacks.show_ticked_count(["1", "2"]) == ("File 2 rows", False)
    assert same_shop_callbacks.show_ticked_count(["1"]) == ("File 1 row", False)
    assert same_shop_callbacks.show_ticked_count(None) == ("File 0 rows", True)
    assert not window.can_offer_the_rest(None)


def test_nothing_is_filed_before_the_rows_were_listed(bakery, monkeypatch) -> None:
    """Check: nothing is filed before the rows were listed."""
    card = file_one(monkeypatch)
    text = text_of(card)
    assert f"{BAKERY} 10 saved as dining. Undo · File the other 4 the same way?" in text
    after_one = rows_now()

    set_pressed(monkeypatch, by_type(card, window.ASK_TYPE).id)
    shown = open_window(card)
    assert shown["is_open"] and shown["title"] == "File these as dining"
    assert shown["ticked"] == [str(row) for row in bakery[1:]]
    assert text_of(shown["options"][0]["label"]) == (
        f"{BAKERY} 11 2026-12-19 -5.11 EUR"
    )
    assert shown["stop"] == f"Don't ask again for {BAKERY}"
    assert rows_now() == after_one
    # The window without a click, without a tick, or without a category files nothing.
    for clicks, ticked, category in ((None, ["1"], "x"), (1, [], "x"), (1, ["1"], "")):
        with pytest.raises(PreventUpdate):
            same_shop_callbacks.file_ticked(clicks, ticked, category, VIEW, TAB, ["5"])
    assert rows_now() == after_one


def test_file_three_of_four_with_one_undo(bakery, monkeypatch) -> None:
    """Check: file three of four with one undo."""
    file_one(monkeypatch)
    after_one = rows_now()
    keys = [str(row) for row in bakery[2:]]
    is_open, message, card = same_shop_callbacks.file_ticked(
        1, keys, "dining", VIEW, TAB, ["5"]
    )
    assert (is_open, message) == (False, None)
    assert "Filed 3 rows as dining." in text_of(card) and "1 left" in text_of(card)
    changed = [row for row in rows_now() if row not in after_one]
    assert [row["transaction_id"] for row in changed] == bakery[2:]

    set_pressed(monkeypatch, by_type(card, review_card.UNDO_TYPE).id)
    callbacks.undo_on_card([1], VIEW, TAB, ["5"])
    assert rows_now() == after_one


def test_a_refusal_stays_in_the_window(bakery, monkeypatch) -> None:
    """Check: the category was deleted meanwhile; nothing is filed."""
    before = rows_now()
    is_open, message, card = same_shop_callbacks.file_ticked(
        1, [str(bakery[0])], "gone meanwhile", VIEW, TAB, ["5"]
    )
    assert is_open is True and "gone meanwhile" in text_of(message)
    assert card is same_shop_callbacks.dash.no_update
    assert rows_now() == before


def test_not_now(bakery, monkeypatch) -> None:
    """Check: the question goes, and stays away in this tab only."""
    file_one(monkeypatch)
    holder = {"type": window.ASK_HOLDER_TYPE, "index": 0}
    assert same_shop_callbacks.not_now(1, BAKERY, TAB, [holder]) == (False, [None])
    assert "the same way?" not in text_of(file_one(monkeypatch))
    with open_connection() as connection:
        assert same_shop.list_not_offered(connection) == []
    with pytest.raises(PreventUpdate):
        same_shop_callbacks.not_now(None, BAKERY, TAB, [])


def test_dont_ask_again_and_undo(bakery, monkeypatch) -> None:
    """Check: stored, and Undo takes it back."""
    file_one(monkeypatch)
    is_open, _message, card = same_shop_callbacks.dont_ask_again(
        1, BAKERY, VIEW, TAB, ["5"]
    )
    assert not is_open and f"Not asking for {BAKERY} again." in text_of(card)
    assert "the same way?" not in text_of(file_one(monkeypatch))

    set_pressed(monkeypatch, by_type(card, review_card.UNDO_TYPE).id)
    callbacks.undo_on_card([1], VIEW, TAB, ["5"])
    with open_connection() as connection:
        assert same_shop.list_not_offered(connection) == []
    assert "File the other 2 the same way?" in text_of(file_one(monkeypatch))


def test_the_rows_were_decided_before_the_window_opened(bakery, monkeypatch) -> None:
    """Check: the window says so, and "File" is off because nothing is ticked."""
    card = file_one(monkeypatch)
    with open_connection() as connection:
        for row in bakery[1:]:
            records.set_override(connection, row, category="dining")
    set_pressed(monkeypatch, by_type(card, window.ASK_TYPE).id)
    shown = open_window(card)
    assert (shown["ticked"], shown["category"]) == ([], None)
    assert same_shop_callbacks.NOTHING_WAITS_MESSAGE in text_of(shown["message"])


def test_the_window_is_on_the_page(bakery) -> None:
    """Check: it is beside the card, so a new card does not close it."""
    body = draw(CARDS)
    assert find(body, window.WINDOW_ID) is not None
    assert find(find(body, review_card.CARD_ID), window.WINDOW_ID) is None
