"""Tests for the view "Who carried what" on Overview.

The sums are tested in `test_carried.py`. Here it is about what stands on the screen,
and when. All people and amounts are invented.
"""

import dataclasses
import datetime
import re
from pathlib import Path

import household
import pytest
from dash import html
from test_visuals import parts_of

from app import database, theme
from app.components import brokerage_money_view, carried_view
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.visuals import catalog, page, who_carried_what
from app.visuals.visual import PlaceSettings
from finance import carried, db, people, queries, records, settings

KEY = "who-carried-what"
FIRST = datetime.date(2026, 1, 1)
# Words that would turn the view into a bill or a contest.
FORBIDDEN = re.compile(
    r"\b(owes?|owed|debt|balance|difference|ahead|behind|fair|more|less|most|least"
    r"|should|rank|share|total)\b|%|[→←↑↓]",
    re.IGNORECASE,
)


def figures(home: people.Household, **changes: object) -> carried.Carried:
    """Helper: invented figures for the first two people."""
    first, second = home.person_ids[:2]
    lines = [
        carried.PersonLine(first, 1_420_000, 1_170_000, 3_800_000),
        carried.PersonLine(second, 980_000, 1_230_000, 3_150_000),
    ]
    lines += [carried.PersonLine(one, 0, 0, 0) for one in home.person_ids[2:]]
    everybody = home.everyone_id
    costs = (
        carried.CostLine(everybody, True, 2_100_000),
        carried.CostLine(first, False, 120_000),
        carried.CostLine(second, False, 180_000),
    )
    usual = carried.Carried(
        first_day=FIRST,
        currency="USD",
        lines=tuple(lines),
        costs=costs,
        everybody_now=everybody,
        has_joint_costs=False,
        costs_left_out=0,
        others_left_out=0,
        deposits=0,
        wires=0,
    )
    return dataclasses.replace(usual, **changes)


def words_of(part: object) -> list[str]:
    """Helper: every text in a drawn part, titles too."""
    if part is None:
        return []
    if isinstance(part, str):
        return [part]
    if isinstance(part, list | tuple):
        return [text for one in part for text in words_of(one)]
    title = getattr(part, "title", None)
    found = [title] if isinstance(title, str) else []
    return found + words_of(getattr(part, "children", None))


# --- What it says ------------------------------------------------------------------


def test_the_figures_of_the_example() -> None:
    """Check: three figures for each person, under three headings."""
    drawn = carried_view.build(figures(household.TWO), household.TWO)
    assert [one.children for one in parts_of(drawn, html.H3)] == [
        "Paid",
        "Their costs",
        "Income",
    ]
    amounts = [
        one.children
        for one in parts_of(drawn, html.Span)
        if one.className == theme.CARRIED_AMOUNT_CLASS
    ]
    assert amounts == ["$14,200", "$9,800", "$11,700", "$12,300", "$38,000", "$31,500"]
    assert "Since Jan 1, 2026 · " in words_of(drawn)
    assert carried_view.notes(figures(household.TWO), household.TWO) == [
        "For everybody $21,000 · for Kira $1,200 · for Lennox $1,800"
    ]


def test_the_notes_that_apply() -> None:
    """Check: in the plural."""
    data = figures(
        household.TWO,
        has_joint_costs=True,
        costs_left_out=2,
        others_left_out=3,
    )
    assert carried_view.notes(data, household.TWO)[1:] == [
        "Costs from joint accounts count in equal parts.",
        "2 costs without an exchange rate are left out.",
        "3 other amounts without an exchange rate are left out.",
    ]


@pytest.mark.parametrize(
    "deposits, wires, expected",
    [
        (1, 0, "1 deposit of a brokerage account is not explained, so it does"),
        (0, 2, "2 wires of a brokerage account are not explained, so they do"),
        (
            1,
            1,
            "1 deposit and 1 wire of a brokerage account are not explained, so they do",
        ),
    ],
)
def test_the_brokerage_line_counts_in_words(deposits, wires, expected) -> None:
    """Check: singular, plural, and only the kind that there is."""
    data = figures(household.TWO, costs=(), deposits=deposits, wires=wires)
    (parts,) = carried_view.outside_notes(data)
    assert "".join(words_of(parts)) == f"{expected} not count here."
    assert parts[1].href == brokerage_money_view.PATH


def test_one_cost_without_a_rate() -> None:
    """Check: the singular."""
    data = figures(household.TWO, costs=(), costs_left_out=1)
    assert carried_view.notes(data, household.TWO) == [
        "1 cost without an exchange rate is left out."
    ]


def test_two_meanings_of_everybody_name_their_people() -> None:
    """Check: when somebody joined in between, and when only the old one is."""
    three = household.THREE
    before, now = "p1+p2", three.everyone_id
    costs = (
        carried.CostLine(before, True, 10000),
        carried.CostLine(now, True, 20000),
        carried.CostLine("p1", False, 500),
    )
    data = figures(three, costs=costs)
    assert carried_view.for_whom_text(data, three) == (
        "For everybody (Kira and Lennox) $100"
        " · for everybody (Kira, Lennox and Tarek) $200 · for Kira $5"
    )
    only_before = dataclasses.replace(data, costs=costs[:1])
    text = carried_view.for_whom_text(only_before, three)
    assert text == "For everybody (Kira and Lennox) $100"


def test_people_chosen_later_are_not_called_everybody() -> None:
    """Check: two people who once were everybody, chosen among three."""
    three = household.THREE
    costs = (
        carried.CostLine(three.everyone_id, True, 20000),
        carried.CostLine("p1+p2", False, 5000),
    )
    text = carried_view.for_whom_text(figures(three, costs=costs), three)
    assert text == "For everybody $200 · for Kira and Lennox $50"


def test_no_costs_at_all_say_nothing() -> None:
    """Check: no empty line stands under the figures."""
    data = figures(household.TWO, costs=())
    assert carried_view.notes(data, household.TWO) == []


@pytest.mark.parametrize("count", range(2, 9))
def test_two_to_eight_people(count: int) -> None:
    """Check: a line for each in every block, and no word of a bill or contest."""
    ids = tuple(f"p{number}" for number in range(1, count + 1))
    persons = tuple(people.Person(one, f"Name {one}", "green") for one in ids)
    members = {one: (one,) for one in ids} | {"+".join(ids): ids}
    home = people.Household(persons, members)
    data = figures(home, has_joint_costs=True, costs_left_out=2, deposits=1)
    drawn = carried_view.build(data, home)
    lines = [
        one
        for one in parts_of(drawn, html.Div)
        if getattr(one, "className", None) == theme.CARRIED_LINE_CLASS
    ]
    assert len(lines) == 3 * count
    text = " ".join(words_of(drawn))
    assert FORBIDDEN.search(text) is None, text


def test_the_bars_share_one_scale_and_none_is_below_zero() -> None:
    """Check: the largest figure fills its track, and a negative one has no bar."""
    data = figures(household.TWO)
    first, second = data.lines
    second = dataclasses.replace(second, paid_cents=-500)
    drawn = carried_view.build(
        dataclasses.replace(data, lines=(first, second)), household.TWO
    )
    widths = [
        one.style["width"]
        for one in parts_of(drawn, html.Div)
        if "width" in getattr(one, "style", {})
    ]
    assert widths == ["37%", "0%", "30%", "32%", "100%", "82%"]
    assert "\u2212$5" in words_of(drawn)


def test_a_household_without_any_figures() -> None:
    """Check: a day is set, but nothing happened since."""
    lines = tuple(carried.PersonLine(one, 0, 0, 0) for one in household.IDS)
    data = figures(household.TWO, lines=lines, costs=())
    assert "$0" in words_of(carried_view.build(data, household.TWO))


# --- When it shows -----------------------------------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the app at an invented household of two with one purchase of today."""
    path = tmp_path / "home.db"
    connection = db.connect(path)
    db.create_schema(connection)
    household.start_people(connection)
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    today = datetime.date.today()
    records.add_transaction(connection, card, today, -10000, "USD", "SAMPLE")
    connection.close()
    monkeypatch.setattr(database, "_database_path", path)
    return path


def set_day(path: Path, day: datetime.date | None) -> None:
    """Helper: choose the starting day, as Settings does."""
    connection = db.connect(path)
    settings.set_starting_day(connection, day, datetime.date.today())
    connection.close()


def shown_keys() -> list[str]:
    """Helper: the visuals that Overview has now."""
    built = page.build(OVERVIEW_VISUALS)
    return [getattr(card, "data-visual") for card in parts_of(built, html.Section)]


def draw(refunds: str = "with_purchase") -> html.Div:
    """Helper: draw the view as Overview does."""
    visual = catalog.find(KEY)
    return page.draw_visual(visual, "one", PlaceSettings.usual(visual), refunds)


def test_it_shows_only_with_a_starting_day(home: Path) -> None:
    """Check: no card without a day; it stands right after Who paid."""
    without = shown_keys()
    assert KEY not in without
    set_day(home, datetime.date.today())
    with_day = shown_keys()
    assert with_day[with_day.index("who-paid") + 1] == KEY
    assert "$100" in words_of(draw())
    set_day(home, None)
    assert shown_keys() == without
    # A page that was open meanwhile says what to do.
    assert "Choose a starting day on Settings." in words_of(draw())


def test_one_person_alone_does_not_see_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: with a day but nobody to share with."""
    path = tmp_path / "alone.db"
    connection = db.connect(path)
    db.create_schema(connection)
    connection.close()
    set_day(path, datetime.date.today())
    monkeypatch.setattr(database, "_database_path", path)
    assert KEY not in shown_keys()


def test_figures_that_do_not_add_up_are_not_shown(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a plain sentence instead of figures."""

    def refuse(*_arguments: object) -> None:
        """Do as if a cent were missing."""
        raise carried.CarriedError("no")

    set_day(home, datetime.date.today())
    monkeypatch.setattr(queries, "get_who_carried_what", refuse)
    assert words_of(draw()) == [who_carried_what.DOES_NOT_ADD_UP]


def test_it_can_bring_the_refund_switch(home: Path) -> None:
    """Check: the switch asks for the days this view counts, not for a date menu."""
    connection = db.connect(home)
    [card] = connection.execute("SELECT account_id FROM accounts").fetchone()
    days = (datetime.date(2024, 3, 1), datetime.date(2024, 4, 1))
    purchase, refund = [
        records.add_transaction(connection, card, day, cents, "USD", "SAMPLE")
        for day, cents in zip(days, (-500, 500), strict=True)
    ]
    connection.execute(
        "INSERT INTO refund_links (refund_transaction_id, purchase_transaction_id,"
        " created_at) VALUES (?, ?, '2026-12-26T10:00:00')",
        (refund, purchase),
    )
    connection.close()
    assert page.hide_refund_switch([None], [KEY]) is True
    set_day(home, datetime.date(2025, 1, 1))
    assert page.hide_refund_switch([None], [KEY]) is True
    set_day(home, days[1])
    assert page.hide_refund_switch([None], [KEY]) is False
