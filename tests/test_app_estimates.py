"""Tests for the window "Estimated spending" and its words in the charts.

The sums are tested in `test_outside_estimates.py`. Here it is about the screen: every
figure that holds an estimate says so, the warnings, and saving. All data is invented.
"""

import dataclasses
import datetime
import sys
from types import SimpleNamespace

import dash
import household
import outside_money_household as outside
import pytest
from dash import dcc, html
from dash.exceptions import PreventUpdate
from test_app_who_carried_what import FORBIDDEN, figures, words_of
from test_visuals import parts_of

from app import theme
from app.components import carried_view, estimate_window
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.database import open_connection
from app.visuals import page as visuals_page
from app.visuals import who_carried_what, who_paid
from app.visuals.visual import PlaceSettings
from finance import brokerage_marks, carried, outside_estimates, queries, settings
from finance.brokerage_marks import Choice

WARNING = carried.WireWarning("p1", "p2", 300_000)
WORDS = (
    "Lower by $3,000.00 that Kira sent to an account outside the app."
    " What Lennox spent from it is not entered. "
)


def with_estimate(home: object, **changes: object) -> carried.Carried:
    """Helper: the example, with an estimate of the second person for everybody."""
    data = figures(home)
    first, second, *others = data.lines
    first = dataclasses.replace(first, costs_estimate_cents=140_000)
    second = dataclasses.replace(
        second, paid_estimate_cents=280_000, costs_estimate_cents=140_000
    )
    everybody = dataclasses.replace(data.costs[0], estimate_cents=280_000)
    return dataclasses.replace(
        data,
        lines=(first, second, *others),
        costs=(everybody, *data.costs[1:]),
        **changes,
    )


def lines_with_words(drawn: html.Div) -> list[tuple[str, bool]]:
    """Helper: the amount of each figure, and whether "estimate" stands with it."""
    found = []
    for one in parts_of(drawn, html.Div):
        if getattr(one, "className", None) == theme.CARRIED_LINE_CLASS:
            words = words_of(one)
            found.append((words[2], any("estimate" in text for text in words)))
    return found


# --- In the view -------------------------------------------------------------------


def test_every_figure_with_an_estimate_says_so() -> None:
    """Check: for each line by itself and for the sentence below."""
    data = with_estimate(household.TWO)
    drawn = carried_view.build(data, household.TWO)
    expected = [
        bool(getattr(line, field) if field else 0)
        for _words, _field, field in carried_view.FIGURES
        for line in data.lines
    ]
    assert [has_word for _amount, has_word in lines_with_words(drawn)] == expected
    assert expected == [False, True, True, True, False, False]
    text = " ".join(words_of(drawn))
    assert text.count("incl. $1,400 estimate") == 2
    assert "For everybody $21,000 (incl. $2,800 estimate) · for Kira $1,200" in text
    buttons = parts_of(drawn, html.Button)
    assert {one.id["show"] for one in buttons} == {estimate_window.SHOW_LIST}
    assert len({one.id["where"] for one in buttons}) == len(buttons) == 3


def test_gifts_have_a_column_only_when_there_are_any() -> None:
    """Check: gifts have a column only when there are any."""

    def headings(data: carried.Carried) -> list[str]:
        """Read the headings of the view."""
        drawn = carried_view.build(data, household.TWO)
        return [one.children for one in parts_of(drawn, html.H3)]

    data = figures(household.TWO)
    assert headings(data) == ["Paid", "Their costs", "Income"]
    first = dataclasses.replace(data.lines[0], gift_cents=250_000)
    given = dataclasses.replace(data, lines=(first, data.lines[1]))
    assert headings(given) == ["Paid", "Their costs", "Income", "Gifts"]


def test_the_warning_stands_in_the_row_under_its_person() -> None:
    """Check: only in the block Paid, with the link for the receiver."""
    outside_facts = carried.Outside(warnings=(WARNING,), has_wire=True)
    data = figures(household.TWO, outside=outside_facts)
    drawn = carried_view.build(data, household.TWO)
    (warning,) = [
        one
        for one in parts_of(drawn, html.Div)
        if getattr(one, "className", None) == theme.CARRIED_WARNINGS_CLASS
    ]
    assert words_of(warning) == ["!", WORDS, "Enter an estimate"]
    # Row 1 has the headings, 2 and 3 are of the first person, 4 and 5 of the second.
    assert warning.style == {"--row": 5, "--column": 2}
    (button,) = parts_of(warning, html.Button)
    assert button.id["show"] == "p2"
    assert carried_view.OUTSIDE_NOTE in words_of(drawn)


def test_the_other_notes_about_outside_money() -> None:
    """Check: no word of a bill or contest in any of them."""
    facts = carried.Outside(
        waiting=2,
        files_end=(carried.FilesEnd("Broker", datetime.date(2026, 2, 28)),),
        overlaps=(("Old bank", "Found again"),),
    )
    drawn = carried_view.build(figures(household.TWO, outside=facts), household.TWO)
    text = " ".join(words_of(drawn))
    assert "2 amounts may be transfers and do not count until then." in text
    assert "The files of Broker go to Feb 28, 2026. A later deposit" in text
    assert (
        "The estimate for Old bank and the account Found again may count the same"
        " spending." in text
    )
    assert carried_view.OUTSIDE_NOTE not in text
    assert FORBIDDEN.search(text) is None
    links = {one.href for one in parts_of(drawn, dcc.Link)}
    assert "/transfers" in links
    (one,) = carried_view.outside_notes(
        figures(household.TWO, outside=carried.Outside(waiting=1))
    )
    assert words_of(one)[0].startswith("1 amount may be a transfer and does not")


def test_who_paid_has_the_same_warning() -> None:
    """Check: "Combined" has none, because the sum of all is not lower."""
    data = queries.WhoPaid(
        "USD",
        ["2026-04"],
        ["p1", "p2"],
        {"p1": {"2026-04": 5}, "p2": {"2026-04": 5}},
        [],
        0,
        (WARNING,),
    )

    def words(view: str) -> list[str]:
        """Draw the chart with one of its two switches."""
        context = SimpleNamespace(controls={"view": view}, household=household.TWO)
        return words_of(who_paid.draw(data, context))

    assert WORDS in words(who_paid.VIEW_PERSON)
    assert WORDS not in words(who_paid.VIEW_COMBINED)


# --- The window --------------------------------------------------------------------


@pytest.fixture
def overview(data_page: object, monkeypatch: pytest.MonkeyPatch) -> object:
    """The module of Overview, on an invented household with a wire sent to p2."""
    with open_connection() as connection:
        rows = outside.build(connection)
        brokerage_marks.mark(
            connection, rows.wire, Choice(brokerage_marks.SENT, sent_to="p2")
        )
        settings.set_starting_day(
            connection, datetime.date(2026, 1, 1), datetime.date.today()
        )
    module = sys.modules[dash.page_registry["pages.dashboard"]["module"]]

    def press(**button: object) -> None:
        """Do as if a button with this id was pressed."""
        context = SimpleNamespace(triggered_id=button, triggered=[{"value": 1}])
        monkeypatch.setattr(dash, "ctx", context)

    module.press = press
    yield module
    del module.press


def stored() -> list[outside_estimates.Estimate]:
    """Helper: the estimates in the database."""
    with open_connection() as connection:
        return outside_estimates.list_estimates(connection)


KEYS = ["who-paid", "who-carried-what", "map", "who-paid"]
TURNS = [1, 1, 1, None]


def save(module: object, number: int | None = None, **changes: object) -> tuple:
    """Helper: press Save with good values, some of them changed."""
    typed = {
        "person_id": "p2",
        "account_name": "Old bank",
        "first_day": "2026-01-01",
        "last_day": "May 31, 2026",
        "amount": "2,800.00",
        "currency": "usd",
        "whom": "p1+p2",
    }
    return module.save_estimate(
        1, number, **(typed | changes), turns=TURNS, visual_keys=KEYS
    )


def fields_of(form: html.Div) -> dict:
    """Helper: each part of the form that has a plain id."""
    parts = [
        one for one in form._traverse() if isinstance(getattr(one, "id", None), str)
    ]
    return {one.id: one for one in parts}


def test_both_charts_share_one_window(overview) -> None:
    """Check: two would have the same ids. And it does not fade."""
    built = visuals_page.build(OVERVIEW_VISUALS)
    windows = [
        one
        for one in built.children
        if getattr(one, "id", None) == estimate_window.WINDOW_ID
    ]
    assert len(windows) == 1
    assert windows[0].fade is False


def test_entering_changing_and_removing(overview) -> None:
    """Check: from the warning to an empty list."""
    overview.press(type="estimate-open", show="p2", where="carried-p1")
    is_open, form, problem = overview.open_estimates([1])
    assert (is_open, problem) == (True, None)
    fields = fields_of(form)
    assert fields[estimate_window.PERSON_ID].value == "p2"
    assert fields[estimate_window.CURRENCY_ID].value == "USD"
    assert fields[estimate_window.FOR_ID].value == "p1+p2"
    assert "Remove" not in words_of(form)

    is_open, problem, turns = save(overview)
    assert (is_open, problem) == (False, None)
    # The two charts are drawn again, the map is not, and one was never drawn.
    assert turns == [2, 2, dash.no_update, dash.no_update]
    (one,) = stored()
    assert (one.amount_cents, one.currency) == (280_000, "USD")
    assert one.last_day == datetime.date(2026, 5, 31)

    overview.press(type="estimate-open", show="", where="paid_cents-p2")
    _is_open, listed, _problem = overview.open_estimates([1])
    words = words_of(listed)
    assert "Lennox, Old bank" in words
    assert "2,800.00 USD" in words
    overview.press(type="estimate-form", estimate=one.estimate_id)
    form = overview.show_estimate_form([1])
    fields = fields_of(form)
    assert fields[estimate_window.AMOUNT_ID].value == "2,800.00"
    assert fields[estimate_window.NUMBER_ID].data == one.estimate_id
    assert "Remove" in words_of(form)
    save(overview, one.estimate_id, amount="5")
    assert [each.amount_cents for each in stored()] == [500]

    overview.press(type="estimate-remove", estimate=one.estimate_id)
    left, problem, turns = overview.remove_estimate([1], TURNS, KEYS)
    assert estimate_window.NONE_LEFT_TEXT in words_of(left)
    assert (problem, turns[0]) == (None, 2)
    assert stored() == []


@pytest.mark.parametrize(
    "wrong, message",
    [
        ({"amount": ""}, outside_estimates.AMOUNT_MESSAGE),
        ({"amount": "-5"}, outside_estimates.AMOUNT_MESSAGE),
        ({"amount": "19,99"}, None),
        ({"first_day": "03/04/2026"}, "“03/04/2026” is not a date."),
        ({"last_day": ""}, outside_estimates.NO_DAYS_MESSAGE),
        ({"whom": None}, outside_estimates.NOBODY_MESSAGE),
        ({"currency": None}, outside_estimates.CURRENCY_MESSAGE),
    ],
)
def test_a_mistake_keeps_the_window_open(overview, wrong, message) -> None:
    """Check: the sentence is shown, nothing is stored and no chart is drawn."""
    is_open, problem, turns = save(overview, **wrong)
    assert is_open is True
    assert problem.children.startswith(message or "")
    assert set(turns) == {dash.no_update}
    assert stored() == []


def test_a_button_that_only_appeared_opens_nothing(overview, monkeypatch) -> None:
    """Check: drawing a chart must not open the window."""
    context = SimpleNamespace(triggered_id=None, triggered=[{"value": None}])
    monkeypatch.setattr(dash, "ctx", context)
    with pytest.raises(PreventUpdate):
        overview.open_estimates([None])


def test_the_list_says_when_only_a_part_counts(overview) -> None:
    """Check: an estimate that began before the starting day."""
    save(overview, first_day="2025-06-01")
    overview.press(type="estimate-open", show="", where="paid_cents-p2")
    _is_open, listed, _problem = overview.open_estimates([1])
    assert "Only the part since Jan 1, 2026 counts." in words_of(listed)


def test_the_charts_are_drawn_with_real_data(overview) -> None:
    """Check: from the database to the words, before and after an estimate."""

    def words(module: object) -> str:
        """Draw one of the two charts as Overview does."""
        kept = PlaceSettings.usual(module.VISUAL)
        drawn = visuals_page.draw_visual(module.VISUAL, "one", kept, "with_purchase")
        return " ".join(words_of(drawn))

    warning = "sent to an account outside the app"
    assert warning in words(who_paid)
    assert warning in words(who_carried_what)
    assert "estimate " not in words(who_paid).replace("an estimate", "")
    save(overview)
    assert warning not in words(who_paid)
    after = words(who_carried_what)
    assert warning not in after
    assert "incl. $2,800 estimate" in after
    assert carried_view.OUTSIDE_NOTE in after
