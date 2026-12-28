"""Tests for the People card on Settings, and for choosing a color.

A callback is an ordinary function, so the tests call it directly with what Dash would
pass; no browser is needed. All names are invented.
"""

import datetime
import sqlite3
import sys
from types import SimpleNamespace

import dash
import pytest
from household import of, start_people

from app import theme
from app.components import color_choice, people_card
from app.database import open_connection
from finance import people, places, records


@pytest.fixture
def page(data_page: object) -> object:
    """The Settings page module, on its own database with Kira (p1) and Lennox (p2)."""
    return sys.modules[dash.page_registry["pages.settings"]["module"]]


# --- Helpers ---------------------------------------------------------------------


def walk(component: object) -> list:
    """Helper: a component, or a list of them, and everything inside."""
    if isinstance(component, list | tuple):
        return [part for one in component for part in walk(one)]
    children = getattr(component, "children", None)
    return [component] if children is None else [component, *walk(children)]


def with_id(component: object, wanted: object) -> object | None:
    """Helper: the one part with this id, or None."""
    found = [part for part in walk(component) if getattr(part, "id", None) == wanted]
    assert len(found) < 2
    return found[0] if found else None


def words(component: object) -> str:
    """Helper: all text in a component, in order."""
    return " ".join(part for part in walk(component) if isinstance(part, str))


def alert(card: list, kind: str = theme.SUCCESS_COLOR) -> str:
    """Helper: the text of the card's one message, which must be of this kind."""
    [found] = [part for part in walk(card) if type(part).__name__ == "Alert"]
    assert found.color == kind
    return found.children


def press(
    page: object, monkeypatch: pytest.MonkeyPatch, action: str, person: str = ""
) -> list:
    """Helper: press a button of the list and give the new card."""
    context = SimpleNamespace(
        triggered_id=people_card.press_id(action, person), triggered=[{"value": 1}]
    )
    monkeypatch.setattr(dash, "ctx", context)
    return page.press_people_button([1])


def household() -> people.Household:
    """Helper: the people as they are stored."""
    with open_connection() as connection:
        return people.read_household(connection)


def change(function: object, *arguments: object) -> object:
    """Helper: call a function of `finance/`, as another window would."""
    with open_connection() as connection:
        return function(connection, *arguments)


def add_account(connection: sqlite3.Connection, owner: str, name: str) -> None:
    """Helper: an account of somebody."""
    records.add_account(connection, name, "Bank", owner, "USD")


def add_stay(connection: sqlite3.Connection, who: str) -> None:
    """Helper: a stay of somebody."""
    import datetime

    place = places.add_place(connection, f"Place of {who}", 10.0, 20.0)
    places.add_stay(connection, place, who, datetime.date(2026, 1, 1))


def save(
    page: object,
    person: str,
    name: str | None,
    color: str | None,
    before: str | None = None,
) -> tuple:
    """Helper: press Save in the form."""
    return page.save_person(1, None, person, name, color, before)


# --- Choosing a color ------------------------------------------------------------


def test_a_color_has_a_name_in_words_and_says_whose_it_is() -> None:
    """Check: a name with a "<" stays plain text."""
    options = [
        color_choice.ColorOption("a", "Green", "#7cc796", "<b>Ana</b>"),
        color_choice.ColorOption("b", "Pink", "#f4b3c5"),
    ]
    row = color_choice.build("some-id", "Color", options, "b")

    radio = with_id(row, "some-id")
    assert type(radio).__name__ == "RadioItems"
    assert radio.value == "b"
    first, second = radio.options
    assert first["value"] == "a"
    assert [part.children for part in first["label"][1:]] == ["Green", "<b>Ana</b>"]
    assert [part.children for part in second["label"][1:]] == ["Pink"]
    assert first["label"][0].style == {"backgroundColor": "#7cc796"}


def test_the_colors_for_people_are_offered_in_order(page: object) -> None:
    """Check: eight colors, never "moved out", each with whoever has it."""
    change(people.add_person, "Cem", "grey")
    change(people.add_person, "Dora", "grey")
    change(people.mark_moved_out, "p2")
    options = people_card.color_options(household())
    assert [one.name for one in options] == list(theme.FAMILY_LABELS.values())
    assert [one.used_by for one in options] == ["Kira", *[""] * 6, "Cem, Dora"]


# --- The list --------------------------------------------------------------------


def test_the_card_comes_first_and_lists_everybody(page: object) -> None:
    """Check: the first has no Up, the last no Down."""
    card = page.layout().children[1]
    people_part = with_id(card, people_card.CARD_ID)
    lines = [
        part
        for part in walk(people_part)
        if getattr(part, "className", None) == theme.PERSON_LINE_CLASS
    ]
    assert [words(line) for line in lines] == [
        "Kira Up Down Edit",
        "Lennox Up Down Edit",
    ]
    dots = [line.children[0].className for line in lines]
    assert dots == [theme.OWNER_DOT_CLASSES["green"], theme.OWNER_DOT_CLASSES["pink"]]
    off = {
        (button.id["action"], button.id["person"])
        for button in walk(people_part)
        if getattr(button, "disabled", False)
    }
    assert off == {("up", "p1"), ("down", "p2")}


def test_up_and_down_change_the_order(page, monkeypatch) -> None:
    """Check: up and down change the order."""
    press(page, monkeypatch, people_card.UP, "p2")
    assert household().person_ids == ("p2", "p1")
    press(page, monkeypatch, people_card.DOWN, "p2")
    assert household().person_ids == ("p1", "p2")


def test_somebody_who_is_gone_is_not_moved(page, monkeypatch) -> None:
    """Check: a button of an old window says so and changes nothing."""
    card = press(page, monkeypatch, people_card.UP, "p9")
    assert alert(card, theme.ERROR_COLOR) == people.UNKNOWN_PERSON_MESSAGE
    # Their form does not open either.
    card = press(page, monkeypatch, people_card.OPEN, "p9")
    assert with_id(card, people_card.NAME_ID) is None


def test_a_button_that_is_only_drawn_does_nothing(page, monkeypatch) -> None:
    """Check: Dash calls a callback also when its button appears."""
    context = SimpleNamespace(triggered_id=None, triggered=[{"value": None}])
    monkeypatch.setattr(dash, "ctx", context)
    nothing = (dash.no_update, dash.no_update)
    assert page.press_people_button([None]) is dash.no_update
    assert page.ask_before_removing([None], "p1") is dash.no_update
    assert page.save_person(None, None, "", "Cem", "lime", None) == nothing
    assert page.mark_moved_out(None, "p1", "Kira") == nothing
    assert page.remove_person(None, "p1") == nothing
    assert household().person_ids == ("p1", "p2")


# --- Adding ----------------------------------------------------------------------


def test_the_form_for_somebody_new_suggests_a_free_color(page, monkeypatch) -> None:
    """Check: cancel closes it."""
    card = press(page, monkeypatch, people_card.OPEN)
    assert with_id(card, people_card.NAME_ID).value == ""
    assert with_id(card, people_card.COLOR_ID).value == "indigo"
    assert with_id(card, people_card.MOVED_OUT_ID) is None
    card = press(page, monkeypatch, people_card.CLOSE)
    assert with_id(card, people_card.NAME_ID) is None


def test_the_page_says_first_who_gets_another_color(page: object) -> None:
    """Check: nothing is said for free colors and grey."""
    assert page.show_color_note("pink", "") == "Lennox gets indigo instead."
    assert page.show_color_note("pink", "p1") == "Lennox gets green instead."
    for color, person in (("lime", ""), ("grey", "p1"), ("green", "p1"), (None, "p1")):
        assert page.show_color_note(color, person) == ""


def test_adding_says_what_happened_and_what_is_still_shared(page: object) -> None:
    """Check: adding says what happened and what is still shared."""
    for name in ("One", "Two"):
        change(add_account, "p1+p2", name)
    change(add_account, "p1", "Three")
    change(add_stay, "p1+p2")
    card, problem = save(page, "", " Cem ", "pink")
    assert problem is None
    assert alert(card) == (
        "Cem was added. Lennox now has indigo. 2 accounts and 1 stay still belong to"
        " Kira and Lennox. If Cem owns an account too, change it on Accounts."
    )
    assert household().name_of("p3") == "Cem"
    assert with_id(card, people_card.NAME_ID) is None


def test_adding_says_less_when_nothing_is_shared(page: object) -> None:
    """Check: no sentence about nothing; one stay takes "belongs"."""
    card, _problem = save(page, "", "Cem", "lime")
    assert alert(card) == "Cem was added."
    change(add_stay, "p1+p2+p3")
    card, _problem = save(page, "", "Dora", "grey")
    assert alert(card) == (
        "Dora was added. 1 stay still belongs to Kira, Lennox and Cem."
    )


@pytest.mark.parametrize("name", [None, "  ", "kira", "x" * 61])
def test_a_refused_name_leaves_the_form_as_it_is(page: object, name) -> None:
    """Check: the problem is shown, and the card is not drawn again."""
    card, problem = save(page, "", name, "lime")
    assert card is dash.no_update
    assert problem.color == theme.ERROR_COLOR
    assert household().person_ids == ("p1", "p2")


def test_enter_in_the_name_box_saves_too(page: object) -> None:
    """Check: without the mouse."""
    page.save_person(None, 1, "", "Cem", "lime", "indigo")
    assert household().name_of("p3") == "Cem"


# --- Editing ---------------------------------------------------------------------


def test_the_form_of_a_person_holds_what_is_stored(page, monkeypatch) -> None:
    """Check: it opens under their own line."""
    card = press(page, monkeypatch, people_card.OPEN, "p1")
    assert with_id(card, people_card.NAME_ID).value == "Kira"
    assert with_id(card, people_card.COLOR_ID).value == "green"
    assert with_id(card, people_card.PERSON_ID).value == "p1"
    text = words(card)
    assert text.index("Edit Kira") < text.index("Lennox Up")


def test_a_name_and_a_color_are_saved(page: object) -> None:
    """Check: what the message says."""
    card, problem = save(page, "p1", "Ana", "pink", before="green")
    assert problem is None
    assert alert(card) == "Saved. Lennox now has green."
    found = household()
    assert found.name_of("p1") == "Ana"
    assert found.color_family_of("p1") == "pink"
    assert found.color_family_of("p2") == "green"


def test_a_color_nobody_touched_is_not_saved_again(page: object) -> None:
    """Check: another window changed the colors while the form was open."""
    change(people.choose_color, "p2", "green")
    card, _problem = save(page, "p1", "Ana", "green", before="green")
    assert alert(card) == "Saved."
    assert household().color_family_of("p1") == "pink"


# --- Moved out -------------------------------------------------------------------


def test_moved_out_is_marked_and_the_typed_name_stays(page, monkeypatch) -> None:
    """Check: that the name in the box is not stored by it."""
    card, problem = page.mark_moved_out(1, "p1", "Not saved yet")
    assert problem is None
    found = household()
    assert found.person_ids == ("p2", "p1")
    assert found.name_of("p1") == "Kira"
    assert with_id(card, people_card.NAME_ID).value == "Not saved yet"
    assert with_id(card, people_card.COLOR_ID).value is None
    assert with_id(card, people_card.MOVED_OUT_ID) is None
    text = words(card)
    assert "Kira moved out Up Down Edit" in text
    assert "Kira has moved out. Choose a color to undo this." in text
    grey = theme.OWNER_DOT_CLASSES[people.MOVED_OUT_FAMILY]
    assert grey in [getattr(part, "className", None) for part in walk(card)]


def test_a_name_alone_keeps_the_mark_and_a_color_undoes_it(page: object) -> None:
    """Check: a name alone keeps the mark and a color undoes it."""
    change(people.mark_moved_out, "p2")
    save(page, "p2", "Mira", None)
    assert household().has_moved_out("p2")
    save(page, "p2", "Mira", "grey")
    assert not household().has_moved_out("p2")


def test_only_the_mark_is_called_moved_out(page, monkeypatch) -> None:
    """Check: somebody who chose grey has the same dot shades, not the word."""
    change(people.choose_color, "p1", "grey")
    card = press(page, monkeypatch, people_card.CLOSE)
    assert people_card.MOVED_OUT_WORD not in words(card)


def test_the_last_one_is_offered_neither_button(page, monkeypatch) -> None:
    """Check: the last one is offered neither button."""
    change(people.mark_moved_out, "p2")
    card = press(page, monkeypatch, people_card.OPEN, "p1")
    assert with_id(card, people_card.MOVED_OUT_ID) is None
    assert with_id(card, people_card.ask_id(True)) is None
    assert (
        "Somebody has to be in the household, so Kira can neither be removed nor marked"
        " as moved out."
    ) in words(card)
    # A window that was open before still has the button: the save refuses it.
    refused, problem = page.mark_moved_out(1, "p1", "Kira")
    assert refused is dash.no_update
    assert problem.children == people.LAST_ONE_MESSAGE
    assert household().starting_ids == ("p1",)


# --- Removing --------------------------------------------------------------------


def test_remove_asks_first(page, monkeypatch) -> None:
    """Check: keep takes the question away."""
    change(people.add_person, "Cem", "lime")
    card = press(page, monkeypatch, people_card.OPEN, "p3")
    assert with_id(card, people_card.ask_id(True)).children == "Remove Cem"

    def answer(is_asking: bool) -> object:
        context = SimpleNamespace(
            triggered_id=people_card.ask_id(is_asking), triggered=[{"value": 1}]
        )
        monkeypatch.setattr(dash, "ctx", context)
        return page.ask_before_removing([1], "p3")

    question = answer(True)
    assert words(question) == (
        "Remove Cem? Nothing belongs to them. Costs that were for everybody are then"
        " for the others. Yes, remove Keep"
    )
    assert answer(False) is None
    assert "p3" in household().person_ids

    card, problem = page.remove_person(1, "p3")
    assert problem is None
    assert alert(card) == "Cem was removed."
    assert household().person_ids == ("p1", "p2")


def test_the_message_counts_the_costs_that_change(page: object) -> None:
    """Check: costs that arrived while Cem was there."""
    change(add_account, "p1", "Checking")

    def buy(connection: sqlite3.Connection) -> None:
        records.add_transaction(
            connection, 1, datetime.date(2026, 5, 4), -1001, "USD", "SAMPLE GROCER"
        )

    for times, sentence in (
        (1, "1 cost for everybody is now for the others."),
        (2, "2 costs for everybody are now for the others."),
    ):
        change(people.add_person, "Cem", "lime")
        for _purchase in range(times):
            change(buy)
        card, _problem = page.remove_person(1, "p3")
        assert alert(card) == f"Cem was removed. {sentence}"


def test_no_button_for_leaving_is_green(page, monkeypatch) -> None:
    """Check: only Save has the main color in the form."""
    change(people.add_person, "Cem", "lime")
    card = press(page, monkeypatch, people_card.OPEN, "p3")
    parts = [*walk(card), *walk(people_card.remove_question("Cem"))]
    buttons = [part for part in parts if type(part).__name__ == "Button"]
    # A `dbc.Button` without a color is the main one; an outlined one is white.
    green = [
        button.children
        for button in buttons
        if not getattr(button, "outline", False)
        and getattr(button, "color", None) != theme.TEXT_BUTTON_COLOR
    ]
    assert green == ["Save", "Add a person"]


def test_somebody_with_something_is_not_offered_remove(page, monkeypatch) -> None:
    """Check: the whole sentence."""
    change(people.add_person, "Cem", "lime")
    change(add_account, "p3", "One")
    change(add_account, "p1+p2+p3", "Two")
    change(add_stay, "p3")
    card = press(page, monkeypatch, people_card.OPEN, "p3")
    assert with_id(card, people_card.ask_id(True)) is None
    assert with_id(card, people_card.MOVED_OUT_ID) is not None
    assert (
        "2 accounts and 1 stay belong to Cem, alone or with others, so Cem cannot be"
        " removed."
    ) in words(card)


def test_an_account_from_another_window_stops_the_removal(page: object) -> None:
    """Check: the edge case with two windows. Nothing is half done."""
    change(people.add_person, "Cem", "lime")
    change(add_account, "p3", "One")
    before = household()
    card, problem = page.remove_person(1, "p3")
    assert card is dash.no_update
    assert problem.children == people.STILL_NEEDED_MESSAGE
    assert household() == before


def test_a_busy_database_is_a_message_not_a_crash(page, monkeypatch) -> None:
    """Check: a sync that runs at the same time."""

    def busy(*_arguments: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(people, "add_person", busy)
    card, problem = save(page, "", "Cem", "lime")
    assert card is dash.no_update
    assert problem.color == theme.ERROR_COLOR


# --- One person -------------------------------------------------------------------


def test_one_person_has_no_order(page: object) -> None:
    """Check: no Up and Down, and what a second person brings."""
    change(start_people, ("p1",))
    card = page._people_parts
    with open_connection() as connection:
        text = words(card(connection))
    assert people_card.HELP_ALONE in text
    assert "Edit" in text
    assert "Up" not in text.split()
    assert "Down" not in text.split()


@pytest.mark.parametrize("name", [people.STARTING_NAME, "Kira"])
def test_the_form_for_a_second_person_asks_for_the_first_name(name: str) -> None:
    """Check: only while the first person has the starting name."""
    form = words(people_card.add_form(of(name)))
    assert ("You are still called" in form) == (name == people.STARTING_NAME)
