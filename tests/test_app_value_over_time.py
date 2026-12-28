"""Tests for the visual "Value over time". All data is invented."""

import datetime
import sqlite3

import pytest
from drawn_visual import TODAY, YEAR, draw, figure_in, fix_today, words_in
from investment_stand_in import add_brokerage, save_day, type_value

from app import theme
from app.figures import value_over_time as figure_module
from app.visuals import value_over_time as module
from finance import date_choices
from finance.investment_figures import ValuePoint


@pytest.fixture(autouse=True)
def today(dash_app: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test's today is Dec 25, 2026."""
    fix_today(monkeypatch, module)


@pytest.fixture
def typed_and_saved(connection: sqlite3.Connection) -> int:
    """Two typed values, then three days of syncs, a gap, and one more day."""
    account_id = add_brokerage(connection)
    type_value(connection, account_id, "2026-04-30", 700_000)
    type_value(connection, account_id, "2026-08-31", 800_000)
    for day in ("2026-12-01", "2026-12-02", "2026-12-09", "2026-12-20"):
        save_day(connection, account_id, day, 960_000)
    return account_id


def hover_words(figure: object) -> list[str]:
    """Everything pointing at the figure can say."""
    return [text for trace in figure.data for text in trace.hovertext or ()]


def test_the_words_of_values_and_gaps(
    connection: sqlite3.Connection, typed_and_saved: int
) -> None:
    """A value has its amount; the dotted line never has one."""
    drawn = draw(module.VISUAL, connection)
    words = hover_words(figure_in(drawn))

    assert "K Brokerage, Dec 20, 2026: $9,600.00" in words
    assert "K Brokerage, Apr 30, 2026: $7,000.00 (typed)" in words
    gaps = {text for text in words if text.startswith("Not known")}
    assert gaps == {
        "Not known between Apr 30 and Aug 31",
        "Not known between Aug 31 and Dec 1",
        "Not known between Dec 9 and Dec 20",
    }
    assert "K Brokerage $9,600" in words_in(drawn)
    assert f"{module.TYPED_WORDS} Saved every day since Dec 1, 2026." in words_in(drawn)


def test_solid_and_dotted_stretches(
    connection: sqlite3.Connection, typed_and_saved: int
) -> None:
    """Seven days apart is still solid; eleven days and typed values are dotted."""
    dotted, solid = figure_in(draw(module.VISUAL, connection)).data[:2]

    assert dotted.line.dash == "dot"
    days = [str(day)[:10] for day in dotted.x if day is not None]
    assert days == [
        "2026-04-30",
        "2026-08-31",
        "2026-08-31",
        "2026-12-01",
        "2026-12-09",
        "2026-12-20",
    ]
    assert solid.line.dash is None
    days = [str(day)[:10] for day in solid.x if day is not None]
    assert days == ["2026-12-01", "2026-12-02", "2026-12-02", "2026-12-09"]


@pytest.mark.parametrize(
    ("days", "typed", "dotted"),
    [(7, False, False), (8, False, True), (1, True, True)],
)
def test_when_nothing_is_known_in_between(days: int, typed: bool, dotted: bool) -> None:
    """More than 7 days, or a typed value on either side."""
    first = ValuePoint(TODAY, 1, is_typed=False, signs_proven=True)
    later = ValuePoint(TODAY + datetime.timedelta(days), 1, typed, True)
    assert figure_module.is_dotted(first, later) is dotted


def test_nothing_is_drawn_before_the_first_value(
    connection: sqlite3.Connection, typed_and_saved: int
) -> None:
    """The line starts at the first known day, not at the start of the dates."""
    figure = figure_in(draw(module.VISUAL, connection))
    days = [str(day)[:10] for one in figure.data for day in one.x if day is not None]
    assert min(days) == "2026-04-30"


def test_each_account_carries_its_note_and_color(
    connection: sqlite3.Connection, typed_and_saved: int
) -> None:
    """The browser fades and selects a whole line by it."""
    second = add_brokerage(connection, "K Roth")
    save_day(connection, second, "2026-12-01", 500_000)

    figure = figure_in(draw(module.VISUAL, connection))

    ids = [trace.meta["account_id"] for trace in figure.data]
    assert set(ids) == {typed_and_saved, second}
    [_, other] = [trace.marker for trace in figure.data if trace.mode == "markers"]
    dotted = figure.data[0].line.color
    assert other.line.color != dotted


def test_each_account_names_its_own_first_day(connection: sqlite3.Connection) -> None:
    """Accounts linked on different days each get a sentence."""
    first = add_brokerage(connection)
    second = add_brokerage(connection, "L Brokerage", "p2")
    save_day(connection, first, "2026-12-01", 100_000)
    save_day(connection, second, "2026-12-17", 100_000)

    words = words_in(draw(module.VISUAL, connection))

    assert "K Brokerage: saved every day since Dec 1, 2026." in words
    assert "L Brokerage: saved every day since Dec 17, 2026." in words
    assert module.TYPED_WORDS not in words


def test_an_unproven_value_has_its_star(connection: sqlite3.Connection) -> None:
    """In the key and when pointing at it."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-01", -5_000)

    drawn = draw(module.VISUAL, connection)

    assert "\u2212$50*" in words_in(drawn)
    assert "K Brokerage, Dec 1, 2026: \u2212$50.00 *" in hover_words(figure_in(drawn))


def test_one_value_is_a_dot_that_can_be_seen(connection: sqlite3.Connection) -> None:
    """Without a line, the value needs a dot, and the axis some width."""
    account_id = add_brokerage(connection)
    save_day(connection, account_id, "2026-12-01", 100_000)

    figure = figure_in(draw(module.VISUAL, connection))

    [marks] = [trace.marker for trace in figure.data if trace.mode == "markers"]
    assert marks.color == (marks.line.color,)
    assert figure.layout.xaxis.range is not None


def test_circles_for_typed_values_only(
    connection: sqlite3.Connection, typed_and_saved: int
) -> None:
    """A saved value has a dot only when no solid line touches it, as on Dec 20."""
    figure = figure_in(draw(module.VISUAL, connection))

    [marks] = [trace for trace in figure.data if trace.mode == "markers"]
    assert [str(day)[:10] for day in marks.x] == [
        "2026-04-30",
        "2026-08-31",
        "2026-12-20",
    ]
    assert marks.marker.color[0] == marks.marker.color[1] == theme.CARD_COLOR
    assert marks.marker.color[2] == marks.marker.line.color


def test_no_value_in_the_dates(connection: sqlite3.Connection) -> None:
    """The frame then writes the visual's own sentence."""
    add_brokerage(connection)
    assert draw(module.VISUAL, connection, YEAR) is None


def test_its_dates_and_zoom() -> None:
    """The choices of dates, the usual one first; dragging zooms."""
    assert module.VISUAL.usual_dates == date_choices.LAST_12_MONTHS
    assert module.VISUAL.date_choices == module.DATE_CHOICES
    assert date_choices.EVERYTHING in module.DATE_CHOICES
    assert module.VISUAL.time_zoom is True
