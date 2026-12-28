"""Tests for the Savings page's chart and wording (invented data only).

Page files are read with `ast` (not imported), because `dash.register_page` needs
a running app and only `test_app_startup.py` may create one. The tests that call
the page's own callbacks are in that file, next to the app they need.
"""

import ast
import datetime
import json
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from app import theme
from app.components import savings_view
from app.figures import savings_projection
from finance import projections
from finance.projections import Baseline, LineEnd, ResaleChoice, Scenario

PAGE_FILE = Path(__file__).resolve().parent.parent / "app" / "pages" / "savings.py"
TODAY = datetime.date(2026, 11, 5)
HISTORY_COLUMNS = [
    "month",
    "currency",
    "spent_cents",
    "earned_cents",
    "saved_cents",
    "rows_left_out",
]


def history_table(monthly_saved_cents: list[int]) -> pd.DataFrame:
    """Helper: months from 2026-01 on, each saving the given amount."""
    rows = []
    for number, saved in enumerate(monthly_saved_cents, start=1):
        rows.append([f"2026-{number:02d}", "USD", 0, saved, saved, 0])
    return pd.DataFrame(rows, columns=HISTORY_COLUMNS)


def projection_table(
    monthly_saved_cents: list[int], scenario: Scenario | None = None
) -> pd.DataFrame:
    """Helper: build a real projection from invented history."""
    history = history_table(monthly_saved_cents)
    baseline = projections.compute_baseline(history, "USD")
    if scenario is None:
        scenario = Scenario(horizon_months=2)
    return projections.build_projection(history, baseline, scenario, [])


def baseline_with(months_used: int, monthly_saving_cents: int = 100000) -> Baseline:
    """Helper: a baseline with known figures and the given number of months."""
    return Baseline(
        currency="USD",
        months_used=months_used,
        first_month="2024-12",
        last_month="2026-06",
        start_cents=500000,
        monthly_income_cents=300000,
        monthly_spending_cents=300000 - monthly_saving_cents,
        monthly_saving_cents=monthly_saving_cents,
        rows_left_out=0,
    )


NO_HISTORY = Baseline("USD", 0, None, None, 0, 0, 0, 0, 0)


def trace_named(figure: object, name: str) -> object:
    """Helper: find one line of the chart by its name."""
    return next(trace for trace in figure.data if trace.name == name)


def trace_names(figure: object) -> list[str]:
    """Helper: the names of the chart's lines, in order."""
    return [trace.name for trace in figure.data]


# ---------- the page ----------


def _page_settings() -> dict:
    """Read the keyword arguments of the page file's `register_page` call."""
    tree = ast.parse(PAGE_FILE.read_text())
    for node in ast.walk(tree):
        is_call = isinstance(node, ast.Call)
        if is_call and getattr(node.func, "attr", "") == "register_page":
            return {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
    return {}


def test_the_page_is_registered_at_savings_with_order_eight() -> None:
    """Check: the page is reachable from the navigation."""
    assert _page_settings() == {
        "path": "/savings",
        "name": "Savings projections",
        "order": 8,
        "menu_tab": "/investments",
        "menu_label": "Savings projections",
        "menu_icon": "savings",
        "in_side_bar": False,
    }


def test_a_typed_grid_edit_redraws_the_projection() -> None:
    """Check: found in the browser, both grid properties trigger a redraw.

    A typed edit changes the grid's rows in place, so `virtualRowData` alone never
    fires. `cellValueChanged` does, so `show_projection` must listen to it too.
    """
    source = PAGE_FILE.read_text()
    inputs_end = source.index("def show_projection(")

    assert 'savings_view.RESALE_GRID_ID, "virtualRowData"' in source[:inputs_end]
    assert 'savings_view.RESALE_GRID_ID, "cellValueChanged"' in source[:inputs_end]


# ---------- the chart ----------


def test_no_what_if_gives_history_and_baseline_only() -> None:
    """Check: with nothing changed, only the two standing lines are drawn."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000])
    )

    assert trace_names(figure) == ["History", "Baseline"]


def test_the_baseline_is_dashed_and_the_history_is_not() -> None:
    """Check: dashes tell the two neutral lines apart."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000])
    )

    baseline = trace_named(figure, "Baseline")
    history = trace_named(figure, "History")
    assert baseline.line.dash == theme.SAVINGS_BASELINE_DASH
    assert history.line.dash != theme.SAVINGS_BASELINE_DASH
    assert baseline.line.color == theme.SAVINGS_BASELINE_COLOR
    assert history.line.color == theme.SAVINGS_HISTORY_COLOR


def test_no_line_is_a_spline() -> None:
    """Check: a curve would suggest money moving in months when it doesn't."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000])
    )

    for trace in figure.data:
        assert trace.line.shape != "spline"


def test_heights_are_exact_and_blank_cells_are_skipped() -> None:
    """Check: `Decimal` heights, and each line only has the months it covers."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([12345, 1])
    )

    history = trace_named(figure, "History")
    baseline = trace_named(figure, "Baseline")
    assert list(history.x) == ["2026-01", "2026-02"]
    assert list(history.y) == [Decimal("123.45"), Decimal("123.46")]
    assert list(baseline.x) == ["2026-02", "2026-03", "2026-04"]
    assert list(baseline.y)[0] == Decimal("123.46")
    assert all(isinstance(height, Decimal) for height in baseline.y)


def test_hover_text_comes_from_format_money() -> None:
    """Check: the hover shows money text, not a chart-formatted number."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([123456, 0])
    )

    assert trace_named(figure, "History").hovertext[0] == "1,234.56 USD"


def test_the_x_axis_is_category() -> None:
    """Check: Plotly would otherwise read `2026-01` as a date and shift the points."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000])
    )

    assert figure.layout.xaxis.type == "category"


def test_an_empty_table_gives_the_no_history_message() -> None:
    """Check: a clear note and no chart error."""
    figure = savings_projection.build_savings_projection_figure(projection_table([]))

    assert len(figure.data) == 0
    assert figure.layout.annotations[0].text == savings_projection.NO_HISTORY_MESSAGE


# ---------- the sentences ----------


def test_baseline_text_holds_every_figure_and_the_span() -> None:
    """Check: saving, income, spending, month count, and span."""
    text = savings_view.baseline_text(baseline_with(19, 100000))

    assert "1,000.00 USD a month" in text
    assert "3,000.00" in text
    assert "2,000.00" in text
    assert "19 complete months" in text
    assert "December 2024" in text
    assert "June 2026" in text


def test_baseline_text_says_one_month_not_one_months() -> None:
    """Check: the singular reads correctly."""
    assert "1 complete month," in savings_view.baseline_text(baseline_with(1))


def test_baseline_text_with_no_history_says_so() -> None:
    """Check: no data gives plain wording, not zeros that look real."""
    text = savings_view.baseline_text(NO_HISTORY)

    assert "0.00" not in text
    assert "no" in text.lower()


@pytest.mark.parametrize(("months", "word"), [(1, "1 month"), (2, "2 months")])
def test_reliability_note_warns_under_three_months(months: int, word: str) -> None:
    """Check: it names N and calls the figure unreliable."""
    note = savings_view.reliability_note(baseline_with(months))

    assert word in note
    assert "unreliable" in note


@pytest.mark.parametrize("months", [0, projections.MINIMUM_RELIABLE_MONTHS, 19])
def test_reliability_note_is_empty_otherwise(months: int) -> None:
    """Check: silent at 3 or more, and at 0 the no-data message speaks instead."""
    assert savings_view.reliability_note(baseline_with(months)) == ""


def test_falling_note_appears_only_when_saving_is_negative() -> None:
    """Check: a falling line is said plainly, rather than hidden."""
    assert savings_view.falling_note(baseline_with(5, 100000)) == ""
    assert savings_view.falling_note(baseline_with(5, 0)) == ""

    note = savings_view.falling_note(baseline_with(5, -2500))

    assert "25.00 USD" in note
    assert "falls" in note


def test_partial_month_note_names_the_last_month_used() -> None:
    """Check: it says the current month is left out, and what was used instead."""
    note = savings_view.partial_month_note(baseline_with(19), TODAY)

    assert "November 2026" in note
    assert "June 2026" in note


def test_partial_month_note_with_no_history_is_empty() -> None:
    """Check: with no months used, there is no last month to name."""
    assert savings_view.partial_month_note(NO_HISTORY, TODAY) == ""


def test_horizon_text_says_above_the_start() -> None:
    """Check: the end point and its gain, with thousands commas."""
    ends = {
        "baseline_cents": LineEnd(9383207, 3632208),
        "what_if_cents": LineEnd(9383207, 3632208),
        "with_resale_cents": LineEnd(9383207, 3632208),
    }

    text = savings_view.horizon_text(ends, "USD")

    assert "93,832.07 USD" in text
    assert "36,322.08 USD above the start" in text


def test_horizon_text_says_below_the_start() -> None:
    """Check: a falling line reads as below, with no minus sign to misread."""
    ends = {
        "baseline_cents": LineEnd(-200000, -100000),
        "what_if_cents": LineEnd(-200000, -100000),
        "with_resale_cents": LineEnd(-200000, -100000),
    }

    text = savings_view.horizon_text(ends, "USD")

    assert "1,000.00 USD below the start" in text


def test_horizon_text_with_no_ends_is_empty() -> None:
    """Check: no history, so there is nothing to report."""
    assert savings_view.horizon_text({}, "USD") == ""


@pytest.mark.parametrize(
    "monthly_saved",
    [[], [100000], [-100000, -100000, -100000]],
    ids=["no data", "one month", "falling"],
)
def test_every_kind_of_history_gives_wording_and_no_error(
    monthly_saved: list[int],
) -> None:
    """Check: run the whole path from history to wording."""
    history = history_table(monthly_saved)
    baseline = projections.compute_baseline(history, "USD")
    table = projections.build_projection(
        history, baseline, Scenario(horizon_months=12), []
    )

    assert savings_view.baseline_text(baseline) != ""
    savings_view.reliability_note(baseline)
    savings_view.falling_note(baseline)
    savings_view.partial_month_note(baseline, TODAY)
    savings_view.horizon_text(projections.line_ends(table, baseline.start_cents), "USD")
    savings_projection.build_savings_projection_figure(table)


# ---------- what-if ----------


@pytest.mark.parametrize(
    ("adjusted", "change", "expected"),
    [
        (248342, -20000, "Monthly spending: 2,483.42 USD (down 200.00)"),
        (278342, 10000, "Monthly spending: 2,783.42 USD (up 100.00)"),
        (268342, 0, "Monthly spending: 2,683.42 USD (no change)"),
        (368342, 100000, "Monthly spending: 3,683.42 USD (up 1,000.00)"),
    ],
)
def test_slider_label(adjusted: int, change: int, expected: str) -> None:
    """Check: the label states the result and the change, in plain words."""
    assert (
        savings_view.slider_label("Monthly spending", adjusted, change, "USD")
        == expected
    )


def test_slider_marks_show_both_ends_and_no_change() -> None:
    """Check: three readable marks, with 0 labeled as no change."""
    assert savings_view.slider_marks(-2650, 2700) == {
        -2650: "-2,650",
        0: "no change",
        2700: "+2,700",
    }


def test_slider_marks_when_the_lowest_is_zero() -> None:
    """Check: a low end of 0 doesn't get a second, confusing mark."""
    assert savings_view.slider_marks(0, 1000) == {0: "no change", 1000: "+1,000"}


def test_the_what_if_line_appears_only_when_it_differs() -> None:
    """Check: it comes in beside the baseline, which stays visible."""
    changed = Scenario(horizon_months=2, spending_change_cents=-20000)
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000], changed)
    )

    assert trace_names(figure) == ["History", "Baseline", "What-if"]
    what_if = trace_named(figure, "What-if")
    assert what_if.line.color == theme.SAVINGS_WHAT_IF_COLOR
    assert what_if.line.shape != "spline"
    # 2,000.00 so far, plus 2 months at 1,200.00 (1,000.00 + 200.00 less spending).
    assert list(what_if.y)[-1] == Decimal("4400.00")


def test_changes_that_cancel_out_draw_no_what_if_line() -> None:
    """Check: income and spending both up 100.00 leaves the same line."""
    cancelled = Scenario(
        horizon_months=2, income_change_cents=10000, spending_change_cents=10000
    )
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000], cancelled)
    )

    assert trace_names(figure) == ["History", "Baseline"]


def test_horizon_text_reports_the_what_if_end_when_it_differs() -> None:
    """Check: one sentence for each line that goes somewhere different."""
    ends = {
        "baseline_cents": LineEnd(9383207, 3632208),
        "what_if_cents": LineEnd(9623207, 3872208),
        "with_resale_cents": LineEnd(9623207, 3872208),
    }

    text = savings_view.horizon_text(ends, "USD")

    assert "Baseline ends at 93,832.07 USD" in text
    assert "What-if ends at 96,232.07 USD, 38,722.08 USD above the start" in text


# ---------- the horizon ----------


def test_horizon_choices_hold_every_length_with_a_readable_label() -> None:
    """Check: 6 months and 1, 2, 5, and 10 years, including the default."""
    choices = savings_view.HORIZON_CHOICES

    assert [choice["value"] for choice in choices] == [6, 12, 24, 60, 120]
    assert [choice["label"] for choice in choices] == [
        "6 months",
        "1 year",
        "2 years",
        "5 years",
        "10 years",
    ]
    assert savings_view.DEFAULT_HORIZON_MONTHS in [c["value"] for c in choices]


def test_the_notes_say_which_months_are_used() -> None:
    """Check: the bar is gone, so no note says the date boxes do nothing."""
    notes = savings_view.info_notes(baseline_with(19), TODAY)

    assert savings_view.MONTHS_USED_NOTE in notes
    assert not any("date range" in str(note) for note in notes)
    assert not any("account balances" in str(note) for note in notes)


# ---------- resale ----------

ESTIMATE_COLUMNS = ["item_id", "name", "currency", "estimate_cents", "estimate_note"]


def estimates_table(rows: list[list]) -> pd.DataFrame:
    """Helper: a table shaped like `queries.get_held_item_estimates`."""
    frame = pd.DataFrame(rows, columns=ESTIMATE_COLUMNS, dtype=object)
    return frame.astype({"item_id": "int64", "estimate_cents": "Int64"})


def resale_projection(amount_cents: int = 300000) -> pd.DataFrame:
    """Helper: a projection with one held item landing in the last month."""
    history = history_table([100000, 100000])
    baseline = projections.compute_baseline(history, "USD")
    choice = ResaleChoice(1, "Van", amount_cents, "2026-04", projections.INCLUDED)
    return projections.build_projection(
        history, baseline, Scenario(horizon_months=2), [choice]
    )


def test_the_with_resale_line_is_fourth_and_straight() -> None:
    """Check: its own line, as a step rather than a curve."""
    figure = savings_projection.build_savings_projection_figure(resale_projection())

    assert trace_names(figure)[-1] == "With resale"
    line = trace_named(figure, "With resale")
    assert line.line.color == theme.SAVINGS_WITH_RESALE_COLOR
    assert line.line.shape == "linear"
    assert list(line.y)[-1] == Decimal("7000.00")


def test_the_with_resale_line_appears_only_when_it_differs() -> None:
    """Check: with nothing included, the line isn't drawn."""
    figure = savings_projection.build_savings_projection_figure(
        projection_table([100000, 100000])
    )

    assert "With resale" not in trace_names(figure)


def test_horizon_text_reports_the_resale_end_when_it_differs() -> None:
    """Check: its own sentence, so it can't be mistaken for monthly saving."""
    ends = {
        "baseline_cents": LineEnd(100000, 50000),
        "what_if_cents": LineEnd(100000, 50000),
        "with_resale_cents": LineEnd(400000, 350000),
    }

    text = savings_view.horizon_text(ends, "USD")

    assert "What-if" not in text
    assert "With resale ends at 4,000.00 USD, 3,500.00 USD above the start" in text


def test_resale_rows_are_safe_to_send_to_the_browser() -> None:
    """Check: a missing estimate is None, never `pd.NA`, which can't become JSON."""
    table = estimates_table(
        [
            [1, "Bike", "USD", None, projections.NO_ESTIMATE],
            [2, "Couch", "USD", None, projections.NO_RATE],
            [3, "Van", "USD", 300000, projections.ESTIMATED],
        ]
    )

    rows = savings_view.resale_rows(table)

    assert rows[0]["estimate_cents"] is None
    assert type(rows[2]["estimate_cents"]) is int
    assert type(rows[0]["item_id"]) is int
    json.dumps(rows)


def test_resale_rows_have_a_key_blank_typed_cells_and_readable_estimates() -> None:
    """Check: the amount, "no estimate", or "no exchange rate", never "no rate"."""
    table = estimates_table(
        [
            [1, "Bike", "USD", None, projections.NO_ESTIMATE],
            [2, "Couch", "USD", None, projections.NO_RATE],
            [3, "Van", "USD", 300000, projections.ESTIMATED],
        ]
    )

    rows = savings_view.resale_rows(table)

    assert [row["row_key"] for row in rows] == ["1", "2", "3"]
    assert [row["estimate_text"] for row in rows] == [
        "no estimate",
        "no exchange rate",
        "3,000.00 USD",
    ]
    for row in rows:
        assert row["override_text"] == ""
        assert row["sale_month_text"] == ""


def test_only_the_override_and_sale_month_can_be_edited() -> None:
    """Check: the rest of the grid is read-only."""
    editable = [
        column["field"]
        for column in savings_view.RESALE_COLUMNS
        if column.get("editable")
    ]

    assert editable == ["override_text", "sale_month_text"]


def test_resale_summary_names_each_kind_of_item() -> None:
    """Check: included and "no estimate" items, and the ones not counted."""
    choices = [
        ResaleChoice(1, "Van", 300000, "2027-06", projections.INCLUDED),
        ResaleChoice(2, "Bike", None, None, projections.NO_ESTIMATE),
        ResaleChoice(3, "Couch", None, None, projections.NO_RATE),
        ResaleChoice(4, "Boat", 5000, None, projections.OUTSIDE_PROJECTION),
        ResaleChoice(5, "Tent", None, None, projections.UNREADABLE),
    ]

    text = savings_view.resale_summary(choices, "USD")

    assert "Van 3,000.00 USD in June 2027" in text
    assert "no estimate: Bike" in text
    assert "no exchange rate: Couch" in text
    assert "outside this projection: Boat" in text
    assert "can't be read: Tent" in text


def test_resale_summary_leaves_out_kinds_with_no_items() -> None:
    """Check: only what applies is mentioned."""
    choices = [ResaleChoice(1, "Van", 300000, "2027-06", projections.INCLUDED)]

    text = savings_view.resale_summary(choices, "USD")

    assert "no estimate" not in text
    assert "outside" not in text


def test_resale_summary_with_no_held_items_says_so() -> None:
    """Check: the switch is on, but there is nothing to list."""
    assert savings_view.resale_summary([], "USD") == savings_view.NO_HELD_ITEMS_TEXT


# ---------- accounts whose data is out of date ----------


def test_stale_account_note_names_each_account_and_its_date() -> None:
    """Check: one line that says which data stops early, and why that matters."""
    behind = pd.DataFrame(
        [
            {"name": "Late card", "current_through": "2026-03-18"},
            {"name": "Old savings", "current_through": "2025-12-31"},
        ]
    )

    note = savings_view.stale_account_note(behind)

    assert "Late card (through 2026-03-18)" in note
    assert "Old savings (through 2025-12-31)" in note
    assert "baseline" in note


def test_stale_account_note_is_empty_with_nothing_behind() -> None:
    """Check: no warning when every account is up to date."""
    empty = pd.DataFrame(columns=["name", "current_through"])

    assert savings_view.stale_account_note(empty) == ""
