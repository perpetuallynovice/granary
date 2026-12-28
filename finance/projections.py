"""The math behind the Savings projections page. Nothing here touches the database.

What it answers: "if we keep saving what we have been saving, where will we be?"
It also works out how a change ("what if we spent 200 less a month?") moves that
answer.

How it fits the app: `queries.get_saving_history` reads each month's figures from
the database and hands them over as a table. This module turns that table into
one monthly average and a table of projected months, and `app/` draws the result.
Keeping the math away from the database means every money case can be tested with
a small table typed by hand.

A worked example, the whole idea in three lines:

    Saved so far (the starting point):   57,509.99
    Average saved per month:              3,026.84
    12 months from now:     57,509.99 + 12 x 3,026.84 = 93,832.07

So 3,026.84 a month for 12 months is exactly 36,322.08 more. Every projected month
is the starting point plus a whole-cent amount times the months ahead, which means
every number on the page can be checked by hand.

Key terms for a beginner:

- A *baseline* is the projection with nothing changed: carrying on as now.
- A *scenario* is the set of what-if changes. It lives on the screen only and is
  never saved.
- A *frozen dataclass* is a small class that holds named values and refuses to be
  changed after it is created, so a value can't be altered by accident halfway
  through a calculation.

Every amount is a whole number of cents, never a float (constitution: MONEY AND
DATA INTEGRITY). This module does not import `finance/queries.py`, because
`queries.py` imports the note constants below, and two modules can't each need the
other to load first.
"""

import re
from dataclasses import dataclass

import pandas as pd

from finance.money import (
    CENTS_PER_UNIT,
    MAXIMUM_TYPED_CENTS,
    divide_rounding_half_away,
    has_misplaced_comma,
    parse_typed_cents,
    require_whole_cents,
    typed_amount_advice,
)

# Fewer months of history than this gets a warning on the page.
MINIMUM_RELIABLE_MONTHS = 3

MONTHS_PER_YEAR = 12

# The columns of the table `build_projection` returns. The last three are the
# projected lines, one each for the chart and for `line_ends`.
PROJECTED_COLUMNS = ("baseline_cents", "what_if_cents", "with_resale_cents")
AMOUNT_COLUMNS = ("history_cents", *PROJECTED_COLUMNS)
PROJECTION_COLUMNS = ["month", "currency", *AMOUNT_COLUMNS]

# The sliders hold a change in whole currency units, where 0 means "no change".
# A step of 50 lets 200.00 be reached without a drag being too fine.
# The minimum range keeps a slider usable when an average is small or 0.
SLIDER_STEP_UNITS = 50
MINIMUM_SLIDER_RANGE_UNITS = 1000

# A sale month must look like `2026-12`. The brackets list what is allowed at each
# position, so month 13, month 00, and `2026-8` don't match.
SALE_MONTH_PATTERN = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")

UNREADABLE_ONE_OFF_MESSAGE = (
    "That one-off amount can't be read, so it is ignored. Type a number such as "
    "-1000 or 3,000.00."
)

# What is known about a held item's estimate (`queries.get_held_item_estimates`).
ESTIMATED = "estimated"
NO_ESTIMATE = "no_estimate"
NO_RATE = "no_rate"

# What happened to a held item once its typed values were read. `NO_ESTIMATE` and
# `NO_RATE` above are outcomes too. Only `INCLUDED` adds any money.
INCLUDED = "included"
OUTSIDE_PROJECTION = "outside_projection"
UNREADABLE = "unreadable"
MISPLACED_COMMA = "misplaced_comma"


@dataclass(frozen=True)
class Baseline:
    """The household's actual average, worked out from its history.

    The three monthly figures always subtract exactly:
    `monthly_income_cents - monthly_spending_cents == monthly_saving_cents`.

    Attributes:
        currency: The reporting currency.
        months_used: How many months were averaged; 0 means no history.
        first_month: The first month used (`YYYY-MM`), or None with no history.
        last_month: The last month used (`YYYY-MM`), or None with no history.
        start_cents: The sum of all saved figures, where the projection starts.
        monthly_income_cents: Average income per month.
        monthly_spending_cents: Income minus saving (see `compute_baseline`).
        monthly_saving_cents: Average saving per month; can be negative.
        rows_left_out: Rows with no exchange rate, added up across the months.
    """

    currency: str
    months_used: int
    first_month: str | None
    last_month: str | None
    start_cents: int
    monthly_income_cents: int
    monthly_spending_cents: int
    monthly_saving_cents: int
    rows_left_out: int


@dataclass(frozen=True)
class Scenario:
    """The what-if changes and how far ahead to project.

    Checked when created, so a float can never reach the money math.

    Attributes:
        horizon_months: How many months to project; at least 1.
        income_change_cents: Added to each projected month.
        spending_change_cents: Taken away from each projected month.
        one_off_cents: Added once, in the first projected month. May be negative.
    """

    horizon_months: int
    income_change_cents: int = 0
    spending_change_cents: int = 0
    one_off_cents: int = 0

    def __post_init__(self) -> None:
        """Refuse bad values.

        Raises:
            TypeError: If an amount or the horizon is not a plain `int`.
            ValueError: If the horizon is under 1.
        """
        require_whole_cents(self.income_change_cents, "income_change_cents")
        require_whole_cents(self.spending_change_cents, "spending_change_cents")
        require_whole_cents(self.one_off_cents, "one_off_cents")

        # `type(...) is` rather than isinstance, because `True` counts as an int.
        if type(self.horizon_months) is not int:
            raise TypeError(
                f"horizon_months must be a whole number, got {self.horizon_months!r}"
            )
        if self.horizon_months < 1:
            raise ValueError(
                f"horizon_months must be at least 1, got {self.horizon_months}"
            )


@dataclass(frozen=True)
class ResaleChoice:
    """One held item, after its typed override and sale month are read.

    Attributes:
        item_id: The item.
        name: The item's name.
        amount_cents: The override, else the estimate, else None.
        sale_month: The month the money lands (`YYYY-MM`); None when not counted.
        outcome: `INCLUDED`, `NO_ESTIMATE`, `NO_RATE`, `OUTSIDE_PROJECTION`,
            `UNREADABLE`, or `MISPLACED_COMMA`. Only `INCLUDED` adds money.
    """

    item_id: int
    name: str
    amount_cents: int | None
    sale_month: str | None
    outcome: str


@dataclass(frozen=True)
class LineEnd:
    """Where one projected line finishes. The page only formats these numbers.

    Attributes:
        end_cents: The line's amount in the last projected month.
        change_cents: `end_cents` minus the start; negative when it ends below.
    """

    end_cents: int
    change_cents: int


def compute_baseline(history: pd.DataFrame, currency: str) -> Baseline:
    """Work out the household's actual averages from its history.

    Saving and income are each divided once, to whole cents. Spending is then
    income minus saving rather than its own division, so the three figures on
    screen always subtract exactly. Spending can differ from its own direct
    average by at most 1 cent.

    Args:
        history: A table shaped like `queries.get_saving_history`.
        currency: The reporting currency.

    Returns:
        The baseline. An empty table gives `months_used == 0`, all zero amounts,
        and None for both months.
    """
    months_used = len(history)
    if months_used == 0:
        return Baseline(currency, 0, None, None, 0, 0, 0, 0, 0)

    # `int()` matters here: a pandas sum is a numpy number, and the money helpers
    # accept only a plain Python int.
    total_saved_cents = int(history["saved_cents"].sum())
    total_earned_cents = int(history["earned_cents"].sum())
    monthly_saving_cents = divide_rounding_half_away(total_saved_cents, months_used)
    monthly_income_cents = divide_rounding_half_away(total_earned_cents, months_used)

    return Baseline(
        currency=currency,
        months_used=months_used,
        first_month=str(history["month"].iloc[0]),
        last_month=str(history["month"].iloc[-1]),
        start_cents=total_saved_cents,
        monthly_income_cents=monthly_income_cents,
        monthly_spending_cents=monthly_income_cents - monthly_saving_cents,
        monthly_saving_cents=monthly_saving_cents,
        rows_left_out=int(history["rows_left_out"].sum()),
    )


def projected_months(baseline: Baseline, horizon_months: int) -> list[str]:
    """List the months after the last month of history.

    Built from year and month numbers, so crossing a year end needs no date math.

    Args:
        baseline: The baseline, whose `last_month` is where to continue from.
        horizon_months: How many months to list.

    Returns:
        Labels such as `["2026-12", "2027-01"]`, or `[]` with no history.
    """
    if baseline.last_month is None:
        return []

    year = int(baseline.last_month[:4])
    month = int(baseline.last_month[5:7])
    months = []
    for _ in range(horizon_months):
        month += 1
        if month > MONTHS_PER_YEAR:
            year += 1
            month = 1
        months.append(f"{year:04d}-{month:02d}")
    return months


def _new_row(month: str, currency: str) -> dict[str, object]:
    """Make one blank row of the projection table.

    Args:
        month: The row's month.
        currency: The reporting currency.

    Returns:
        A dict with every column, and None in each amount.
    """
    row: dict[str, object] = {"month": month, "currency": currency}
    for column in AMOUNT_COLUMNS:
        row[column] = None
    return row


def _history_rows(history: pd.DataFrame, currency: str) -> list[dict[str, object]]:
    """Make one row per month of history, holding a running total.

    Args:
        history: A table shaped like `queries.get_saving_history`.
        currency: The reporting currency.

    Returns:
        The rows, oldest first, with only `history_cents` filled in.
    """
    rows = []
    running_total_cents = 0
    for record in history.to_dict("records"):
        running_total_cents += int(record["saved_cents"])
        row = _new_row(str(record["month"]), currency)
        row["history_cents"] = running_total_cents
        rows.append(row)
    return rows


def _to_table(rows: list[dict[str, object]]) -> pd.DataFrame:
    """Turn rows into the projection table, keeping every amount a whole number.

    `Int64` (capital I) is pandas' whole-number type that allows blanks. Each
    column is built straight from its values, because letting pandas guess would
    turn a column with a blank into floats first.

    Args:
        rows: One dict per month, from `_new_row`.

    Returns:
        A table with `PROJECTION_COLUMNS`, even when there are no rows.
    """
    columns: dict[str, object] = {
        "month": [row["month"] for row in rows],
        "currency": [row["currency"] for row in rows],
    }
    for column in AMOUNT_COLUMNS:
        values = [row[column] for row in rows]
        columns[column] = pd.array(values, dtype="Int64")
    return pd.DataFrame(columns, columns=PROJECTION_COLUMNS)


def _resale_landed_cents(choices: list[ResaleChoice], month: str) -> int:
    """Add up the included items sold by the end of a month.

    `YYYY-MM` text sorts in date order, so `<=` compares months correctly.

    Args:
        choices: The held items, from `read_resale_choices`.
        month: The month to add up to.

    Returns:
        The sum of the amounts that count by then.
    """
    total_cents = 0
    for choice in choices:
        if choice.outcome == INCLUDED and choice.sale_month <= month:
            total_cents += choice.amount_cents
    return total_cents


def build_projection(
    history: pd.DataFrame,
    baseline: Baseline,
    scenario: Scenario,
    choices: list[ResaleChoice],
) -> pd.DataFrame:
    """Build the table behind the chart: every history month, then the future.

    For the projected month `k` months ahead (`k` starts at 1), the baseline is
    `start + k x monthly_saving`, and the what-if line is
    `start + k x (monthly_saving + income_change - spending_change) + one_off`. The
    with-resale line is the what-if line plus every included item whose sale month
    has arrived, so resale shows as its own step. The last history month
    holds the start in every projected column too, so the lines join with no gap.

    Args:
        history: A table shaped like `queries.get_saving_history`.
        baseline: From `compute_baseline`, for the same history.
        scenario: The what-if changes and the horizon.
        choices: The held items, from `read_resale_choices`.

    Returns:
        One row per month with `PROJECTION_COLUMNS`. Amounts are `Int64`, with a
        blank where a line doesn't cover that month. Empty with no history.
    """
    rows = _history_rows(history, baseline.currency)
    if not rows:
        return _to_table(rows)

    start_cents = baseline.start_cents
    for column in PROJECTED_COLUMNS:
        rows[-1][column] = start_cents

    what_if_monthly_cents = (
        baseline.monthly_saving_cents
        + scenario.income_change_cents
        - scenario.spending_change_cents
    )
    months = projected_months(baseline, scenario.horizon_months)
    for months_ahead, month in enumerate(months, start=1):
        what_if_cents = (
            start_cents + months_ahead * what_if_monthly_cents + scenario.one_off_cents
        )
        row = _new_row(month, baseline.currency)
        row["baseline_cents"] = (
            start_cents + months_ahead * baseline.monthly_saving_cents
        )
        row["what_if_cents"] = what_if_cents
        row["with_resale_cents"] = what_if_cents + _resale_landed_cents(choices, month)
        rows.append(row)
    return _to_table(rows)


def line_ends(projection: pd.DataFrame, start_cents: int) -> dict[str, LineEnd]:
    """Work out where each projected line finishes.

    Args:
        projection: From `build_projection`.
        start_cents: Where the lines start (`Baseline.start_cents`).

    Returns:
        `{column: LineEnd}` for each of `PROJECTED_COLUMNS`, or an empty dict for
        an empty table.
    """
    if projection.empty:
        return {}

    ends = {}
    for column in PROJECTED_COLUMNS:
        # `int()` turns the table's whole number into a plain Python int.
        end_cents = int(projection[column].iloc[-1])
        ends[column] = LineEnd(end_cents, end_cents - start_cents)
    return ends


def _is_blank(text: str | None) -> bool:
    """Say whether a typed value is empty.

    Args:
        text: What was typed. A cleared box can send None.

    Returns:
        True for None, empty text, or only spaces.
    """
    return text is None or text.strip() == ""


def read_one_off(text: str | None) -> tuple[int, str | None]:
    """Read the typed one-off amount.

    It is typed as text, because a number box would hand Python a float. A blank is
    simply no one-off. Text that can't be read counts as nothing and comes back with
    a message, so a typo never moves the line without saying so.

    Args:
        text: What was typed, such as `-1000` or `3,000.00`.

    Returns:
        `(cents, None)`, or `(0, message)` when the text can't be read or is beyond
        `MAXIMUM_TYPED_CENTS` in either direction.
    """
    if _is_blank(text):
        return 0, None
    advice = typed_amount_advice(text)
    if advice:
        return 0, f"One-off amount not counted. {advice}"
    try:
        cents = parse_typed_cents(text)
    except ValueError:
        return 0, UNREADABLE_ONE_OFF_MESSAGE
    return cents, None


def slider_limits(average_cents: int) -> tuple[int, int]:
    """Work out how far a slider can move, in whole currency units.

    The lowest position takes the monthly amount down to about 0, so income or
    spending can't go below 0. The highest about doubles it. For an average of
    2,683.42 that gives -2650 and 2700. `//` rounds down to a whole number of steps,
    and negating before and after rounds up the same way.

    Args:
        average_cents: The average monthly income or spending; may be negative.

    Returns:
        `(lowest, highest)`, each a whole number of steps.
    """
    step_cents = SLIDER_STEP_UNITS * CENTS_PER_UNIT
    steps_rounded_down = average_cents // step_cents
    steps_rounded_up = -(-average_cents // step_cents)

    lowest = min(-steps_rounded_down * SLIDER_STEP_UNITS, 0)
    highest = max(steps_rounded_up * SLIDER_STEP_UNITS, MINIMUM_SLIDER_RANGE_UNITS)
    return lowest, highest


def keep_inside_limits(value: int, lowest: int, highest: int) -> int:
    """Move a slider position inside its range, if a new range left it outside.

    Args:
        value: The slider's current position.
        lowest: The range's lowest position.
        highest: The range's highest position.

    Returns:
        The same position, or the nearest end of the range.
    """
    return max(lowest, min(value, highest))


def change_to_cents(change_units: int) -> int:
    """Turn a slider's position (whole currency units) into cents.

    Args:
        change_units: The position, such as 200.

    Returns:
        The change in cents, such as 20000.

    Raises:
        TypeError: If the position isn't a plain `int`. A float such as 200.0 fails
            here, loudly, rather than entering the money math.
    """
    return require_whole_cents(change_units, "slider position") * CENTS_PER_UNIT


def adjusted_monthly_cents(average_cents: int, change_cents: int) -> int:
    """Work out the monthly amount after a slider's change.

    Args:
        average_cents: The average monthly income or spending.
        change_cents: The slider's change, from `change_to_cents`.

    Returns:
        The monthly amount the page's label states.
    """
    return average_cents + change_cents


def _read_override(text: str | None) -> tuple[int | None, bool]:
    """Read a typed resale amount, which replaces an item's estimate.

    Args:
        text: What was typed in the grid cell.

    Returns:
        `(cents, True)` when readable, `(None, True)` when blank, and `(None, False)`
        when it can't be read, is negative, or is above `MAXIMUM_TYPED_CENTS`.
    """
    if _is_blank(text):
        return None, True
    try:
        cents = parse_typed_cents(text)
    except ValueError:
        return None, False
    if cents < 0 or cents > MAXIMUM_TYPED_CENTS:
        return None, False
    return cents, True


def _place_in_month(
    item_id: int,
    name: str,
    amount_cents: int,
    month_text: str | None,
    months: list[str],
) -> ResaleChoice:
    """Decide where an item with a known amount lands.

    Args:
        item_id: The item.
        name: The item's name.
        amount_cents: The override or the estimate.
        month_text: The typed sale month. A blank means the last projected month.
        months: The projected months; empty when there is no history.

    Returns:
        The choice: `INCLUDED`, `OUTSIDE_PROJECTION`, or `UNREADABLE`.
    """
    if not months:
        return ResaleChoice(item_id, name, amount_cents, None, OUTSIDE_PROJECTION)
    if _is_blank(month_text):
        return ResaleChoice(item_id, name, amount_cents, months[-1], INCLUDED)

    sale_month = month_text.strip()
    if SALE_MONTH_PATTERN.fullmatch(sale_month) is None:
        return ResaleChoice(item_id, name, amount_cents, None, UNREADABLE)
    if sale_month not in months:
        return ResaleChoice(item_id, name, amount_cents, None, OUTSIDE_PROJECTION)
    return ResaleChoice(item_id, name, amount_cents, sale_month, INCLUDED)


def _read_one_choice(row: dict, months: list[str]) -> ResaleChoice:
    """Read one row of the resale grid.

    Args:
        row: The grid row (see `read_resale_choices`).
        months: The projected months.

    Returns:
        The item's choice. An override wins over an estimate, and it counts even for
        an item with no estimate or no exchange rate.
    """
    item_id = row["item_id"]
    name = row["name"]
    # A decimal comma gets its own outcome, so the page can say what to type.
    if has_misplaced_comma(row["override_text"] or ""):
        return ResaleChoice(item_id, name, None, None, MISPLACED_COMMA)

    override_cents, readable = _read_override(row["override_text"])
    if not readable:
        return ResaleChoice(item_id, name, None, None, UNREADABLE)

    amount_cents = override_cents
    if amount_cents is None:
        amount_cents = row["estimate_cents"]
    if amount_cents is None:
        return ResaleChoice(item_id, name, None, None, row["estimate_note"])
    return _place_in_month(item_id, name, amount_cents, row["sale_month_text"], months)


def read_resale_choices(rows: list[dict], months: list[str]) -> list[ResaleChoice]:
    """Read the resale grid's rows into the choices `build_projection` uses.

    Text that can't be read counts as nothing, and `app/` names the item in a
    sentence, so a typo never moves the line without saying so.

    Args:
        rows: The grid's rows, each with `item_id`, `name`, `estimate_cents`,
            `estimate_note`, `override_text`, and `sale_month_text`.
        months: The projected months, from `projected_months`. May be empty.

    Returns:
        One choice per row, in the same order.
    """
    choices = []
    for row in rows:
        choices.append(_read_one_choice(row, months))
    return choices
