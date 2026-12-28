"""Tests for Review Mode, one card at a time (invented data only; no browser).

A test calls the callbacks with what the browser would send. `press` stands in for the
browser: it says which button was pressed, by the ID the card really gave it.
"""

import datetime
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from dash.exceptions import PreventUpdate
from test_app_review import (
    CLAUDE_ROW,
    TAB,
    category_of,
    draw,
    find,
    household,  # noqa: F401  (a fixture: pytest finds it by its name)
    text_of,
)

from app import theme
from app.components import category_window, review_card, review_view
from app.components import review_card_callbacks as callbacks
from app.components.review_actions import Outcome
from app.components.review_view import ReviewView
from app.database import open_connection
from finance import settings, shortcuts
from finance.review_queue import Suggestion

TODAY = datetime.date(2026, 12, 23)
CARDS = ReviewView(is_cards=True)
VIEW = asdict(CARDS)


def controls(component: object) -> list[object]:
    """Helper: every part of a card that has an ID (what can be pressed or chosen)."""
    if isinstance(component, list | tuple):
        return [one for child in component for one in controls(child)]
    own = [component] if isinstance(getattr(component, "id", None), dict) else []
    children = getattr(component, "children", None)
    return own if children is None else own + controls(children)


def by_type(component: object, kind: str) -> object:
    """Helper: the one control of a type, or None."""
    found = [one for one in controls(component) if one.id["type"] == kind]
    assert len(found) <= 1
    return found[0] if found else None


def a_card(**changes: object) -> object:
    """Helper: the card of the usual row, with some of its values changed."""
    return review_card.card(
        replace(CLAUDE_ROW, **changes), ["Groceries", "Gifts"], TODAY
    )


def set_pressed(
    monkeypatch: pytest.MonkeyPatch, button_id: object, value: object = 1
) -> None:
    """Helper: say which button Dash reports as pressed."""
    pressed = SimpleNamespace(triggered_id=button_id, triggered=[{"value": value}])
    monkeypatch.setattr(callbacks, "ctx", pressed)


def first_card() -> object:
    """Helper: Review Mode as it opens."""
    return draw(CARDS)


# --- What is on a card -------------------------------------------------------------


def test_a_card_with_a_suggestion() -> None:
    """Check: every word in its order."""
    assert text_of(a_card()) == (
        "Wed, Dec 16 · L Town Giro · Lisbon KUESTENMARKT 4471 -38.20 EUR "
        "Claude suggests Groceries "
        "Probably a supermarket. Same shop as two rows filed as Groceries. "
        "Delay + add another"
    )
    pick = by_type(a_card(), review_card.PICK_TYPE)
    assert pick.placeholder == "Pick another category"
    assert pick.options == ["Groceries", "Gifts"]


def test_the_green_button_carries_what_is_written_on_it() -> None:
    """Check: the row and the category are in the button itself."""
    button = by_type(a_card(), review_card.ACCEPT_TYPE)
    assert (button.id["row"], button.id["category"]) == ("7", "Groceries")


def test_a_card_without_a_suggestion() -> None:
    """Check: no green button, and the text says so."""
    card = a_card(suggestion=None, claude_note=None, how_decided=None, claude_clue=None)
    assert by_type(card, review_card.ACCEPT_TYPE) is None
    assert "Claude has no suggestion for this one." in text_of(card)
    assert not review_card.can_accept_card(replace(CLAUDE_ROW, suggestion=None))


@pytest.mark.parametrize(
    ("source", "label"),
    [
        ("claude", "Claude suggests"),
        ("rule", "Your rule suggests"),
        ("monthly", "Monthly charge"),
    ],
)
def test_the_button_names_where_the_suggestion_comes_from(
    source: str, label: str
) -> None:
    """Check: the small words on the green button."""
    card = a_card(suggestion=Suggestion("Gifts", source))
    assert text_of(by_type(card, review_card.ACCEPT_TYPE)).strip() == f"{label} Gifts"


def test_what_claude_decided_is_tinted() -> None:
    """Check: another word and another color."""
    own = a_card(is_own_decision=True, reason=None)
    assert "Claude decided" in text_of(own)
    assert theme.REVIEW_CARD_OWN_CLASS in own.className
    assert theme.REVIEW_CARD_OWN_CLASS not in a_card().className


def test_a_rules_extras_are_counted_on_the_button() -> None:
    """Check: "+1" only beside the category the extras belong to."""
    ruled = {"category": "Gifts", "extra_categories": ("Fun",)}
    card = a_card(suggestion=Suggestion("Gifts", "rule"), **ruled)
    button = by_type(card, review_card.ACCEPT_TYPE)
    assert (text_of(button).split()[-1], button.title) == ("+1", "Also: Fun")
    card = a_card(suggestion=Suggestion("Other", "claude"), **ruled)
    assert "+1" not in text_of(card)


def test_the_facts_name_the_year_and_the_piece() -> None:
    """Check: another year, no location, and a piece of a receipt."""
    piece = replace(
        CLAUDE_ROW,
        row=(9, 3),
        piece_number=1,
        piece_count=2,
        txn_date="2025-12-16",
        place_name=None,
    )
    assert review_card.facts_text(piece, TODAY) == (
        "Tue, Dec 16, 2025 · L Town Giro · piece 1 of 2"
    )


def test_the_count() -> None:
    """Check: the count."""
    delayed = replace(CLAUDE_ROW, is_delayed=True)
    assert review_card.count_text([CLAUDE_ROW] * 8) == "8 left"
    assert review_card.count_text([CLAUDE_ROW, delayed]) == "2 left"
    assert review_card.count_text([delayed] * 3) == "3 left, all delayed"
    assert review_card.count_text([]) == ""


def test_a_card_has_exactly_these_controls() -> None:
    """Check: four controls and nothing more."""
    kinds = [one.id["type"] for one in controls(a_card())]
    assert kinds == [
        review_card.ACCEPT_TYPE,
        review_card.PICK_TYPE,
        review_card.DELAY_TYPE,
        review_card.ADD_TYPE,
    ]


# --- Deciding -------------------------------------------------------------------------


def test_accept_and_undo(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: the next card comes, and Undo brings this one back."""
    page = first_card()
    assert "ODD CAFE" in text_of(page) and "3 left" in text_of(page)
    button = by_type(page, review_card.ACCEPT_TYPE)

    set_pressed(monkeypatch, button.id)
    after = callbacks.choose_on_card([1], [None], VIEW, TAB, ["3"])
    assert category_of(household["ODD CAFE"]) == ("dining", "hand")
    assert "HARBOUR SHOP" in text_of(after) and "2 left" in text_of(after)
    assert "ODD CAFE saved as dining." in text_of(after)
    bar = by_type(after, review_card.PROGRESS_TYPE)
    assert (bar.value, bar.max) == ("1", "3")

    set_pressed(monkeypatch, by_type(after, review_card.UNDO_TYPE).id)
    back = callbacks.undo_on_card([1], VIEW, TAB, ["3"])
    assert "ODD CAFE" in text_of(back) and "Undone." in text_of(back)
    assert by_type(back, review_card.UNDO_TYPE) is None
    assert category_of(household["ODD CAFE"])[0] == "uncategorized"


def test_pick_another_category(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: the picked category is saved, not the suggested one."""
    pick = by_type(first_card(), review_card.PICK_TYPE)
    set_pressed(monkeypatch, pick.id, "misc")
    after = callbacks.choose_on_card([0], ["misc"], VIEW, TAB, ["3"])
    assert category_of(household["ODD CAFE"]) == ("misc", "hand")
    assert "ODD CAFE saved as misc." in text_of(after)


def test_a_refusal_keeps_the_card(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: the same card with the reason, and nothing saved."""
    button = {"type": review_card.ACCEPT_TYPE, "category": "gone meanwhile"}
    button["row"] = str(household["HARBOUR SHOP"])
    set_pressed(monkeypatch, button)
    after = callbacks.choose_on_card([1], [None], VIEW, TAB, ["3"])
    assert "HARBOUR SHOP" in text_of(after) and "gone meanwhile" in text_of(after)
    assert category_of(household["HARBOUR SHOP"])[1] == "rule"


def test_a_refusal_keeps_the_undo_before(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: the choice before a refused one can still be taken back."""
    set_pressed(monkeypatch, by_type(first_card(), review_card.ACCEPT_TYPE).id)
    callbacks.choose_on_card([1], [None], VIEW, TAB, ["3"])
    button = {"type": review_card.ACCEPT_TYPE, "category": "gone meanwhile"}
    button["row"] = str(household["HARBOUR SHOP"])
    set_pressed(monkeypatch, button)
    refused = callbacks.choose_on_card([1], [None], VIEW, TAB, ["3"])
    assert "ODD CAFE saved as dining." in text_of(refused)
    set_pressed(monkeypatch, by_type(refused, review_card.UNDO_TYPE).id)
    callbacks.undo_on_card([1], VIEW, TAB, ["3"])
    assert category_of(household["ODD CAFE"])[0] == "uncategorized"


def test_a_click_means_the_row_that_was_shown(
    household: dict,  # noqa: F811
    monkeypatch,
) -> None:
    """Check: an old card decides its own row once, and never the next one."""
    button = by_type(first_card(), review_card.ACCEPT_TYPE)
    set_pressed(monkeypatch, button.id)
    callbacks.choose_on_card([1], [None], VIEW, TAB, ["3"])
    again = callbacks.choose_on_card([2], [None], VIEW, TAB, ["3"])
    assert "1 was decided meanwhile and stays." in text_of(again)
    assert "2 left" in text_of(again)


def test_new_buttons_alone_do_nothing(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: Dash also calls when a card is drawn, with a count of 0 or no value."""
    for value in (0, None):
        set_pressed(monkeypatch, {"type": review_card.ACCEPT_TYPE}, value)
        with pytest.raises(PreventUpdate):
            callbacks.choose_on_card([0], [None], VIEW, TAB, ["3"])
        with pytest.raises(PreventUpdate):
            callbacks.undo_on_card([0], VIEW, TAB, ["3"])


def test_delay_and_undo(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: the row goes last, the list says so, and Undo puts it back."""
    set_pressed(monkeypatch, by_type(first_card(), review_card.DELAY_TYPE).id)
    after = callbacks.delay_card([1], VIEW, TAB, ["3"])
    assert "HARBOUR SHOP" in text_of(after)
    assert "3 left ODD CAFE" not in text_of(after)
    assert "ODD CAFE delayed." in text_of(after) and "3 left" in text_of(after)
    rows = find(draw(), review_view.GRID_ID).rowData
    assert [(row["description"], row["delayed_mark"]) for row in rows] == [
        ("HARBOUR SHOP", ""),
        ("NOBODY KNOWS", ""),
        ("ODD CAFE", "delayed"),
    ]
    # Another tab knows nothing of it.
    assert "ODD CAFE" in text_of(draw(CARDS, "another tab"))

    set_pressed(monkeypatch, by_type(after, review_card.UNDO_TYPE).id)
    back = callbacks.undo_on_card([1], VIEW, TAB, ["3"])
    assert "Undone." in text_of(back) and "ODD CAFE" in text_of(back)
    assert not find(draw(), review_view.GRID_ID).rowData[0]["delayed_mark"]


def test_delayed_rows_come_round_again(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: when only delayed rows are left the first of them returns."""
    page = first_card()
    for _ in range(3):
        set_pressed(monkeypatch, by_type(page, review_card.DELAY_TYPE).id)
        page = callbacks.delay_card([1], VIEW, TAB, ["3"])
    assert "3 left, all delayed" in text_of(page)
    assert by_type(page, review_card.DELAY_TYPE).id["row"] == str(household["ODD CAFE"])


def test_all_done(connection) -> None:
    """Check: all done."""
    content = review_card.card_content(connection, CARDS, [], Outcome(""), 3)
    assert "All done" in text_of(content) and "0 left" not in text_of(content)
    assert [one.id["type"] for one in controls(content)] == [review_card.PROGRESS_TYPE]
    bar = by_type(content, review_card.PROGRESS_TYPE)
    assert (bar.value, bar.max) == ("3", "3")


# --- "+ add another" ----------------------------------------------------------------


def test_add_another_starts_with_the_suggestion(
    household: dict,  # noqa: F811
    monkeypatch,
) -> None:
    """Check: the window, a refusal in it, Save, and one Undo for both."""
    page = first_card()
    set_pressed(monkeypatch, by_type(page, review_card.ADD_TYPE).id)
    accept_ids = [by_type(page, review_card.ACCEPT_TYPE).id]
    is_open, content, row_key = callbacks.open_category_window([1], accept_ids)
    main = find(content, "review-cards-categories-main")
    assert (is_open, main.value) == (True, "dining")
    assert row_key == str(household["ODD CAFE"])

    set_pressed(monkeypatch, "review-cards-categories-save")
    refused = callbacks.save_category_window(
        1, None, row_key, None, ["gifts"], VIEW, TAB, ["3"]
    )
    assert refused[0] is True

    is_open, _message, after = callbacks.save_category_window(
        1, None, row_key, "dining", ["gifts"], VIEW, TAB, ["3"]
    )
    assert not is_open and "HARBOUR SHOP" in text_of(after)
    assert category_of(household["ODD CAFE"]) == ("dining", "hand")

    set_pressed(monkeypatch, by_type(after, review_card.UNDO_TYPE).id)
    back = callbacks.undo_on_card([1], VIEW, TAB, ["3"])
    assert "ODD CAFE" in text_of(back)
    assert category_of(household["ODD CAFE"])[0] == "uncategorized"


def test_the_window_without_a_click(household: dict) -> None:  # noqa: F811
    """Check: freshly drawn buttons save nothing."""
    arguments = (str(household["ODD CAFE"]), "misc", [], VIEW, TAB, ["3"])
    with pytest.raises(PreventUpdate):
        callbacks.save_category_window(None, None, *arguments)
    with pytest.raises(PreventUpdate):
        callbacks.cancel_category_window(None)
    assert callbacks.cancel_category_window(1) is False
    assert category_window.REVIEW_CARDS != category_window.REVIEW


# --- Shortcuts ------------------------------------------------------------------


def carried(component: object) -> dict[str, tuple]:
    """Helper: control type -> the key it carries and its hover text."""
    found = {}
    for one in controls(component):
        facts = one.to_plotly_json()["props"]
        found[one.id["type"]] = (facts.get("data-shortcut"), facts.get("title"))
    return found


def test_the_buttons_carry_the_current_key(household: dict, monkeypatch) -> None:  # noqa: F811
    """Check: the usual keys, a changed one, and none when off."""
    set_pressed(monkeypatch, by_type(first_card(), review_card.DELAY_TYPE).id)
    page = callbacks.delay_card([1], VIEW, TAB, ["3"])
    assert carried(page)[review_card.ACCEPT_TYPE] == ("Enter", "Shortcut: Enter")
    assert carried(page)[review_card.DELAY_TYPE] == ("ArrowRight", "Shortcut: →")
    assert carried(page)[review_card.UNDO_TYPE] == ("u", "Shortcut: U")
    assert carried(page)[review_card.PICK_TYPE] == (None, None)
    # Nothing else on the card names a key.
    assert "Shortcut" not in text_of(page) and "Enter" not in text_of(page)

    with open_connection() as connection:
        shortcuts.change_key(connection, shortcuts.DELAY, " ")
    assert carried(first_card())[review_card.DELAY_TYPE] == (" ", "Shortcut: Space")
    with open_connection() as connection:
        settings.set_shortcuts_on(connection, False)
    assert set(carried(first_card()).values()) == {(None, None)}


def test_the_extras_come_before_the_key() -> None:
    """Check: "+1" and the shortcut share one hover text."""
    keys = {shortcuts.ACCEPT: {"data-shortcut": "Enter", "title": "Shortcut: Enter"}}
    row = replace(
        CLAUDE_ROW,
        suggestion=Suggestion("Gifts", "rule"),
        category="Gifts",
        extra_categories=("Fun",),
    )
    card = review_card.card(row, ["Gifts"], TODAY, keys)
    button = by_type(card, review_card.ACCEPT_TYPE)
    assert button.title == "Also: Fun · Shortcut: Enter"


# --- The order of the cards ---------------------------------------------------------

OLDEST = asdict(replace(CARDS, oldest_first=True))


def order_link(component: object) -> object:
    """Helper: the link that turns the order, or None."""
    return by_type(component, review_card.ORDER_TYPE)


def turn(monkeypatch, page_now: object, view: dict) -> tuple:
    """Helper: press the order link; give what changes and the new view."""
    set_pressed(monkeypatch, order_link(page_now).id)
    patch, new_view = callbacks.turn_order([1], view, TAB, ["3"])
    changes = patch.to_plotly_json()["operations"]
    return {one["location"][0]: one["params"]["value"] for one in changes}, new_view


def test_the_link_names_the_order_a_click_gives(household: dict) -> None:  # noqa: F811
    """Check: newest first is the usual order."""
    page_now = first_card()
    assert text_of(order_link(page_now)) == "Oldest first"
    assert "ODD CAFE" in text_of(page_now)
    turned = draw(replace(CARDS, oldest_first=True))
    assert text_of(order_link(turned)) == "Newest first"
    assert "NOBODY KNOWS" in text_of(turned)


def test_no_link_for_one_card_or_none(connection) -> None:
    """Check: there is no order to turn."""
    for rows in ([], [CLAUDE_ROW]):
        content = review_card.card_content(connection, CARDS, rows, Outcome(""), 3)
        assert order_link(content) is None
    content = review_card.card_content(
        connection, CARDS, [CLAUDE_ROW] * 2, Outcome(""), 3
    )
    assert order_link(content) is not None


def test_turning_changes_the_card_and_nothing_below_it(
    household: dict,  # noqa: F811
    monkeypatch,
) -> None:
    """Check: the message with its Undo is not sent again, so it stays."""
    changed, new_view = turn(monkeypatch, first_card(), VIEW)

    assert new_view == OLDEST
    assert sorted(changed) == [0, 1, 2]
    assert "NOBODY KNOWS" in str(changed[2])
    again, back = turn(monkeypatch, draw(replace(CARDS, oldest_first=True)), OLDEST)
    assert back == VIEW and "ODD CAFE" in str(again[2])


def test_turning_keeps_delayed_cards_and_the_next_card_keeps_the_order(
    household: dict,  # noqa: F811
    monkeypatch,
) -> None:
    """Check: delay, turn, decide: the delayed row is still last."""
    set_pressed(monkeypatch, by_type(first_card(), review_card.DELAY_TYPE).id)
    after = callbacks.delay_card([1], VIEW, TAB, ["3"])
    changed, _view = turn(monkeypatch, after, VIEW)
    assert "NOBODY KNOWS" in str(changed[2])

    button = {"type": review_card.DELAY_TYPE}
    button["row"] = str(household["NOBODY KNOWS"])
    set_pressed(monkeypatch, button)
    following = callbacks.delay_card([1], OLDEST, TAB, ["3"])

    assert by_type(following, review_card.DELAY_TYPE).id["row"] == str(
        household["HARBOUR SHOP"]
    )
    assert text_of(order_link(following)) == "Newest first"


def test_the_list_ignores_the_order(household: dict) -> None:  # noqa: F811
    """Check: the list has its own column sorting."""
    turned = find(draw(ReviewView(oldest_first=True)), review_view.GRID_ID).rowData
    usual = find(draw(), review_view.GRID_ID).rowData
    assert [row["description"] for row in turned] == [
        row["description"] for row in usual
    ]
