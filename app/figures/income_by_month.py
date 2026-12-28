"""The bars of "Income by month": money in and out, income by person, or one part.

Like every figure file, this one never opens the database and has no callbacks: it
turns figures from `finance/queries.py` into a Plotly figure.

Every bar can be clicked: it carries a `ChartTarget` in `customdata` (a Plotly feature
that hides a small piece of data on each bar, drawing nothing). Bar heights are
`Decimal` numbers (exact); Plotly only draws them.
"""

import dataclasses
from collections.abc import Sequence

import plotly.graph_objects as go

from app import theme
from app.components import people_names
from app.components.drill_down import month_text, shown_category
from app.figures import common
from finance.money import cents_to_decimal, format_money_sign
from finance.people import Household
from finance.queries import TARGET_INCOME, TARGET_SPENDING, ChartTarget

INCOME_WORD = "Income"
SPENDING_WORD = "Spending"
HOVER_TEMPLATE = "%{hovertext}<extra></extra>"


@dataclasses.dataclass(frozen=True)
class Series:
    """One set of bars: one per month.

    Attributes:
        name: Its word in the key and the hover box.
        color: The bars' color.
        cents: One amount in whole cents per month.
        parts: What a click on each bar stands for.
    """

    name: str
    color: str
    cents: Sequence[int]
    parts: Sequence[ChartTarget]


def month_labels(months: Sequence[str]) -> list[str]:
    """Write the months under the bars: "Jan", with the year when there are two."""
    has_two_years = len({month[:4] for month in months}) > 1
    labels = []
    for month in months:
        words = month_text(month).split(" ")
        short = words[0][:3]
        labels.append(f"{short} {words[1]}" if has_two_years else short)
    return labels


def money_series(
    months: Sequence[str], earned: Sequence[int], spent: Sequence[int]
) -> list[Series]:
    """Give the bars of the usual view: income and spending of each month."""
    return [
        Series(
            INCOME_WORD,
            theme.CHART_INCOME_COLOR,
            earned,
            [ChartTarget(TARGET_INCOME, month=month) for month in months],
        ),
        Series(
            SPENDING_WORD,
            theme.CHART_SPENDING_COLOR,
            spent,
            [ChartTarget(TARGET_SPENDING, month=month) for month in months],
        ),
    ]


def person_series(
    months: Sequence[str], by_person: dict[str, list[int]], household: Household
) -> list[Series]:
    """Give the bars of "Income by person": one set per person, stacked."""
    return [
        Series(
            people_names.owner_name(household, person),
            theme.family_of(household, person).main,
            cents,
            [
                ChartTarget(TARGET_INCOME, month=month, person=person)
                for month in months
            ],
        )
        for person, cents in by_person.items()
    ]


def part_series(
    months: Sequence[str], cents: Sequence[int], part: ChartTarget, color: str
) -> list[Series]:
    """Give the bars of one group or category alone."""
    name = shown_category(part.category or part.category_group)
    parts = [dataclasses.replace(part, month=month) for month in months]
    return [Series(name, color, cents, parts)]


def _bars(months: Sequence[str], one: Series, currency: str) -> go.Bar:
    """Make one set of bars. A month at zero has no bar and nothing to click."""
    heights = []
    hover_texts = []
    targets = []
    # Plotly reads a few HTML tags in its texts, so a name with "<" is escaped.
    name = common.plain_text(one.name)
    for month, cents, part in zip(months, one.cents, one.parts, strict=True):
        heights.append(cents_to_decimal(cents) if cents else None)
        amount = format_money_sign(cents, currency)
        hover_texts.append(f"{name}, {month_text(month)}: {amount}")
        targets.append(part.as_point() if cents else None)
    return go.Bar(
        x=month_labels(months),
        y=heights,
        name=name,
        marker={"color": one.color, "cornerradius": theme.BAR_CORNER_RADIUS},
        hovertext=hover_texts,
        hovertemplate=HOVER_TEMPLATE,
        customdata=targets,
    )


def build_income_by_month_figure(
    months: Sequence[str],
    series: Sequence[Series],
    currency: str,
    is_stacked: bool = False,
    shows_key: bool = True,
) -> go.Figure:
    """Build the monthly bars.

    Args:
        months: Every `YYYY-MM`, in order.
        series: The sets of bars.
        currency: The reporting currency.
        is_stacked: True stacks the sets on each other; else they stand side by side.
        shows_key: True writes the key above the bars.

    Returns:
        The figure.
    """
    figure = go.Figure()
    for one in series:
        figure.add_trace(_bars(months, one, currency))

    # "category" stops Plotly reading the month names as dates.
    figure.update_layout(
        barmode="relative" if is_stacked else "group",
        showlegend=shows_key,
        xaxis_type="category",
        xaxis_categoryorder="array",
        xaxis_categoryarray=month_labels(months),
    )
    figure = common.polish(figure, time_zoom=True)
    figure.update_yaxes(title=None, tickformat="$,.0f")
    # A month with more refunds than purchases hangs below zero, so show the line.
    if any(cents < 0 for one in series for cents in one.cents):
        figure.update_yaxes(
            zeroline=True, zerolinecolor=theme.CHART_NEUTRAL_COLOR, zerolinewidth=1.5
        )
    # "closest" makes a click report only the bar under the pointer.
    figure.update_layout(hovermode=theme.CLICKABLE_HOVER_MODE)
    return figure
