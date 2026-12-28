"""Tests for the Account Totals visual and its colors.

All data is invented.
"""

import datetime
import itertools
import json
import logging
import sqlite3
from pathlib import Path

import pytest
from dash import html
from household import TWO, of, start_people

from app import database, theme
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.visuals import account_totals as visual_module
from app.visuals import page
from app.visuals.visual import DrawContext, PlaceSettings
from finance import account_totals, balance_history, db, fx, past_values, queries
from finance.account_totals import CashAccount
from finance.people import Household
from finance.queries import Filters
from finance.sync import snapshots
from tools import screenshots

# --- The color families -------------------------------------------------------------
# These values are typed out on purpose, as they were before the families existed. The
# families must give back exactly the same colors, so no older chart changes its look.


def test_every_person_color_is_what_it_was() -> None:
    """Check: the three main colors."""
    assert theme.COLOR_FAMILIES["green"].main == "#7cc796"
    assert theme.COLOR_FAMILIES["pink"].main == "#f4b3c5"
    assert theme.SHARED_COLOR == "#8fa3b8"


def test_the_income_shades_are_what_they_were() -> None:
    """Check: the ranges of the Income chart.

    The light shared one is newer: the old one looked like a group's grey.
    """
    ranges = {
        name: (theme.COLOR_FAMILIES[name].deep, theme.COLOR_FAMILIES[name].light)
        for name in ("green", "pink", "shared")
    }
    assert ranges == {
        "green": ("#3f8f5e", "#b9e3c6"),
        "pink": ("#de7f9d", "#f9d3dd"),
        "shared": ("#5c7089", "#bacce9"),
    }


# --- The shade of each account ------------------------------------------------------


def lab(color: str) -> tuple[float, float, float]:
    """Helper: a hex color in CIE Lab.

    Lab is a way of writing colors in which equal distances look about equally
    different to a person, which plain red, green and blue do not. The steps below
    are the standard conversion: undo the screen's brightness curve, turn the three
    channels into the eye's X, Y, Z, then into lightness and two color axes.
    """
    channels = []
    for start in (1, 3, 5):
        value = int(color[start : start + 2], 16) / 255
        if value > 0.04045:
            channels.append(((value + 0.055) / 1.055) ** 2.4)
        else:
            channels.append(value / 12.92)
    red, green, blue = channels
    x = (red * 0.4124 + green * 0.3576 + blue * 0.1805) / 0.95047
    y = red * 0.2126 + green * 0.7152 + blue * 0.0722
    z = (red * 0.0193 + green * 0.1192 + blue * 0.9505) / 1.08883

    def curve(part: float) -> float:
        return part ** (1 / 3) if part > 0.008856 else 7.787 * part + 16 / 116

    fx, fy, fz = curve(x), curve(y), curve(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def distance(one: str, other: str) -> float:
    """Helper: how different two colors look (CIE Lab distance)."""
    pairs = zip(lab(one), lab(other), strict=True)
    return sum((first - second) ** 2 for first, second in pairs) ** 0.5


def seven_shades(owner: str) -> list[str]:
    """Helper: the seven shades an owner's accounts can have."""
    family = theme.family_of(TWO, owner)
    return [
        family.main,
        family.savings,
        family.brokerage,
        family.long_term,
        *family.more,
    ]


@pytest.mark.parametrize("owner", ["p1", "p2", "p1+p2"])
def test_any_two_shades_of_an_owner_are_easy_to_tell_apart(owner: str) -> None:
    """Check: over all pairs, not only neighbors."""
    for one, other in itertools.combinations(seven_shades(owner), 2):
        assert distance(one, other) >= 20, (one, other)


@pytest.mark.parametrize("owner", ["p1", "p2", "p1+p2"])
def test_the_first_extra_shade_is_far_from_checking_and_savings(owner: str) -> None:
    """Check: two checking accounts are the usual case."""
    family = theme.family_of(TWO, owner)
    assert distance(family.more[0], family.main) >= 25
    assert distance(family.more[0], family.savings) >= 25


def account(number: int, owner: str, kind: str) -> CashAccount:
    """Helper: an invented account."""
    return CashAccount(number, f"Account {number}", owner, kind)


def test_each_kind_of_account_has_its_shade() -> None:
    """Check: checking, savings, brokerage, long-term."""
    kinds = ["checking", "savings", "brokerage", "long_term"]
    accounts = [account(i, "p1", kind) for i, kind in enumerate(kinds, start=1)]

    colors = theme.account_colors(TWO, accounts)

    family = theme.family_of(TWO, "p1")
    assert [colors[i] for i in range(1, 5)] == [
        family.main,
        family.savings,
        family.brokerage,
        family.long_term,
    ]


def test_a_second_account_of_a_kind_takes_the_next_extra_shade() -> None:
    """The older account keeps the kind's shade, whatever order they are given in."""
    accounts = [account(9, "p2", "checking"), account(2, "p2", "checking")]

    colors = theme.account_colors(TWO, accounts)

    family = theme.family_of(TWO, "p2")
    assert (colors[2], colors[9]) == (family.main, family.more[0])


def test_the_first_seven_of_one_kind_all_differ_and_then_they_start_again() -> None:
    """Check: edge case, more accounts than shades."""
    accounts = [account(i, "p1+p2", "checking") for i in range(1, 10)]

    colors = theme.account_colors(TWO, accounts)

    assert len({colors[i] for i in range(1, 8)}) == 7
    assert colors[8] == colors[1]
    assert set(colors[i] for i in range(1, 8)) == set(seven_shades("p1+p2"))


def test_owners_do_not_use_up_each_others_shades() -> None:
    """Both have a first checking account."""
    accounts = [account(1, "p1", "checking"), account(2, "p2", "checking")]

    colors = theme.account_colors(TWO, accounts)

    green, pink = theme.COLOR_FAMILIES["green"], theme.COLOR_FAMILIES["pink"]
    assert colors == {1: green.main, 2: pink.main}


# --- The drawing -------------------------------------------------------------------

Day = datetime.date
TODAY = Day.today()


def made(
    values: dict[CashAccount, list[tuple[datetime.date, int]]],
    days: tuple[datetime.date, ...],
    currencies: dict[int, str] | None = None,
    hows: dict[int, str] | None = None,
    unproven: tuple[int, ...] = (),
    without_balance: tuple[str, ...] = (),
    size: str = "month",
    wanted_size: str | None = None,
    rates: fx.RateBook | None = None,
) -> account_totals.AccountTotals:
    """Helper: work out bars for invented accounts, without any database."""
    histories = {}
    for one, known in values.items():
        currency = (currencies or {}).get(one.account_id, "USD")
        how = (hows or {}).get(one.account_id, balance_history.HOW_SAVED)
        points = [
            balance_history.KnownValue(
                day, cents, currency, how, one.account_id not in unproven
            )
            for day, cents in known
        ]
        histories[one.account_id] = balance_history.make_history(
            one.account_id, currency, False, points, {}
        )
    accounts = list(values)
    book = rates or fx.RateBook()
    bars = account_totals.make_bars(accounts, histories, days, book)
    return account_totals.AccountTotals(
        accounts=tuple(accounts),
        all_accounts=tuple(accounts),
        without_balance=without_balance,
        late_starts=tuple(account_totals.late_starts(bars, accounts, histories, TWO)),
        first_days={key: one.first_day for key, one in histories.items()},
        days=account_totals.BarDays(size, wanted_size or size, days),
        bars=tuple(bars),
    )


def drawn(
    data: account_totals.AccountTotals, view: str = "accounts", who: Household = TWO
) -> html.Div:
    """Helper: draw, as the frame would."""
    context = DrawContext(
        place="one",
        title="Account Totals",
        period_text="in the last 12 months",
        filters=Filters(Day(2026, 1, 1), TODAY),
        controls={"view": view, "long_term": False, "size": "month"},
        group_numbers={},
        household=who,
    )
    return visual_module.draw(data, context)


def everything(component: object) -> list:
    """Helper: every component inside one, itself too."""
    found = [component]
    children = getattr(component, "children", None)
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        if hasattr(child, "to_plotly_json"):
            found += everything(child)
    return found


def texts(component: object) -> str:
    """Helper: every word that can be seen, in order, joined by "|"."""
    if getattr(component, "hidden", None):
        return ""
    children = getattr(component, "children", None)
    if not isinstance(children, (list, tuple)):
        children = [children]
    words = []
    for child in children:
        if isinstance(child, str):
            words.append(child)
        elif hasattr(child, "to_plotly_json"):
            words.append(texts(child))
    return "|".join(word for word in words if word)


def with_class(component: object, name: str) -> list:
    """Helper: the components carrying a CSS class."""
    return [
        part
        for part in everything(component)
        if name in (getattr(part, "className", None) or "").split()
    ]


def hovers(component: object) -> list[str]:
    """Helper: every hover text."""
    return [
        part.title for part in everything(component) if getattr(part, "title", None)
    ]


def note_of(component: object) -> dict:
    """Helper: the part a piece or a line of the key stands for."""
    return json.loads(component.to_plotly_json()["props"]["data-part"])


J1 = account(1, "p1", "checking")
J2 = account(2, "p1", "savings")
M1 = account(3, "p2", "checking")
NOV = Day(2026, 11, 30)
OCT = Day(2026, 10, 31)
LONG_AGO = [(Day(2000, 1, 1), 100_000)]


def months(count: int) -> tuple[datetime.date, ...]:
    """Helper: this many month ends, newest first, ending November 2026."""
    days = []
    day = NOV
    for _ in range(count):
        days.append(day)
        day = day.replace(day=1) - datetime.timedelta(days=1)
    return tuple(days)


def test_bars_stand_newest_first_with_their_totals_and_the_key() -> None:
    """Check: bars stand newest first with their totals and the key."""
    data = made(
        {J1: [(OCT, 100_000), (NOV, 150_050)], J2: [(OCT, 200_000), (NOV, 200_000)]},
        (NOV, OCT),
    )

    chart = drawn(data)

    rows = with_class(chart, theme.HELD_ROW_CLASS)
    assert [texts(row).split("|")[0] for row in rows] == ["Nov", "Oct"]
    assert "$3,501" in texts(rows[0])
    assert "$3,000" in texts(rows[1])
    (key,) = with_class(chart, theme.HELD_KEY_CLASS)
    assert "Kira|Account 1|$1,501|Account 2|$2,000" in texts(key)
    assert visual_module.FOOT_WORDS in texts(key)
    assert visual_module.ESTIMATED_WORDS not in texts(key)


def test_a_piece_and_a_total_say_their_cents_on_hover() -> None:
    """Check: an overdrawn account is named at the total."""
    third = account(4, "p1", "savings")
    data = made(
        {J1: [(NOV, -12_055)], J2: [(NOV, 7_500_012)], third: [(NOV, -1)]}, (NOV,)
    )

    for view in ("accounts", "people"):
        found = hovers(drawn(data, view))
        assert (
            "$74,879.56, lowered by Account 1: −$120.55, Account 4: −$0.01" in found
        ), view

    assert "Account 2: $75,000.12" in hovers(drawn(data))


def test_an_overdrawn_account_has_no_piece_but_a_line_in_the_key() -> None:
    """Check: an overdrawn account has no piece but a line in the key."""
    data = made({J1: [(NOV, -500)], J2: [(NOV, 100_000)]}, (NOV,))

    chart = drawn(data)

    pieces = with_class(chart, theme.HELD_PIECE_CLASS)
    assert [note_of(one)["account_id"] for one in pieces] == [2]
    (key,) = with_class(chart, theme.HELD_KEY_CLASS)
    assert "Account 1|−$5" in texts(key)


def test_a_total_of_zero_or_less_stands_alone() -> None:
    """Check: edge case."""
    data = made({J1: [(NOV, -5_000)], J2: [(NOV, 100)]}, (NOV,))

    chart = drawn(data)

    assert with_class(chart, theme.HELD_BAR_CLASS) == []
    assert "−$49" in texts(chart)


@pytest.mark.parametrize(
    ("count", "name"),
    [(14, "tall"), (15, "medium"), (30, "medium"), (31, "thin")],
)
def test_the_three_sizes(count: int, name: str) -> None:
    """Check: the three sizes."""
    chart = drawn(made({J1: LONG_AGO}, months(count)))

    assert theme.HELD_SIZE_CLASSES[name] in chart.className.split()


def test_the_labels_name_the_year_when_the_range_touches_two() -> None:
    """Check: the labels name the year when the range touches two."""
    two_years = made({J1: LONG_AGO}, (Day(2026, 1, 31), Day(2025, 12, 31)))
    labels = with_class(drawn(two_years), theme.HELD_LABEL_CLASS)
    assert [one.children for one in labels] == ["Jan 2026", "Dec 2025"]
    assert labels[0].title == "Jan 31, 2026"

    weekly = made({J1: LONG_AGO}, (Day(2026, 12, 20),), size="week")
    (label,) = with_class(drawn(weekly), theme.HELD_LABEL_CLASS)
    assert label.children == "Dec 20"

    yearly = made({J1: LONG_AGO}, (Day(2025, 12, 31),), size="year")
    (label,) = with_class(drawn(yearly), theme.HELD_LABEL_CLASS)
    assert label.children == "2025"


def test_stepping_up_is_said_above_the_bars() -> None:
    """Check: stepping up is said above the bars."""
    data = made({J1: LONG_AGO}, (NOV,), size="month", wanted_size="week")

    chart = drawn(data)

    assert chart.children[0].children == "Over 60 weeks, so one bar per month."


@pytest.mark.parametrize("view", ["accounts", "people"])
def test_estimates_are_hatched_and_explained(view: str) -> None:
    """Check: on both views."""
    data = made(
        {J1: [(NOV, 100)], J2: [(NOV, 200)]},
        (NOV,),
        hows={2: balance_history.HOW_TYPED},
    )

    chart = drawn(data, view)

    pieces = [
        part
        for part in everything(chart)
        if isinstance(part, html.Button)
        and theme.HELD_PIECE_CLASS in (part.className or "")
    ]
    hatched = [theme.HATCHED_CLASS in one.className for one in pieces]
    assert hatched == [False, True]
    assert visual_module.ESTIMATED_WORDS in texts(chart)
    assert any("(estimated)" in words for words in hovers(chart))


@pytest.mark.parametrize("view", ["accounts", "people"])
def test_without_estimates_there_is_no_entry_for_them(view: str) -> None:
    """Check: without estimates there is no entry for them."""
    chart = drawn(made({J1: [(NOV, 100)]}, (NOV,)), view)

    assert visual_module.ESTIMATED_WORDS not in texts(chart)
    assert with_class(chart, theme.HATCHED_CLASS) == []


@pytest.mark.parametrize("count", [1, 20, 40])
@pytest.mark.parametrize("view", ["accounts", "people"])
def test_an_unproven_balance_carries_the_star_everywhere(view: str, count: int) -> None:
    """Check: key, every total and the explanation."""
    data = made({J1: LONG_AGO, M1: LONG_AGO}, months(count), unproven=(3,))

    chart = drawn(data, view)

    for total in with_class(chart, theme.HELD_TOTAL_CLASS):
        assert total.children == "$2,000*"
    (key,) = with_class(chart, theme.HELD_KEY_CLASS)
    assert "$1,000*" in texts(key)
    assert visual_module.UNPROVEN_WORDS in texts(key)


@pytest.mark.parametrize("count", [2, 20, 40])
@pytest.mark.parametrize("view", ["accounts", "people"])
def test_a_late_account_is_named_once_and_on_no_bar(view: str, count: int) -> None:
    """Check: at all three sizes."""
    data = made({J1: LONG_AGO, J2: [(NOV, 200)]}, months(count))

    chart = drawn(data, view)

    under = with_class(chart, theme.HELD_UNDER_CLASS)
    assert [one.children for one in under] == ["Without Account 2 before Nov 30, 2026."]
    for row in with_class(chart, theme.HELD_ROW_CLASS):
        assert "Without" not in texts(row)


@pytest.mark.parametrize("view", ["accounts", "people"])
def test_a_person_without_any_figure_is_said_on_the_bar(view: str) -> None:
    """Check: a person without any figure is said on the bar."""
    data = made({J1: LONG_AGO, M1: [(NOV, 100)]}, (NOV, OCT))

    newest, older = with_class(drawn(data, view), theme.HELD_ROW_CLASS)

    assert "No data for Lennox yet" in texts(older)
    assert "No data" not in texts(newest)


def test_thin_bars_say_it_once_under_the_chart() -> None:
    """Check: thin bars say it once under the chart."""
    data = made({J1: [(Day(2024, 1, 1), 100)], M1: [(NOV, 100)]}, months(31))

    chart = drawn(data)

    assert "No data for Lennox before Nov 2026." in texts(chart)
    for row in with_class(chart, theme.HELD_ROW_CLASS):
        assert "No data" not in texts(row)


@pytest.mark.parametrize("count", [2, 40])
def test_a_missing_rate_is_named(count: int) -> None:
    """Check: on the bar, or once under thin bars."""
    data = made({J1: LONG_AGO, M1: LONG_AGO}, months(count), currencies={3: "EUR"})

    chart = drawn(data)

    if count <= 30:
        first = with_class(chart, theme.HELD_ROW_CLASS)[0]
        assert "without Account 3 (no exchange rate)" in texts(first)
    else:
        assert "Some bars are without Account 3 (no exchange rate)." in texts(chart)
    (key,) = with_class(chart, theme.HELD_KEY_CLASS)
    assert "Account 3|\u2013" in texts(key)
    for beside in with_class(chart, theme.HELD_BESIDE_CLASS):
        assert (
            json.loads(beside.to_plotly_json()["props"]["data-amount-for"])["person"]
            == "p1"
        )


def test_an_old_figure_shows_its_day_in_the_key_and_on_hover() -> None:
    """Check: more than 7 days before the newest bar's day."""
    old = Day(2025, 11, 3)
    data = made({J1: [(old, 100)], J2: [(Day(2026, 11, 23), 100)]}, (NOV,))

    chart = drawn(data)

    (key,) = with_class(chart, theme.HELD_KEY_CLASS)
    assert texts(key).count("as of") == 1
    assert "as of Nov 3, 2025" in texts(key)
    assert "Account 1: $1.00 (last known Nov 3, 2025)" in hovers(chart)


def test_on_people_shared_money_is_a_third_part() -> None:
    """Check: on people shared money is a third part."""
    both = account(5, "p1+p2", "checking")
    data = made({J1: LONG_AGO, M1: LONG_AGO, both: LONG_AGO}, (NOV,))

    chart = drawn(data, "people")

    pieces = with_class(chart, theme.HELD_PIECE_CLASS)
    assert [note_of(one)["person"] for one in pieces] == ["p1", "p2", "p1+p2"]
    assert all("account_id" not in note_of(one) for one in pieces)
    (key,) = with_class(chart, theme.HELD_KEY_CLASS)
    assert "People|Kira|$1,000|Lennox|$1,000|Joint: Kira and Lennox|$1,000" in texts(
        key
    )
    assert "$3,000" in texts(chart)


def test_a_name_is_shown_as_typed() -> None:
    """Check: edge case. Dash writes text as text, never as page code."""
    odd = CashAccount(1, '<b>"Tom\'s" 🌵</b>', "p1", "checking")
    data = made({odd: LONG_AGO}, (NOV,))

    assert odd.name in texts(drawn(data))


def test_accounts_without_a_balance_are_named_once() -> None:
    """Check: accounts without a balance are named once."""
    data = made({J1: LONG_AGO}, (NOV,), without_balance=("New", "Newer"))

    assert "No balance yet: New, Newer" in texts(drawn(data))


def test_nothing_to_draw_gives_the_quiet_sentence() -> None:
    """Check: edge case, "From" in the future."""
    assert drawn(made({J1: LONG_AGO}, ())) is None
    assert visual_module.VISUAL.empty_text == "No balances in these dates."


# --- Found by the review ------------------------------------------------------------


@pytest.mark.parametrize("view", ["accounts", "people"])
def test_the_star_is_also_in_every_hover_text(view: str) -> None:
    """Check: a doubtful minus sign is what the mark is for."""
    third = account(4, "p1", "savings")
    data = made(
        {J1: [(NOV, -500)], third: [(NOV, 10_000)], M1: [(NOV, 700)]},
        (NOV,),
        unproven=(1, 3),
    )

    found = hovers(drawn(data, view))

    assert "$102.00*, lowered by Account 1: \u2212$5.00*" in found
    if view == "people":
        assert "Lennox: $7.00 *" in found
    # No hover anywhere shows an unproven amount without its star.
    assert not {"-$5.00", "\u2212$5.00", "$7.00", "$102.00"} & set(found)


def test_a_shared_account_is_never_a_person_without_data() -> None:
    """Check: it is named like any late account."""
    both = account(5, "p1+p2", "checking")
    data = made({J1: LONG_AGO, both: [(NOV, 100)]}, (NOV, OCT))

    chart = drawn(data)

    assert "No data for" not in texts(chart)
    assert "Without Account 5 before Nov 30, 2026." in texts(chart)


def test_a_person_with_no_figure_in_any_thin_bar_is_named_with_the_true_month() -> None:
    """Check: Lennox's first figure lies after the whole range."""
    data = made({J1: LONG_AGO, M1: [(Day(2027, 3, 5), 100)]}, months(31))

    assert "No data for Lennox before Mar 2027." in texts(drawn(data))


def test_a_sum_that_rests_on_a_negative_estimate_is_hatched() -> None:
    """Check: on People."""
    data = made(
        {J1: [(NOV, -10_000)], J2: [(NOV, 100_000)]},
        (NOV,),
        hows={1: balance_history.HOW_TYPED},
    )

    chart = drawn(data, "people")

    (piece,) = with_class(chart, theme.HELD_PIECE_CLASS)
    assert theme.HATCHED_CLASS in piece.className.split()
    assert "Kira: $900.00 (estimated)" in hovers(chart)


@pytest.mark.parametrize("view", ["accounts", "people"])
def test_hatching_that_is_not_drawn_is_not_explained(view: str) -> None:
    """Check: an account closed with a typed 0 has no piece."""
    data = made({J1: [(NOV, 0)], J2: [(NOV, 500)]}, (NOV,), hows={1: "typed"})

    assert visual_module.ESTIMATED_WORDS not in texts(drawn(data, view))


# --- Read, then draw -----------------------------------------------------------------


@pytest.fixture
def sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An invented household of this test's own, so it may be changed."""
    path = screenshots.build_sample(tmp_path, datetime.date.today())
    monkeypatch.setattr(database, "_database_path", path)
    return path


def drawn_from(path: Path, controls: dict | None = None) -> str:
    """Helper: draw the visual from a database and give its words."""
    visual = visual_module.VISUAL
    usual = PlaceSettings.usual(visual)
    settings = PlaceSettings.from_store(
        visual, {**usual.as_store(), "controls": controls or {}}, TWO
    )
    return texts(page.draw_visual(visual, "one", settings, "with_purchase"))


def test_a_changed_account_setting_shows_at_the_next_drawing(sample: Path) -> None:
    """Check: a changed account setting shows at the next drawing."""
    assert "K Savings" in drawn_from(sample)

    connection = sqlite3.connect(sample)
    with connection:
        connection.execute(
            "UPDATE accounts SET is_long_term = 1 WHERE name = 'K Savings'"
        )
    connection.close()

    assert "K Savings" not in drawn_from(sample)
    assert "K Savings" in drawn_from(sample, {"long_term": True})


def test_an_error_names_no_account_and_no_balance(
    sample: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check: an error names no account and no balance."""

    def broken(*_arguments: object) -> None:
        raise ValueError("K Savings holds 12345")

    monkeypatch.setattr(visual_module.queries, "get_account_totals", broken)

    with caplog.at_level(logging.ERROR):
        words = drawn_from(sample)

    assert "could not be shown" in words
    assert "K Savings" not in caplog.text + words
    assert "12345" not in caplog.text + words


def test_its_dates_do_not_bring_up_the_refund_switch(sample: Path) -> None:
    """Check: with this chart alone on a page, the switch has nothing to do."""
    usual = PlaceSettings.usual(visual_module.VISUAL).as_store()

    assert page.hide_refund_switch([usual], ["account-totals"]) is True


def test_without_any_known_balance_the_next_chart_heads_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: without any known balance the next chart heads the page."""
    path = tmp_path / "empty.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    connection.close()
    monkeypatch.setattr(database, "_database_path", path)

    built = page.build(OVERVIEW_VISUALS, "Overview")

    shown = [
        part.to_plotly_json()["props"]["data-visual"]
        for part in everything(built)
        if isinstance(part, html.Section)
    ]
    assert "account-totals" not in shown
    assert shown[0] == "where-money-went"


def change(path: Path, sql: str, values: tuple = ()) -> None:
    """Helper: change the database, as the app would."""
    connection = db.connect(path)
    with connection:
        connection.execute(sql, values)
    connection.close()


def account_number(path: Path, name: str) -> int:
    """Helper: an account's id."""
    connection = db.connect(path)
    found = connection.execute(
        "SELECT account_id FROM accounts WHERE name = ?", (name,)
    ).fetchone()[0]
    connection.close()
    return found


def test_a_sync_a_typed_value_and_a_new_row_show_at_the_next_drawing(
    sample: Path,
) -> None:
    """Check: the three other ways a figure changes."""
    today = datetime.date.today()
    noon = datetime.datetime.combine(today, datetime.time(12))
    savings = account_number(sample, "K Savings")
    seen = [drawn_from(sample)]

    # A past value, typed. It is older than every other figure of the account.
    connection = db.connect(sample)
    old_day = today - datetime.timedelta(days=200)
    past_values.add_past_value(
        connection, savings, old_day, "1.00", today=today, now=noon
    )
    connection.commit()
    connection.close()
    seen.append(drawn_from(sample))

    # A sync saves a newer balance for today.
    connection = db.connect(sample)
    with connection:
        found = snapshots.AccountSnapshot("USD", today, 123_456_700, None, ())
        snapshots.insert_snapshot(
            connection, savings, None, "simplefin", found, True, noon
        )
    connection.close()
    seen.append(drawn_from(sample))

    # A new bank row in the past moves the balances worked out from the rows.
    change(
        sample,
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source, fingerprint, occurrence)"
        " VALUES (?, ?, ?, 'USD', 'INVENTED', 'bank', 'invented-row', 1)",
        (
            account_number(sample, "L Checking"),
            (today - datetime.timedelta(days=100)).isoformat(),
            7_700_000,
        ),
    )
    seen.append(drawn_from(sample))

    assert [a != b for a, b in zip(seen, seen[1:], strict=False)] == [True, True, True]


def test_a_balance_in_another_currency_alone_does_not_bring_the_chart(
    tmp_path: Path,
) -> None:
    """Check: such a balance is left out of the history, so it is no figure."""
    connection = db.connect(tmp_path / "one.db")
    db.create_schema(connection)
    start_people(connection)
    connection.execute(
        "INSERT INTO accounts (name, bank, owner, currency, account_type,"
        " is_long_term) VALUES ('Odd', 'Sample Bank', 'p1', 'USD', 'checking', 0)"
    )
    now = datetime.datetime(2026, 11, 30, 12)
    found = snapshots.AccountSnapshot("EUR", now.date(), 100, None, ())
    snapshots.insert_snapshot(connection, 1, None, "simplefin", found, True, now)

    assert not queries.can_show_account_totals(connection)
    connection.close()


def test_an_account_without_a_balance_changes_no_other_color() -> None:
    """It chooses last, even when it is the oldest account."""
    brokerage = CashAccount(5, "K Brokerage", "p1", "brokerage")
    without = CashAccount(1, "K Old", "p1", "brokerage")

    alone = theme.account_colors(TWO, [brokerage])
    both = theme.account_colors(TWO, [brokerage], [without])

    assert both[5] == alone[5]
    assert both[1] != both[5]


# --- One person ---------------------------------------------------------------------


ALONE = of("Kira")


def test_one_person_sees_no_owner() -> None:
    """Check: no switch, no heading, no name beside a total."""
    assert not visual_module.VIEW.can_show(ALONE)
    assert visual_module.VIEW.can_show(TWO)
    data = made({J1: LONG_AGO, J2: LONG_AGO}, (NOV, OCT))
    alone = drawn(data, who=ALONE)
    assert "Kira" in str(drawn(data))
    assert "Kira" not in str(alone)
    assert with_class(alone, theme.HELD_HEADING_CLASS) == []
    assert "Account 1" in texts(alone)


def test_one_person_without_data_is_not_named() -> None:
    """Check: a bar without any figure is not drawn, so nothing is said."""
    few = drawn(made({J1: [(NOV, 100)]}, (NOV, OCT)), who=ALONE)
    many = drawn(made({J1: [(NOV, 100)]}, months(31)), who=ALONE)
    for chart in (few, many):
        assert len(with_class(chart, theme.HELD_ROW_CLASS)) == 1
        assert "No data" not in texts(chart)
        assert "Kira" not in str(chart)
