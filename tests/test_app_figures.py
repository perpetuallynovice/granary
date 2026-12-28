"""Tests for the spending chart's figure function (no database, no app)."""

import re
from decimal import Decimal
from pathlib import Path

import plotly.io as pio
import pytest
from household import TWO, of

from app import theme
from app.components import chart_card as chart_card_module
from app.components import fold
from app.components.chart_card import chart_card
from app.figures import common
from finance import people

COLUMNS = ["currency", "category", "spent_cents"]


def test_empty_figure_is_one_note_with_hidden_axes() -> None:
    """Check: empty_figure has no traces, one note, and no axes."""
    figure = common.empty_figure("some text")

    assert len(figure.data) == 0
    assert [note.text for note in figure.layout.annotations] == ["some text"]
    assert figure.layout.xaxis.visible is False
    assert figure.layout.yaxis.visible is False
    assert figure.layout.height is None


def _colorway() -> list[str]:
    """The current figure template's list of series colors."""
    return list(pio.templates[theme.FIGURE_TEMPLATE].layout.colorway)


def test_chart_colors_come_from_the_template_colorway() -> None:
    """Check: chart colors are colorway slots; people have their own colors."""
    colorway = _colorway()

    assert theme.CHART_SAVINGS_COLOR == colorway[0]
    assert theme.CHART_SPENDING_COLOR == colorway[1]
    assert theme.CHART_INCOME_COLOR == colorway[2]


def test_faded_color_handles_six_and_three_digit_colors() -> None:
    """Check: faded_color turns hex colors into see-through rgba text."""
    opacity = 0.5

    assert theme.faded_color("#00719f", opacity) == f"rgba(0, 113, 159, {opacity})"
    assert theme.faded_color("#222", opacity) == f"rgba(34, 34, 34, {opacity})"


def test_gradient_helpers_blend_between_stops() -> None:
    """Check: blend and gradient_color_at hit the ends and the middle."""
    assert theme.blend("#000000", "#ffffff", 0) == "#000000"
    assert theme.blend("#000000", "#ffffff", 1) == "#ffffff"
    assert theme.blend("#000000", "#fefefe", 0.5) == "#7f7f7f"
    stops = ("#000000", "#ffffff", "#ff0000")
    assert theme.gradient_color_at(stops, 0) == "#000000"
    assert theme.gradient_color_at(stops, 0.5) == "#ffffff"
    assert theme.gradient_color_at(stops, 1) == "#ff0000"
    assert theme.gradient_colorscale(stops)[1] == [0.5, "#ffffff"]


def _chart_graph(card: object) -> object:
    """Return the `dcc.Graph` inside a chart card (card > body Div > CardBody)."""
    return card.children[1].children.children


def test_chart_card_uses_theme_height_and_is_responsive() -> None:
    """Check: chart_card sets the height on the graph and is responsive."""
    default_graph = _chart_graph(chart_card("Title", "some-graph"))
    tall_graph = _chart_graph(chart_card("Title", "some-graph", height=500))

    assert default_graph.responsive is True
    assert default_graph.style["height"] == f"{theme.CHART_HEIGHT}px"
    assert tall_graph.style["height"] == "500px"


def test_chart_card_heading_is_a_fold_button_named_after_the_graph() -> None:
    """Check: the header holds the fold button, then the subtitle."""
    card = chart_card("Title", "some-graph", subtitle="A hint")
    header = card.children[0]
    button, subtitle = header.children

    assert chart_card_module.CHART_KIND == "chart"
    assert button.id == fold.fold_id(fold.FOLD_BUTTON_TYPE, "chart", "some-graph")
    assert button.className == theme.CHART_FOLD_BUTTON_CLASS
    assert button.to_plotly_json()["props"]["aria-expanded"] == "true"
    assert "A hint" in subtitle.children


def test_chart_card_without_subtitle_has_only_the_button() -> None:
    """Check: no subtitle means the header holds just the button."""
    header = chart_card("Title", "some-graph").children[0]

    assert len(header.children) == 1


def test_chart_card_body_is_an_open_fold_body_holding_the_graph() -> None:
    """Check: the second child is the open fold body around the card body."""
    body = chart_card("Title", "some-graph").children[1]

    assert body.id == fold.fold_id(fold.FOLD_BODY_TYPE, "chart", "some-graph")
    assert body.hidden is False
    assert _chart_graph(chart_card("Title", "some-graph")).id == "some-graph"


def test_no_colors_are_written_outside_theme_py() -> None:
    """Check: every hex or rgb color in `app/` lives in `theme.py` alone."""
    color_pattern = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b|rgba?\(")
    app_folder = Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for source_file in app_folder.rglob("*.py"):
        if source_file.name == "theme.py":
            continue
        if color_pattern.search(source_file.read_text()):
            offenders.append(source_file.name)
    assert offenders == []


# --- The Income chart: person and source shades ------------------------------


GREEN, PINK = theme.COLOR_FAMILIES["green"], theme.COLOR_FAMILIES["pink"]


def test_person_source_shade_runs_from_darkest_to_lightest() -> None:
    """Check: rank 0 is darkest, the last rank is lightest, the middle blends."""
    darkest, lightest = GREEN.deep, GREEN.light
    assert theme.person_source_shade(GREEN, 0, 3) == darkest
    assert theme.person_source_shade(GREEN, 2, 3) == lightest
    assert theme.person_source_shade(GREEN, 1, 3) == theme.blend(darkest, lightest, 0.5)


def test_one_source_gets_the_darkest_shade() -> None:
    """Check: a person with a single source is not given a washed-out colour."""
    assert theme.person_source_shade(PINK, 0, 1) == PINK.deep


@pytest.mark.parametrize(("rank", "count"), [(0, 0), (2, 2), (-1, 2)])
def test_person_source_shade_refuses_bad_input(rank: int, count: int) -> None:
    """Check: a bad count and an out-of-range rank raise ValueError."""
    with pytest.raises(ValueError):
        theme.person_source_shade(GREEN, rank, count)


def test_there_are_shades_for_every_color_family() -> None:
    """Check: each family a person can have, two special ones, and nothing else."""
    special = {people.MOVED_OUT_FAMILY, people.SHARED_FAMILY}
    assert set(theme.COLOR_FAMILIES) == {*people.COLOR_FAMILIES, *special}


# --- Income by month: the figure ----------------------------------------------

MONTHS = ["2026-01", "2026-02", "2026-03"]


def income_figure(series: list, **choices: object) -> object:
    """Helper: build the monthly bars for three months."""
    from app.figures.income_by_month import build_income_by_month_figure

    return build_income_by_month_figure(MONTHS, series, "USD", **choices)


def test_income_and_spending_stand_side_by_side() -> None:
    """Check: names, colors, Decimal heights, gaps and the words on hover."""
    from app.figures.income_by_month import money_series

    figure = income_figure(money_series(MONTHS, [900000, 0, 500], [30000, 0, 100]))

    income, spending = figure.data
    assert (income.name, spending.name) == ("Income", "Spending")
    assert income.marker.color == theme.CHART_INCOME_COLOR
    assert spending.marker.color == theme.CHART_SPENDING_COLOR
    assert income.y == (Decimal("9000.00"), None, Decimal("5.00"))
    assert income.customdata[1] is None
    assert income.hovertext[0] == "Income, January 2026: $9,000.00"
    assert list(income.x) == ["Jan", "Feb", "Mar"]
    assert figure.layout.barmode == "group"
    assert figure.layout.showlegend
    assert figure.layout.hovermode == theme.CLICKABLE_HOVER_MODE


def test_by_person_the_bars_are_stacked_in_the_persons_colors() -> None:
    """Check: one set per person, named, with the person in the part."""
    from app.figures.income_by_month import person_series

    series = person_series(MONTHS, {"p1": [480000, 0, 0], "p2": [0, 0, 100]}, TWO)
    figure = income_figure(series, is_stacked=True)

    kira, lennox = figure.data
    assert (kira.name, lennox.name) == ("Kira", "Lennox")
    assert kira.marker.color == theme.family_of(TWO, "p1").main
    assert kira.hovertext[0] == "Kira, January 2026: $4,800.00"
    expected = ChartTarget(TARGET_INCOME, month="2026-01", person="p1").as_point()
    assert kira.customdata[0] == expected
    assert figure.layout.barmode == "relative"


def test_a_focused_part_has_one_set_in_its_color_and_no_key() -> None:
    """Check: a month below zero shows its zero line."""
    from app.figures.income_by_month import part_series

    part = ChartTarget(TARGET_SPENDING, category_group="Food")
    series = part_series(MONTHS, [81240, -700, 0], part, "#123456")
    figure = income_figure(series, shows_key=False)

    (bars,) = figure.data
    assert bars.marker.color == "#123456"
    assert bars.hovertext[0] == "Food, January 2026: $812.40"
    assert bars.y == (Decimal("812.40"), Decimal("-7.00"), None)
    expected = ChartTarget(TARGET_SPENDING, category_group="Food", month="2026-02")
    assert bars.customdata[1] == expected.as_point()
    assert not figure.layout.showlegend
    assert figure.layout.yaxis.zeroline


def test_months_over_two_years_name_the_year() -> None:
    """Check: 60 months keep one label each; one month works too."""
    from app.figures.income_by_month import month_labels

    assert month_labels(["2026-12", "2027-01"]) == ["Dec 2026", "Jan 2027"]
    months = [
        f"{year}-{month:02d}" for year in range(2022, 2027) for month in range(1, 13)
    ]
    assert len(set(month_labels(months))) == 60
    assert month_labels(["2026-05"]) == ["May"]


# --- Clickable charts: every bar carries its target ---------------------------

from finance.queries import (  # noqa: E402  (kept with the tests that use them)
    TARGET_INCOME,
    TARGET_SPENDING,
    ChartTarget,
)

# --- The pointer over a part ---------------------------------------------------


def test_the_pointer_rule_names_the_theme_class() -> None:
    """Check: the stylesheet holds the theme's class and the drag layer."""
    css = (
        Path(__file__).resolve().parent.parent
        / "app"
        / "assets"
        / "clickable_charts.css"
    ).read_text(encoding="utf-8")
    assert theme.CLICKABLE_CHART_CLASS in css
    assert ".nsewdrag" in css


# --- The People chart: every point carries its target --------------------------


# --- Group bars --------------------------------------------------------------------


def test_the_fern_template_uses_figtree_and_the_dark_text_color() -> None:
    """Check: every chart is drawn in the Fern font and colors."""
    layout = pio.templates[theme.FIGURE_TEMPLATE].layout

    assert theme.FIGURE_TEMPLATE == "fern"
    assert pio.templates.default == "fern"
    assert layout.font.family.startswith("Figtree")
    assert layout.font.color == theme.TEXT_COLOR


def test_a_persons_name_is_shown_as_typed_in_the_charts() -> None:
    """Check: 047, edge case: Plotly must not read a name with "<" as bold type."""
    from app.figures import income_by_month, who_paid
    from finance.queries import Move, WhoPaid

    household = of("<b>Ana</b>", 'Ben "B" & Co')
    series = income_by_month.person_series(["2026-01"], {"p1": [100]}, household)
    [bar] = income_by_month.build_income_by_month_figure(
        ["2026-01"], series, "USD"
    ).data
    assert bar.name == "&lt;b&gt;Ana&lt;/b&gt;"
    assert bar.hovertext[0].startswith("&lt;b&gt;Ana&lt;/b&gt;, January 2026: ")

    cents = {"p1": {"2026-01": 100}, "p2": {"2026-01": 200}}
    moves = [Move("2026-01", "p1", "p2", 5000)]
    data = WhoPaid("USD", ["2026-01"], ["p1", "p2"], cents, moves, 0)
    drawn = who_paid.lines(data, False, household)
    [box] = who_paid.month_boxes(data, drawn, household)
    assert "<b>Ana" not in box
    assert '&lt;b&gt;Ana&lt;/b&gt; $1, with $50 sent to Ben "B" &amp; Co' in box
    # Plotly would show `&quot;` as it stands, so a quote is left alone.
    assert 'Ben "B" &amp; Co $2, after $50 from &lt;b&gt;Ana&lt;/b&gt;' in box
    # The words above the chart are plain text already, so nothing is changed there.
    assert drawn[0].name == "<b>Ana</b>"
