"""Who paid: what each person paid each month, and what they sent each other."""

from collections.abc import Mapping

from dash import html

from app import theme
from app.components import estimate_window
from app.components.transactions_grid import left_out_message
from app.figures import who_paid as figures
from app.visuals import frame
from app.visuals.visual import (
    HALF_OR_FULL,
    Control,
    DrawContext,
    Source,
    Visual,
    has_two_people,
)
from finance import date_choices, queries
from finance.money import format_money_sign, format_whole_dollars
from finance.people import Household

VIEW_PERSON = "person"
VIEW_COMBINED = "combined"
VIEW = Control(
    "view",
    "Show",
    ((VIEW_PERSON, "By person"), (VIEW_COMBINED, "Combined")),
    VIEW_PERSON,
)
SENT_LINE = "Money you sent each other counts for the sender"
# The room the totals above and the line below take.
WORDS_HEIGHT = 110


def read(
    source: Source, filters: queries.Filters, controls: Mapping[str, str]
) -> queries.WhoPaid:
    """Read what each person paid in every month."""
    return queries.get_who_paid(source.connection, filters, source.read_rows)


def _total(line: figures.Line, data: queries.WhoPaid, household: Household) -> html.Div:
    """Write one line's dot, name and total above the chart."""
    # The line of "Combined" has no key: it is everybody.
    cents = data.total_cents(line.key or None)
    currency = data.currency
    dot = html.Span(**theme.owner_dot_look(household, line.key))
    name = html.Span([dot, line.name], className=theme.TOTAL_LABEL_CLASS)
    amount = html.Span(
        format_whole_dollars(cents),
        title=format_money_sign(cents, currency),
        className=theme.TOTAL_AMOUNT_CLASS,
    )
    return html.Div([name, amount])


def draw(data: queries.WhoPaid, context: DrawContext) -> html.Div | None:
    """Draw the totals, the lines and, when money was sent, how it counts."""
    left_out = left_out_message(data.rows_left_out, data.currency)
    if not data.months:
        return html.Div(frame.quiet_note(left_out)) if left_out else None
    is_combined = context.controls[VIEW.key] == VIEW_COMBINED
    household = context.household
    drawn = figures.lines(data, is_combined, household)
    totals = [_total(line, data, household) for line in drawn]
    # Everybody together paid the same, whoever sent whom something.
    warnings = [] if is_combined else data.warnings
    figure = figures.build_who_paid_figure(data, is_combined, household)
    return html.Div(
        [
            frame.note(left_out),
            html.Div(totals, className=theme.TOTALS_CLASS),
            *[
                estimate_window.build_warning(one, data.currency, household, VISUAL.key)
                for one in warnings
            ],
            frame.chart(figure, theme.CHART_HEIGHT, VISUAL),
            frame.note(SENT_LINE if data.moves else ""),
        ]
    )


VISUAL = Visual(
    key="who-paid",
    title="Who paid",
    widths=HALF_OR_FULL,
    height=theme.CHART_HEIGHT + WORDS_HEIGHT,
    read=read,
    draw=draw,
    empty_text="No spending in these dates.",
    hint=frame.CLICK_HINT,
    time_zoom=True,
    controls=(VIEW,),
    can_follow=("month", "counted_person"),
    can_show=has_two_people,
    window=estimate_window.build_window,
    usual_dates=date_choices.LAST_12_MONTHS,
    date_choices=(
        date_choices.LAST_12_MONTHS,
        date_choices.THIS_YEAR,
        date_choices.CUSTOM,
    ),
)
