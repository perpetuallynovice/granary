"""Income by month: what came in and went out, month by month.

Its switch shows income and spending, or income stacked by person. A click on a group
or category anywhere makes it *focus*: it shows only that part's spending, one bar per
month. Every other visual would only *highlight* the part instead.

Money into a checking account that has no category yet counts as income. The table
"Earned and paid, by person" says so; one person has no such table, so for them the
warning stands here.
"""

import dataclasses
from collections.abc import Mapping

import pandas as pd
from dash import dcc, html

from app import theme
from app.components import drill_down, people_view
from app.components.transactions_grid import left_out_message
from app.figures import income_by_month as figures
from app.visuals import frame
from app.visuals.visual import (
    HALF_OR_FULL,
    Control,
    DrawContext,
    Source,
    Visual,
)
from finance import date_choices, people, queries
from finance.queries import TARGET_INCOME, ChartTarget

SEE_ROWS_LABEL = "See the rows"
NO_INCOME_TEXT = "No income in these dates."
VIEW_BOTH = "both"
VIEW_PERSON = "person"
VIEW = Control(
    "view",
    "Show",
    ((VIEW_BOTH, "Income and spending"), (VIEW_PERSON, "Income by person")),
    VIEW_BOTH,
    not_in_focus=True,
    can_show=people.can_compare_people,
)


@dataclasses.dataclass(frozen=True)
class MonthData:
    """What the chart shows: the months, and the sets of bars.

    Attributes:
        currency: The reporting currency.
        months: Every `YYYY-MM` of the dates.
        series: The sets of bars; empty when there is nothing to show.
        is_stacked: True when the sets stand on each other.
        part_name: The focused group or category, or "" when not focused.
        rows_left_out: Rows with no exchange rate.
        uncategorized: From `queries.get_uncategorized_income`, or None when the
            warning stands in the table of the people.
    """

    currency: str
    months: list[str]
    series: list[figures.Series]
    is_stacked: bool = False
    part_name: str = ""
    rows_left_out: int = 0
    uncategorized: pd.DataFrame | None = None


def _focused(source: Source, filters: queries.Filters) -> MonthData | None:
    """Read the focused part, or None when these dates hold no spending for it."""
    focus = source.focus
    part = queries.get_part_by_month(
        source.connection, filters, focus, source.read_rows
    )
    if not any(part.cents):
        return None
    # The group's color is chosen when drawing, where the colors are known.
    series = figures.part_series(part.months, part.cents, focus, "")
    return MonthData(
        part.currency,
        part.months,
        series,
        part_name=series[0].name,
        rows_left_out=part.rows_left_out,
    )


def _by_person(source: Source, filters: queries.Filters) -> MonthData:
    """Read each person's income of each month."""
    data = queries.get_income_by_month(source.connection, filters, source.read_rows)
    household = people.read_household(source.connection)
    by_person = queries.get_income_by_person(data, household)
    series = figures.person_series(data.months, by_person, household)
    return MonthData(
        data.currency, data.months, series, True, rows_left_out=data.rows_left_out
    )


def _both(source: Source, filters: queries.Filters) -> MonthData:
    """Read the income and spending of each month."""
    table = queries.get_monthly_figures(source.connection, filters, source.read_rows)
    months = list(table["month"])
    earned = [int(cents) for cents in table["earned_cents"]]
    spent = [int(cents) for cents in table["spent_cents"]]
    series = figures.money_series(months, earned, spent)
    if not any(earned) and not any(spent):
        series = []
    return MonthData(
        filters.currency,
        months,
        series,
        rows_left_out=int(table["rows_left_out"].sum()),
    )


def _bars(
    source: Source, filters: queries.Filters, controls: Mapping[str, str]
) -> MonthData:
    """Read the bars: the focused part's when it has spending, else the usual ones."""
    if source.focus is not None:
        focused = _focused(source, filters)
        if focused is not None:
            return focused
    if controls[VIEW.key] == VIEW_PERSON:
        return _by_person(source, filters)
    return _both(source, filters)


def read(
    source: Source, filters: queries.Filters, controls: Mapping[str, str]
) -> MonthData:
    """Read the bars, and for one person the money in that has no category yet."""
    data = _bars(source, filters, controls)
    if people.can_compare_people(people.read_household(source.connection)):
        return data
    uncategorized = queries.get_uncategorized_income(
        source.connection, filters, source.read_rows
    )
    return dataclasses.replace(data, uncategorized=uncategorized)


def _warning(data: MonthData, household: people.Household) -> html.Div | None:
    """Build the warning about uncategorized income, or None when there is none."""
    if data.uncategorized is None or data.uncategorized.empty:
        return None
    note = people_view.uncategorized_income_note(data.uncategorized, household)
    look = f"{theme.VISUAL_NOTE_CLASS} {theme.VISUAL_QUIET_CLASS}"
    return html.Div(note, className=look)


def draw(data: MonthData, context: DrawContext) -> html.Div | None:
    """Draw the bars, and say which part they show while focused."""
    left_out = left_out_message(data.rows_left_out, data.currency)
    warning = _warning(data, context.household)
    if not data.series:
        # "Income by person" with spending only: say that it is income that is missing.
        if context.controls[VIEW.key] == VIEW_PERSON and not left_out:
            return html.Div(frame.quiet_note(NO_INCOME_TEXT))
        if warning is not None:
            return html.Div([frame.quiet_note(left_out or VISUAL.empty_text), warning])
        return html.Div(frame.quiet_note(left_out)) if left_out else None
    parts: list = [frame.note(left_out)]
    if data.part_name:
        words = f"{data.part_name}, by month"
        look = f"{theme.VISUAL_NOTE_CLASS} {theme.VISUAL_QUIET_CLASS}"
        parts.append(html.P(words, className=f"{look} {theme.FOCUSED_CLASS}"))
    series = data.series
    if data.part_name:
        group = context.focus.category_group or ""
        color = theme.group_color(group, context.group_numbers)
        series = [dataclasses.replace(series[0], color=color)]
    figure = figures.build_income_by_month_figure(
        data.months,
        series,
        data.currency,
        is_stacked=data.is_stacked,
        shows_key=not data.part_name,
    )
    parts.append(frame.chart(figure, theme.CHART_HEIGHT, VISUAL))
    # A link to all the income rows of these dates.
    if not data.part_name:
        address = drill_down.rows_address(ChartTarget(TARGET_INCOME), context.filters)
        link = dcc.Link(SEE_ROWS_LABEL, href=address)
        parts.append(html.P(link, className=theme.VISUAL_NOTE_CLASS))
    if warning is not None:
        parts.append(warning)
    return html.Div(parts)


VISUAL = Visual(
    key="income-by-month",
    title="Income by month",
    widths=HALF_OR_FULL,
    height=theme.CHART_HEIGHT + 32,
    read=read,
    draw=draw,
    empty_text="No income or spending in these dates.",
    hint=frame.CLICK_HINT,
    time_zoom=True,
    controls=(VIEW,),
    has_person=True,
    can_follow=("month", "person"),
    can_focus=("category_group", "category"),
    usual_dates=date_choices.LAST_12_MONTHS,
    date_choices=(
        date_choices.LAST_12_MONTHS,
        date_choices.THIS_YEAR,
        date_choices.CUSTOM,
    ),
)
