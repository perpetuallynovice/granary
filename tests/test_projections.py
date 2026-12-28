"""Tests for the savings projection math (invented numbers, no database).

Every expected figure is worked out by hand in whole cents. The tables here are
built by hand too, because `finance/projections.py` never reads the database.
"""

import dataclasses

import numpy as np
import pandas as pd
import pytest

from finance import projections
from finance.projections import Baseline, LineEnd, ResaleChoice, Scenario

HISTORY_COLUMNS = [
    "month",
    "currency",
    "spent_cents",
    "earned_cents",
    "saved_cents",
    "rows_left_out",
]
PROJECTION_COLUMNS = [
    "month",
    "currency",
    "history_cents",
    "baseline_cents",
    "what_if_cents",
    "with_resale_cents",
]


def history_table(
    months_and_amounts: list[tuple[str, int, int]], rows_left_out: int = 0
) -> pd.DataFrame:
    """Helper: build a history table shaped like `get_saving_history`.

    Args:
        months_and_amounts: One `(month, spent cents, earned cents)` per month.
        rows_left_out: The left-out count to put on every month.

    Returns:
        The table, with `saved_cents` worked out as earned minus spent.
    """
    rows = []
    for month, spent, earned in months_and_amounts:
        rows.append([month, "USD", spent, earned, earned - spent, rows_left_out])
    return pd.DataFrame(rows, columns=HISTORY_COLUMNS)


def steady_history(monthly_saving_cents: int = 100000, months: int = 3) -> pd.DataFrame:
    """Helper: months from 2026-01 on, saving the same amount each month."""
    rows = []
    for number in range(1, months + 1):
        rows.append((f"2026-{number:02d}", 0, monthly_saving_cents))
    return history_table(rows)


def project(history: pd.DataFrame, scenario: Scenario, choices: list | None = None):
    """Helper: work out the baseline, then the projection table."""
    baseline = projections.compute_baseline(history, "USD")
    return projections.build_projection(history, baseline, scenario, choices or [])


def column_values(table: pd.DataFrame, column: str) -> list:
    """Helper: a column as plain Python values, with None for a blank."""
    values = []
    for value in table[column]:
        values.append(None if pd.isna(value) else int(value))
    return values


# ---------- the baseline ----------


def test_baseline_averages_saving_income_and_spending() -> None:
    """Check: three months of known figures give their exact averages."""
    history = history_table(
        [("2026-01", 200000, 300000), ("2026-02", 200000, 300000)], rows_left_out=2
    )

    baseline = projections.compute_baseline(history, "USD")

    assert baseline == Baseline(
        currency="USD",
        months_used=2,
        first_month="2026-01",
        last_month="2026-02",
        start_cents=200000,
        monthly_income_cents=300000,
        monthly_spending_cents=200000,
        monthly_saving_cents=100000,
        rows_left_out=4,
    )


def test_baseline_rounds_odd_cents_to_one_whole_figure() -> None:
    """Check: 100.00 saved over 3 months is 33.33 a month."""
    history = history_table(
        [("2026-01", 0, 10000), ("2026-02", 0, 0), ("2026-03", 0, 0)]
    )

    baseline = projections.compute_baseline(history, "USD")

    assert baseline.monthly_saving_cents == 3333
    assert baseline.start_cents == 10000


@pytest.mark.parametrize(
    ("total_saved", "expected"),
    [(5, 3), (-5, -3), (3, 2), (-3, -2), (1, 1), (-1, -1)],
)
def test_baseline_rounds_an_exact_half_cent_away_from_zero(
    total_saved: int, expected: int
) -> None:
    """Check: the project's one rounding rule, over 2 months, both signs."""
    history = history_table(
        [("2026-01", max(0, -total_saved), max(0, total_saved)), ("2026-02", 0, 0)]
    )

    baseline = projections.compute_baseline(history, "USD")

    assert baseline.monthly_saving_cents == expected


def test_a_negative_month_pulls_the_average_down() -> None:
    """Check: a month of overspending isn't skipped."""
    history = history_table(
        [("2026-01", 0, 100000), ("2026-02", 40000, 0), ("2026-03", 0, 0)]
    )

    baseline = projections.compute_baseline(history, "USD")

    assert baseline.monthly_saving_cents == 20000
    assert baseline.start_cents == 60000


@pytest.mark.parametrize(
    "rows",
    [
        [("2026-01", 3333, 10000), ("2026-02", 3334, 10001), ("2026-03", 1, 2)],
        [("2026-01", 99999, 1), ("2026-02", 1, 0)],
        [("2026-01", 7, 0), ("2026-02", 0, 0), ("2026-03", 0, 11)],
    ],
)
def test_the_three_monthly_figures_always_subtract_exactly(rows: list) -> None:
    """Check: awkward totals still give income - spending == saving."""
    baseline = projections.compute_baseline(history_table(rows), "USD")

    assert (
        baseline.monthly_income_cents - baseline.monthly_spending_cents
        == baseline.monthly_saving_cents
    )


def test_an_empty_history_gives_a_baseline_of_zeros() -> None:
    """Check: zero history, all amounts 0 and both months None."""
    baseline = projections.compute_baseline(history_table([]), "NZD")

    assert baseline == Baseline("NZD", 0, None, None, 0, 0, 0, 0, 0)


def test_the_baseline_holds_plain_ints_not_numpy_numbers() -> None:
    """Check: values read from pandas are wrapped in int()."""
    baseline = projections.compute_baseline(steady_history(), "USD")

    for value in (
        baseline.start_cents,
        baseline.monthly_income_cents,
        baseline.monthly_spending_cents,
        baseline.monthly_saving_cents,
        baseline.rows_left_out,
    ):
        assert type(value) is int


# ---------- the projected months ----------


def test_projected_months_cross_a_year_end() -> None:
    """Check: 3 months after 2026-11 run into the next year."""
    history = history_table([("2026-11", 0, 100)])
    baseline = projections.compute_baseline(history, "USD")

    assert projections.projected_months(baseline, 3) == [
        "2026-12",
        "2027-01",
        "2027-02",
    ]


def test_projected_months_with_no_history_is_empty() -> None:
    """Check: there is nothing to continue from."""
    baseline = projections.compute_baseline(history_table([]), "USD")

    assert projections.projected_months(baseline, 12) == []


# ---------- the projection table ----------


def test_the_projection_ends_at_saving_times_months() -> None:
    """Check: 1,000.00 a month for 12 months is 12,000.00 more."""
    history = steady_history(100000, months=3)

    table = project(history, Scenario(horizon_months=12))

    assert int(table["baseline_cents"].iloc[-1]) == 300000 + 1200000
    assert table["month"].iloc[-1] == "2027-03"


def test_history_rows_hold_a_running_total_and_blank_projected_columns() -> None:
    """Check: each month adds its own saving; the projected columns stay blank."""
    history = history_table(
        [("2026-01", 0, 1000), ("2026-02", 700, 0), ("2026-03", 0, 200)]
    )

    table = project(history, Scenario(horizon_months=2))

    assert column_values(table, "history_cents") == [1000, 300, 500, None, None]
    assert column_values(table, "baseline_cents")[:2] == [None, None]
    assert column_values(table, "what_if_cents")[:2] == [None, None]
    assert column_values(table, "with_resale_cents")[:2] == [None, None]


def test_the_last_history_month_joins_all_four_lines() -> None:
    """Check: it holds all four values, so the lines meet with no gap."""
    table = project(steady_history(100000, months=2), Scenario(horizon_months=1))

    joined = table[table["month"] == "2026-02"].iloc[0]

    assert int(joined["history_cents"]) == 200000
    assert int(joined["baseline_cents"]) == 200000
    assert int(joined["what_if_cents"]) == 200000
    assert int(joined["with_resale_cents"]) == 200000


def test_every_monthly_step_is_the_same_whole_cents() -> None:
    """Check: the sum of the monthly steps equals the total exactly."""
    history = history_table(
        [("2026-01", 0, 10000), ("2026-02", 0, 0), ("2026-03", 0, 0)]
    )

    table = project(history, Scenario(horizon_months=12))

    line = [value for value in column_values(table, "baseline_cents") if value]
    steps = [later - earlier for earlier, later in zip(line, line[1:], strict=False)]
    assert steps == [3333] * 12
    assert line[-1] - line[0] == sum(steps) == 39996


def test_the_amount_columns_are_nullable_whole_numbers() -> None:
    """Check: `Int64` columns read back as whole numbers, never floats."""
    table = project(steady_history(), Scenario(horizon_months=2))

    for column in PROJECTION_COLUMNS[2:]:
        assert str(table[column].dtype) == "Int64"
        for value in table[column].dropna():
            assert not isinstance(value, float)


def test_an_empty_history_gives_an_empty_table_with_every_column() -> None:
    """Check: no history means nothing to draw, and no error."""
    table = project(history_table([]), Scenario(horizon_months=12))

    assert table.empty
    assert list(table.columns) == PROJECTION_COLUMNS


# ---------- where each line ends ----------


def test_line_ends_give_each_lines_end_and_change() -> None:
    """Check: the end point and its change from the start, as plain ints."""
    table = project(steady_history(100000, months=3), Scenario(horizon_months=12))

    ends = projections.line_ends(table, 300000)

    assert ends["baseline_cents"] == LineEnd(1500000, 1200000)
    assert type(ends["baseline_cents"].end_cents) is int
    assert type(ends["baseline_cents"].change_cents) is int
    assert set(ends) == {"baseline_cents", "what_if_cents", "with_resale_cents"}


def test_line_ends_handle_a_line_ending_below_the_start() -> None:
    """Check: a falling baseline gives a negative change."""
    history = history_table([("2026-01", 50000, 0), ("2026-02", 50000, 0)])

    table = project(history, Scenario(horizon_months=2))
    ends = projections.line_ends(table, -100000)

    assert ends["baseline_cents"] == LineEnd(-200000, -100000)


def test_line_ends_of_an_empty_table_is_an_empty_dict() -> None:
    """Check: no table, no ends, and no error."""
    table = project(history_table([]), Scenario(horizon_months=12))

    assert projections.line_ends(table, 0) == {}


# ---------- what-if changes ----------


def test_lower_spending_gains_that_much_each_month() -> None:
    """Check: spending down 200.00 gains exactly 200.00 a month."""
    scenario = Scenario(horizon_months=3, spending_change_cents=-20000)

    table = project(steady_history(100000), scenario)

    gaps = []
    for what_if, baseline in zip(
        column_values(table, "what_if_cents"),
        column_values(table, "baseline_cents"),
        strict=True,
    ):
        if baseline is not None:
            gaps.append(what_if - baseline)
    assert gaps == [0, 20000, 40000, 60000]


def test_higher_income_gains_that_much_each_month() -> None:
    """Check: income up 100.00 gains 100.00 a month."""
    scenario = Scenario(horizon_months=2, income_change_cents=10000)

    table = project(steady_history(100000), scenario)

    assert int(table["what_if_cents"].iloc[-1]) == 300000 + 2 * 110000
    assert int(table["baseline_cents"].iloc[-1]) == 300000 + 2 * 100000


def test_income_and_spending_changes_add_together() -> None:
    """Check: up 100.00 and spending down 200.00 is 300.00 a month better."""
    scenario = Scenario(
        horizon_months=12, income_change_cents=10000, spending_change_cents=-20000
    )

    table = project(steady_history(100000), scenario)

    gap = int(table["what_if_cents"].iloc[-1]) - int(table["baseline_cents"].iloc[-1])
    assert gap == 12 * 30000


def test_a_one_off_lands_once_and_stays() -> None:
    """Check: added in the first projected month, and in every later month."""
    scenario = Scenario(horizon_months=3, one_off_cents=50000)

    table = project(steady_history(100000), scenario)

    what_if = column_values(table, "what_if_cents")
    baseline = column_values(table, "baseline_cents")
    gaps = [what_if[index] - baseline[index] for index in range(3, 6)]
    assert gaps == [50000, 50000, 50000]
    # The joined month is still the start, so the step falls in the first month.
    assert what_if[2] == baseline[2] == 300000


def test_a_negative_one_off_lowers_the_line() -> None:
    """Check: a big expense pulls the line down by exactly that amount."""
    scenario = Scenario(horizon_months=2, one_off_cents=-100000)

    table = project(steady_history(100000), scenario)

    gap = int(table["what_if_cents"].iloc[-1]) - int(table["baseline_cents"].iloc[-1])
    assert gap == -100000


def test_an_all_zero_scenario_equals_the_baseline_in_every_row() -> None:
    """Check: at 0 the what-if line matches the baseline to the cent."""
    table = project(steady_history(33333), Scenario(horizon_months=12))

    assert column_values(table, "what_if_cents") == column_values(
        table, "baseline_cents"
    )


# ---------- the horizon ----------


@pytest.mark.parametrize("horizon", [6, 12, 24, 60, 120])
def test_each_horizon_gives_that_many_projected_rows(horizon: int) -> None:
    """Check: 3 history months plus exactly the chosen number of future months."""
    table = project(steady_history(100000, months=3), Scenario(horizon_months=horizon))

    assert len(table) == 3 + horizon
    assert table["history_cents"].isna().sum() == horizon


def test_a_five_year_horizon_ends_five_years_on() -> None:
    """Check: 60 months from 2026-06 ends in 2031-06 at start + 60 x saving."""
    history = steady_history(100000, months=6)

    table = project(history, Scenario(horizon_months=60))

    assert table["month"].iloc[-1] == "2031-06"
    assert int(table["baseline_cents"].iloc[-1]) == 600000 + 60 * 100000


def test_changing_the_horizon_leaves_the_baseline_alone() -> None:
    """Check: the horizon reaches `build_projection` only, never the average."""
    history = steady_history(33333, months=7)
    before = projections.compute_baseline(history, "USD")

    project(history, Scenario(horizon_months=120))

    assert projections.compute_baseline(history, "USD") == before


# ---------- reading the typed one-off ----------


@pytest.mark.parametrize("text", ["", "   ", None])
def test_a_blank_one_off_is_zero_with_no_problem(text: str | None) -> None:
    """Check: leaving the box empty is not a mistake."""
    assert projections.read_one_off(text) == (0, None)


@pytest.mark.parametrize(
    ("text", "cents"),
    [("-1000", -100000), ("3,000.00", 300000), ("0.07", 7), (" 12.5 ", 1250)],
)
def test_a_readable_one_off_gives_exact_cents(text: str, cents: int) -> None:
    """Check: typed money is read exactly, and may be negative."""
    assert projections.read_one_off(text) == (cents, None)


@pytest.mark.parametrize("text", ["abc", "1.234", "1e5", "100000000000.01"])
def test_an_unreadable_one_off_counts_as_zero_and_says_so(text: str) -> None:
    """Check: a typo never moves the line without a message."""
    cents, problem = projections.read_one_off(text)

    assert cents == 0
    assert problem


def test_the_largest_one_off_in_either_direction_is_allowed() -> None:
    """Check: exactly the limit is fine; only beyond it is refused."""
    assert projections.read_one_off("100000000000") == (
        projections.MAXIMUM_TYPED_CENTS,
        None,
    )
    assert projections.read_one_off("-100000000000") == (
        -projections.MAXIMUM_TYPED_CENTS,
        None,
    )
    assert projections.read_one_off("-100000000000.01")[0] == 0


# ---------- the sliders ----------


@pytest.mark.parametrize(
    ("average_cents", "limits"),
    [
        (268342, (-2650, 2700)),
        (571026, (-5700, 5750)),
        (0, (0, 1000)),
        (10000, (-100, 1000)),
        (5000, (-50, 1000)),
        (4999, (0, 1000)),
    ],
)
def test_slider_limits(average_cents: int, limits: tuple[int, int]) -> None:
    """Check: down to about 0 and up to about double, on whole steps."""
    assert projections.slider_limits(average_cents) == limits


def test_slider_limits_of_a_negative_average() -> None:
    """Check: the lowest value is never above 0, and the range is still usable."""
    lowest, highest = projections.slider_limits(-50000)

    assert lowest == 0
    assert highest >= projections.MINIMUM_SLIDER_RANGE_UNITS


def test_slider_limits_are_plain_ints_on_whole_steps() -> None:
    """Check: the browser gets whole numbers that land exactly on a step."""
    lowest, highest = projections.slider_limits(268342)

    assert type(lowest) is int and type(highest) is int
    assert lowest % projections.SLIDER_STEP_UNITS == 0
    assert highest % projections.SLIDER_STEP_UNITS == 0


def test_change_to_cents_turns_whole_units_into_cents() -> None:
    """Check: a slider position of 200 is 200.00."""
    assert projections.change_to_cents(200) == 20000
    assert projections.change_to_cents(-50) == -5000


def test_change_to_cents_refuses_a_float() -> None:
    """Check: a float from the browser fails loudly."""
    with pytest.raises(TypeError):
        projections.change_to_cents(200.0)


def test_adjusted_monthly_cents() -> None:
    """Check: the monthly amount after a slider's change."""
    assert projections.adjusted_monthly_cents(268342, -20000) == 248342


@pytest.mark.parametrize(
    ("value", "kept"), [(0, 0), (-500, -100), (2000, 1000), (-100, -100)]
)
def test_keep_inside_limits(value: int, kept: int) -> None:
    """Check: a position outside a new range moves to its nearest end."""
    assert projections.keep_inside_limits(value, -100, 1000) == kept


# ---------- reading the resale choices ----------

MONTHS = ["2026-07", "2026-08", "2026-09"]


def held_row(
    estimate_cents: int | None = 300000,
    estimate_note: str = projections.ESTIMATED,
    override_text: str | None = "",
    sale_month_text: str | None = "",
) -> dict:
    """Helper: one row of the resale grid, for an invented item."""
    return {
        "item_id": 7,
        "name": "Van",
        "estimate_cents": estimate_cents,
        "estimate_note": estimate_note,
        "override_text": override_text,
        "sale_month_text": sale_month_text,
    }


def read_one(row: dict, months: list[str] = MONTHS) -> ResaleChoice:
    """Helper: read a single grid row."""
    choices = projections.read_resale_choices([row], months)
    assert len(choices) == 1
    return choices[0]


def test_a_blank_sale_month_is_the_last_projected_month() -> None:
    """Check: the end of the horizon is the default."""
    assert read_one(held_row()) == ResaleChoice(
        7, "Van", 300000, "2026-09", projections.INCLUDED
    )


def test_a_valid_sale_month_is_used() -> None:
    """Check: the money lands in the month that was typed."""
    choice = read_one(held_row(sale_month_text=" 2026-08 "))

    assert choice.sale_month == "2026-08"
    assert choice.outcome == projections.INCLUDED


@pytest.mark.parametrize("month", ["2026-06", "2040-01"], ids=["past", "future"])
def test_a_month_outside_the_projection_is_not_counted(month: str) -> None:
    """Check: so the on and off gap stays the sum of what's included."""
    choice = read_one(held_row(sale_month_text=month))

    assert choice.outcome == projections.OUTSIDE_PROJECTION
    assert choice.sale_month is None
    assert choice.amount_cents == 300000


@pytest.mark.parametrize("month", ["2026-13", "2026-00", "abc", "2026-8", "202608"])
def test_an_unreadable_sale_month_is_not_counted(month: str) -> None:
    """Check: a typo counts as nothing, and the page names the item."""
    choice = read_one(held_row(sale_month_text=month))

    assert choice.outcome == projections.UNREADABLE
    assert choice.sale_month is None


@pytest.mark.parametrize("override", ["-5", "abc", "1.234", "100000000000.01"], ids=str)
def test_a_bad_override_is_not_counted(override: str) -> None:
    """Check: negative, unreadable, or too large are all unreadable."""
    choice = read_one(held_row(override_text=override))

    assert choice.outcome == projections.UNREADABLE
    assert choice.amount_cents is None


def test_an_override_wins_over_an_estimate() -> None:
    """Check: what somebody typed beats the stored estimate."""
    choice = read_one(held_row(override_text="5,000.50"))

    assert choice.amount_cents == 500050
    assert choice.outcome == projections.INCLUDED


@pytest.mark.parametrize("note", [projections.NO_ESTIMATE, projections.NO_RATE])
def test_an_override_counts_with_no_usable_estimate(note: str) -> None:
    """Check: typing an amount gets around a missing estimate or rate."""
    choice = read_one(held_row(None, note, override_text="100"))

    assert choice.amount_cents == 10000
    assert choice.outcome == projections.INCLUDED


@pytest.mark.parametrize("note", [projections.NO_ESTIMATE, projections.NO_RATE])
def test_neither_override_nor_estimate_keeps_the_note(note: str) -> None:
    """Check: listed with its reason, and adding nothing."""
    choice = read_one(held_row(None, note))

    assert choice == ResaleChoice(7, "Van", None, None, note)


def test_none_cells_count_as_blank() -> None:
    """Check: a cell cleared in the grid can arrive as None."""
    choice = read_one(held_row(override_text=None, sale_month_text=None))

    assert choice.amount_cents == 300000
    assert choice.sale_month == "2026-09"


@pytest.mark.parametrize(
    "row",
    [
        held_row(),
        held_row(sale_month_text="2026-08"),
        held_row(None, projections.NO_ESTIMATE, override_text="100"),
    ],
    ids=["estimate", "month typed", "override"],
)
def test_no_projected_months_puts_a_countable_item_outside(row: dict) -> None:
    """Check: with no history there is no month for the money to land in."""
    choice = read_one(row, months=[])

    assert choice.outcome == projections.OUTSIDE_PROJECTION
    assert choice.sale_month is None


def test_no_projected_months_keeps_the_note_of_an_item_with_no_amount() -> None:
    """Check: with no months and no amount, the item still says why it adds nothing."""
    choice = read_one(held_row(None, projections.NO_ESTIMATE), months=[])

    assert choice.outcome == projections.NO_ESTIMATE


def test_no_rows_gives_no_choices() -> None:
    """Check: no held items, and no error."""
    assert projections.read_resale_choices([], MONTHS) == []


# ---------- resale in the projection ----------


def included(amount_cents: int, sale_month: str) -> ResaleChoice:
    """Helper: a held item that counts."""
    return ResaleChoice(1, "Van", amount_cents, sale_month, projections.INCLUDED)


def test_an_included_item_steps_up_at_its_sale_month_and_not_before() -> None:
    """Check: added once, as its own step."""
    table = project(
        steady_history(100000, months=2),
        Scenario(horizon_months=3),
        [included(300000, "2026-04")],
    )

    gaps = {}
    for row in table.to_dict("records"):
        if not pd.isna(row["what_if_cents"]):
            gaps[row["month"]] = int(row["with_resale_cents"] - row["what_if_cents"])
    assert gaps == {"2026-02": 0, "2026-03": 0, "2026-04": 300000, "2026-05": 300000}


def test_the_last_row_gap_is_exactly_the_sum_of_included_amounts() -> None:
    """Check: including odd cents."""
    choices = [included(100001, "2026-03"), included(33333, "2026-04")]

    table = project(steady_history(), Scenario(horizon_months=12), choices)

    gap = int(table["with_resale_cents"].iloc[-1]) - int(
        table["what_if_cents"].iloc[-1]
    )
    assert gap == 133334


@pytest.mark.parametrize(
    "outcome",
    [
        projections.NO_ESTIMATE,
        projections.NO_RATE,
        projections.OUTSIDE_PROJECTION,
        projections.UNREADABLE,
    ],
)
def test_an_item_not_included_adds_nothing(outcome: str) -> None:
    """Check: only `INCLUDED` adds money, whatever else the choice holds."""
    choice = ResaleChoice(1, "Van", 300000, "2026-05", outcome)

    table = project(steady_history(), Scenario(horizon_months=12), [choice])

    assert column_values(table, "with_resale_cents") == column_values(
        table, "what_if_cents"
    )


def test_no_choices_makes_with_resale_equal_what_if() -> None:
    """Check: with the switch off, the two lines are the same in every row."""
    scenario = Scenario(horizon_months=4, income_change_cents=5000, one_off_cents=7)

    table = project(steady_history(), scenario, [])

    assert column_values(table, "with_resale_cents") == column_values(
        table, "what_if_cents"
    )


def test_resale_builds_on_the_what_if_line() -> None:
    """Check: both changes show at the end, each exactly its own size."""
    scenario = Scenario(horizon_months=2, spending_change_cents=-10000)

    table = project(steady_history(100000), scenario, [included(5000, "2026-04")])

    assert int(table["baseline_cents"].iloc[-1]) == 300000 + 200000
    assert int(table["what_if_cents"].iloc[-1]) == 300000 + 220000
    assert int(table["with_resale_cents"].iloc[-1]) == 300000 + 225000


# ---------- very large values ----------


def test_the_largest_values_stay_exact_whole_numbers() -> None:
    """Check: amounts floats can't hold exactly.

    The largest one-off is 10**13 cents. Summed with several resale items and 120
    months of the highest slider values, the totals go beyond what a float stores
    exactly, so a single float along the way would change these last digits.
    """
    history = history_table([("2026-01", 0, 571027), ("2026-02", 268343, 0)])
    baseline = projections.compute_baseline(history, "USD")
    _, income_high = projections.slider_limits(baseline.monthly_income_cents)
    spending_low, _ = projections.slider_limits(baseline.monthly_spending_cents)
    income_change = projections.change_to_cents(income_high)
    spending_change = projections.change_to_cents(spending_low)
    one_off = projections.MAXIMUM_TYPED_CENTS
    scenario = Scenario(120, income_change, spending_change, one_off)
    months = projections.projected_months(baseline, 120)
    rows = [
        held_row(override_text="100000000000", sale_month_text=months[0]),
        held_row(override_text="99999999999.99", sale_month_text=months[59]),
        held_row(override_text="0.01"),
    ]
    choices = projections.read_resale_choices(rows, months)

    table = projections.build_projection(history, baseline, scenario, choices)

    monthly = baseline.monthly_saving_cents + income_change - spending_change
    expected_what_if = baseline.start_cents + 120 * monthly + one_off
    expected_resale = expected_what_if + 10**13 + (10**13 - 1) + 1
    assert len(table) == 2 + 120
    assert int(table["what_if_cents"].iloc[-1]) == expected_what_if
    assert int(table["with_resale_cents"].iloc[-1]) == expected_resale
    for column in projections.AMOUNT_COLUMNS:
        assert str(table[column].dtype) == "Int64"


# ---------- the shared types ----------


def test_scenario_amounts_default_to_zero() -> None:
    """Check: a scenario with only a horizon changes nothing."""
    scenario = Scenario(horizon_months=12)

    assert scenario.income_change_cents == 0
    assert scenario.spending_change_cents == 0
    assert scenario.one_off_cents == 0
    assert scenario.horizon_months == 12


@pytest.mark.parametrize(
    "field", ["income_change_cents", "spending_change_cents", "one_off_cents"]
)
@pytest.mark.parametrize("bad_amount", [200.0, np.int64(200)])
def test_scenario_refuses_anything_but_a_plain_int(
    field: str, bad_amount: object
) -> None:
    """Check: a float or a numpy integer is refused, never used as money."""
    with pytest.raises(TypeError):
        Scenario(horizon_months=12, **{field: bad_amount})


@pytest.mark.parametrize("horizon", [0, -1])
def test_scenario_refuses_a_horizon_under_one(horizon: int) -> None:
    """Check: a projection needs at least one month."""
    with pytest.raises(ValueError):
        Scenario(horizon_months=horizon)


def test_scenario_refuses_a_horizon_that_is_not_a_whole_number() -> None:
    """Check: 12.0 months is refused rather than quietly accepted."""
    with pytest.raises(TypeError):
        Scenario(horizon_months=12.0)


def test_the_shared_types_are_frozen() -> None:
    """Check: none of the three can be changed after it is created."""
    baseline = Baseline("USD", 0, None, None, 0, 0, 0, 0, 0)
    scenario = Scenario(horizon_months=12)
    choice = ResaleChoice(1, "Van", 300000, "2026-12", projections.INCLUDED)

    with pytest.raises(dataclasses.FrozenInstanceError):
        baseline.months_used = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        scenario.one_off_cents = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        choice.amount_cents = 1
