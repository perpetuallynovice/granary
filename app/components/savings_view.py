"""The Savings projections page's wording and its resale grid.

Plain functions that turn numbers from `finance/projections.py` into sentences and
grid rows, so tests can check them without starting the app. They format money and
add or subtract none of it: every figure was already worked out in `finance/`.
"""

import calendar
import datetime

import pandas as pd

from app.components import grid
from finance import projections
from finance.money import format_money
from finance.projections import (
    MINIMUM_RELIABLE_MONTHS,
    Baseline,
    LineEnd,
    ResaleChoice,
)

DEFAULT_HORIZON_MONTHS = 12

# The page's own horizon control. The global date selector doesn't
# touch it.
HORIZON_CHOICES = [
    {"label": "6 months", "value": 6},
    {"label": "1 year", "value": 12},
    {"label": "2 years", "value": 24},
    {"label": "5 years", "value": 60},
    {"label": "10 years", "value": 120},
]

NO_HISTORY_TEXT = "No saving history yet, so there is nothing to project."

# Why the line can't be read as money in the bank.
LINE_START_NOTE = (
    "The line counts from 0 at the first month of data. It isn't a bank balance."
)
# Which history the baseline uses.
HISTORY_NOTE = (
    "The baseline averages every month from the first row of data to the last "
    "complete month. A month with no rows inside that span counts as zero, and big "
    "one-off purchases and sales stay in the average."
)
# Which months the page uses and how far ahead it looks.
MONTHS_USED_NOTE = (
    "It always uses every complete month, and looks ahead by the horizon you choose "
    "above the chart."
)


RESALE_GRID_ID = "savings-resale-grid"
NO_HELD_ITEMS_TEXT = "No items are held right now."
NO_ESTIMATE_TEXT = "no estimate"
NO_EXCHANGE_RATE_TEXT = "no exchange rate"
RESALE_HELP_TEXT = (
    "To replace an estimate, double-click Your amount and type an amount in the "
    "reporting currency. Sale month looks like 2027-03; left blank, the money lands "
    "in the last projected month."
)

# Not `grid.money_column`, which would show `no rate` for an item that simply has
# no estimate. `estimate_text` says which of the two it is.
RESALE_COLUMNS = [
    {**grid.text_column("name", "Item"), "flex": 2},
    {**grid.text_column("estimate_text", "Estimate"), "flex": 1},
    {**grid.editable_text_column("override_text", "Your amount"), "flex": 1},
    {**grid.editable_text_column("sale_month_text", "Sale month"), "flex": 1},
]


def _month_name(month: str) -> str:
    """Write a `YYYY-MM` month in words.

    Args:
        month: For example `2024-12`.

    Returns:
        For example `December 2024`.
    """
    return f"{calendar.month_name[int(month[5:7])]} {month[:4]}"


def _amount_only(amount_cents: int, currency: str) -> str:
    """Write an amount without its currency code.

    Args:
        amount_cents: The amount in cents.
        currency: Its currency, which `format_money` adds and this removes.

    Returns:
        For example `2,683.42`, for a sentence that already names the currency.
    """
    return format_money(amount_cents, currency).removesuffix(f" {currency}")


def _span_text(baseline: Baseline) -> str:
    """Say which months the baseline used.

    Args:
        baseline: A baseline with at least one month.

    Returns:
        For example `19 complete months, December 2024 to June 2026`.
    """
    count = baseline.months_used
    word = "month" if count == 1 else "months"
    first_name = _month_name(baseline.first_month)
    last_name = _month_name(baseline.last_month)
    if first_name == last_name:
        return f"{count} complete {word}, {last_name}"
    return f"{count} complete {word}, {first_name} to {last_name}"


def baseline_text(baseline: Baseline) -> str:
    """State the monthly figures and the history they came from.

    Args:
        baseline: From `projections.compute_baseline`.

    Returns:
        For example `Saving 3,026.84 USD a month: income 5,710.26, spending
        2,683.42. Based on 19 complete months, December 2024 to June 2026.`
    """
    if baseline.months_used == 0:
        return NO_HISTORY_TEXT

    currency = baseline.currency
    saving = format_money(baseline.monthly_saving_cents, currency)
    income = _amount_only(baseline.monthly_income_cents, currency)
    spending = _amount_only(baseline.monthly_spending_cents, currency)
    return (
        f"Saving {saving} a month: income {income}, spending {spending}. "
        f"Based on {_span_text(baseline)}."
    )


def reliability_note(baseline: Baseline) -> str:
    """Warn when the baseline rests on very little history.

    Args:
        baseline: From `projections.compute_baseline`.

    Returns:
        A warning under `MINIMUM_RELIABLE_MONTHS` months, otherwise an empty
        string. With no months at all, `baseline_text` already says so.
    """
    count = baseline.months_used
    if count == 0 or count >= MINIMUM_RELIABLE_MONTHS:
        return ""
    word = "month" if count == 1 else "months"
    return f"This baseline is based on only {count} {word}, so it may be unreliable."


def falling_note(baseline: Baseline) -> str:
    """Say plainly when the household is spending more than it earns.

    Args:
        baseline: From `projections.compute_baseline`.

    Returns:
        A sentence when the monthly saving is negative, otherwise an empty string.
    """
    if baseline.monthly_saving_cents >= 0:
        return ""
    shortfall = format_money(abs(baseline.monthly_saving_cents), baseline.currency)
    return f"Spending is above income, so this line falls by {shortfall} a month."


def partial_month_note(baseline: Baseline, today: datetime.date) -> str:
    """Say that the current month is left out, and which month was used last.

    Args:
        baseline: From `projections.compute_baseline`.
        today: Today's date.

    Returns:
        A sentence, or an empty string when there is no history.
    """
    if baseline.last_month is None:
        return ""
    current_month = _month_name(f"{today.year:04d}-{today.month:02d}")
    last_month = _month_name(baseline.last_month)
    return (
        f"The current month ({current_month}) isn't finished, so it is left out. "
        f"The last month used is {last_month}."
    )


def info_notes(baseline: Baseline, today: datetime.date) -> list[str]:
    """Gather the standing explanations shown under the chart.

    Args:
        baseline: From `projections.compute_baseline`.
        today: Today's date.

    Returns:
        The notes, or an empty list when there is no history to explain.
    """
    if baseline.months_used == 0:
        return []
    return [
        partial_month_note(baseline, today),
        HISTORY_NOTE,
        LINE_START_NOTE,
        MONTHS_USED_NOTE,
    ]


def _position_text(change_cents: int, currency: str) -> str:
    """Say where a line ends compared with the start.

    Args:
        change_cents: The end minus the start.
        currency: The reporting currency.

    Returns:
        For example `36,322.08 USD above the start`.
    """
    if change_cents == 0:
        return "the same as the start"
    direction = "above" if change_cents > 0 else "below"
    return f"{format_money(abs(change_cents), currency)} {direction} the start"


def _end_sentence(label: str, end: LineEnd, currency: str) -> str:
    """Write where one line ends.

    Args:
        label: The line's name, such as `Baseline`.
        end: Its end point, from `projections.line_ends`.
        currency: The reporting currency.

    Returns:
        For example `Baseline ends at 93,832.07 USD, 36,322.08 USD above the start.`
    """
    amount = format_money(end.end_cents, currency)
    return f"{label} ends at {amount}, {_position_text(end.change_cents, currency)}."


def horizon_text(ends: dict[str, LineEnd], currency: str) -> str:
    """Report where the lines finish.

    Args:
        ends: From `projections.line_ends`.
        currency: The reporting currency.

    Returns:
        One sentence per line, or an empty string with no history.
    """
    if not ends:
        return ""

    baseline_end = ends["baseline_cents"]
    what_if_end = ends["what_if_cents"]
    sentences = [_end_sentence("Baseline", baseline_end, currency)]
    if what_if_end != baseline_end:
        sentences.append(_end_sentence("What-if", what_if_end, currency))
    resale_end = ends["with_resale_cents"]
    if resale_end != what_if_end:
        sentences.append(_end_sentence("With resale", resale_end, currency))
    return " ".join(sentences)


def slider_label(
    name: str, adjusted_cents: int, change_cents: int, currency: str
) -> str:
    """State what a slider's position means.

    Args:
        name: The slider's name, such as `Monthly spending`.
        adjusted_cents: The monthly amount after the change.
        change_cents: The change itself.
        currency: The reporting currency.

    Returns:
        For example `Monthly spending: 2,483.42 USD (down 200.00)`.
    """
    amount = format_money(adjusted_cents, currency)
    if change_cents == 0:
        return f"{name}: {amount} (no change)"
    direction = "up" if change_cents > 0 else "down"
    size = _amount_only(abs(change_cents), currency)
    return f"{name}: {amount} ({direction} {size})"


def slider_marks(lowest: int, highest: int) -> dict[int, str]:
    """Label a slider's two ends and its middle.

    Args:
        lowest: The lowest position, in whole units.
        highest: The highest position, in whole units.

    Returns:
        `{position: label}` for the slider. A low end of 0 is the "no change" mark.
    """
    marks = {0: "no change", highest: f"+{highest:,}"}
    if lowest < 0:
        marks[lowest] = f"{lowest:,}"
    return marks


def _estimate_text(row: dict) -> str:
    """Write what a resale grid row knows about its item's value.

    Args:
        row: A plain grid row with `estimate_cents`, `estimate_note`, `currency`.

    Returns:
        The amount, `no estimate`, or `no exchange rate`.
    """
    if row["estimate_note"] == projections.NO_ESTIMATE:
        return NO_ESTIMATE_TEXT
    if row["estimate_note"] == projections.NO_RATE:
        return NO_EXCHANGE_RATE_TEXT
    return format_money(row["estimate_cents"], row["currency"])


def _item_key(row: dict) -> str:
    """Make the grid's row ID for a held item.

    Args:
        row: A plain row dict.

    Returns:
        The item's id as text.
    """
    return str(row["item_id"])


def resale_rows(estimates: pd.DataFrame) -> list[dict]:
    """Turn the held items into grid rows.

    Args:
        estimates: From `queries.get_held_item_estimates`.

    Returns:
        One dict per item, safe to send to the browser, with a `row_key`, an
        `estimate_text`, and blank typed cells.
    """
    rows = grid.frame_to_row_data(estimates, RESALE_COLUMNS, _item_key)
    for row in rows:
        row["estimate_text"] = _estimate_text(row)
        row["override_text"] = ""
        row["sale_month_text"] = ""
    return rows


def _included_text(choice: ResaleChoice, currency: str) -> str:
    """Name one included item with its amount and month.

    Args:
        choice: An included choice.
        currency: The reporting currency.

    Returns:
        For example `Van 3,000.00 USD in June 2027`.
    """
    amount = format_money(choice.amount_cents, currency)
    return f"{choice.name} {amount} in {_month_name(choice.sale_month)}"


def _names_with_outcome(choices: list[ResaleChoice], outcome: str) -> list[str]:
    """List the names of the items with one outcome.

    Args:
        choices: The held items.
        outcome: The outcome to look for.

    Returns:
        The names, in the same order as the choices.
    """
    names = []
    for choice in choices:
        if choice.outcome == outcome:
            names.append(choice.name)
    return names


def resale_summary(choices: list[ResaleChoice], currency: str) -> str:
    """Say what was and wasn't counted.

    Args:
        choices: From `projections.read_resale_choices`.
        currency: The reporting currency.

    Returns:
        One short sentence per kind of item, leaving out kinds with no items.
    """
    if not choices:
        return NO_HELD_ITEMS_TEXT

    sentences = []
    included = []
    for choice in choices:
        if choice.outcome == projections.INCLUDED:
            included.append(_included_text(choice, currency))
    if included:
        sentences.append(f"Included: {', '.join(included)}.")

    # Each kind that adds nothing, and the wording that explains why.
    for outcome, reason in (
        (projections.NO_ESTIMATE, "Adds nothing, no estimate"),
        (projections.NO_RATE, "Adds nothing, no exchange rate"),
        (projections.OUTSIDE_PROJECTION, "Not counted, outside this projection"),
        (projections.UNREADABLE, "Not counted, can't be read"),
        (
            projections.MISPLACED_COMMA,
            "Not counted, use a dot for cents, such as 19.99",
        ),
    ):
        names = _names_with_outcome(choices, outcome)
        if names:
            sentences.append(f"{reason}: {', '.join(names)}.")
    return " ".join(sentences)


def stale_account_note(accounts_behind: pd.DataFrame) -> str:
    """Warn about accounts whose data stops before the last month used.

    Args:
        accounts_behind: From `queries.get_accounts_behind`.

    Returns:
        One line naming each account and its last date, or an empty string.
    """
    if accounts_behind.empty:
        return ""

    parts = []
    for account in accounts_behind.to_dict("records"):
        parts.append(f"{account['name']} (through {account['current_through']})")
    return (
        "Some accounts' data stops before the last month used, so the baseline may "
        f"be off until they are uploaded: {', '.join(parts)}."
    )
