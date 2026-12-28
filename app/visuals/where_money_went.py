"""Where the money went: a ring of spending by group, its list, and three totals.

The ring and the list show the same
groups; clicking one selects it everywhere. It is drawn without Plotly, so it is there
before anything has to be downloaded.

The figures are the same ones "Spending by category" shows on Groups: both come from
`queries.get_spending_by_group`.
"""

import dataclasses
from collections.abc import Mapping

from dash import html

from app import theme
from app.components.transactions_grid import left_out_message
from app.visuals import ring
from app.visuals.frame import part_note, quiet_note
from app.visuals.visual import FULL_ONLY, DrawContext, Source, Visual
from finance import queries
from finance.money import format_money_sign, format_whole_dollars
from finance.queries import TARGET_SPENDING, ChartTarget

NOTHING_TEXT = "No spending in these dates."
RING_NAME = "Ring of spending by group. The list beside it has the same figures."


@dataclasses.dataclass(frozen=True)
class GroupLine:
    """One group and its spending in whole cents, below zero after large refunds."""

    name: str
    cents: int


@dataclasses.dataclass(frozen=True)
class MoneyWent:
    """What the visual needs: the groups, largest first, and the totals."""

    groups: tuple[GroupLine, ...]
    summary: queries.MoneySummary


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, str]
) -> MoneyWent:
    """Read the spending of each group, and money in, out and kept.

    Args:
        source: The connection and the shared rows.
        filters: The dates and the refund choice.
        _controls: Not used: this visual has no switches.

    Returns:
        The figures. A group at exactly zero is left out; the list still adds up.
    """
    frame = queries.get_spending_by_group(source.connection, filters, source.read_rows)
    lines = []
    for row in frame.to_dict("records"):
        cents = int(row["spent_cents"])
        if cents != 0:
            lines.append(GroupLine(row["category_group"], cents))
    # Largest first; two equal amounts stand in the order of their names.
    lines.sort(key=lambda line: (-line.cents, line.name))
    summary = queries.get_money_summary(source.connection, filters, source.read_rows)
    return MoneyWent(tuple(lines), summary)


def _part(line: GroupLine) -> dict[str, str]:
    """Say what a slice or a line of the list stands for."""
    return part_note(ChartTarget(TARGET_SPENDING, category_group=line.name))


def _amount(cents: int, class_name: str) -> html.Span:
    """Write whole dollars; the browser shows the cents while the pointer is on it."""
    exact = format_money_sign(cents, queries.DEFAULT_REPORTING_CURRENCY)
    return html.Span(format_whole_dollars(cents), title=exact, className=class_name)


def _slices(lines: tuple[GroupLine, ...], colors: Mapping[str, str]) -> list:
    """Build one button per group above zero, each cut to its slice."""
    shown = [line for line in lines if line.cents > 0]
    buttons = []
    for line, one in zip(
        shown, ring.slices([line.cents for line in shown]), strict=True
    ):
        buttons.append(
            html.Button(
                type="button",
                # The list has the same buttons with words, so the keyboard and a
                # screen reader use those.
                tabIndex=-1,
                title=line.name,
                className=theme.RING_SLICE_CLASS,
                style={
                    "background": colors[line.name],
                    "clipPath": ring.clip_path(one),
                },
                **_part(line),
            )
        )
    return buttons


def _middle(label: str, cents: int, **notes: object) -> html.Div:
    """Build the words in the middle of the ring: what, and how much."""
    return html.Div(
        [
            html.Div(label, className=theme.RING_LABEL_CLASS),
            _amount(cents, theme.RING_TOTAL_CLASS),
        ],
        className=theme.RING_MIDDLE_CLASS,
        **notes,
    )


def _ring(data: MoneyWent, context: DrawContext, colors: Mapping[str, str]) -> html.Div:
    """Build the ring with its total, and a hidden middle for each group.

    `visuals.js` shows a group's own middle while that group is selected.
    """
    middles = [
        _middle(
            f"Spent {context.period_text}",
            data.summary.out_cents,
            **{"data-when-none": "true"},
        )
    ]
    for line in data.groups:
        only_for = _part(line)["data-part"]
        middles.append(
            _middle(line.name, line.cents, hidden=True, **{"data-only-for": only_for})
        )
    slices = html.Div(_slices(data.groups, colors), **{"aria-hidden": "true"})
    return html.Div(
        [slices, *middles],
        role="group",
        className=theme.RING_CLASS,
        **{"aria-label": RING_NAME},
    )


def _list(data: MoneyWent, colors: Mapping[str, str]) -> html.Div:
    """Build the list: one button per group with its color, name and amount."""
    lines = []
    for line in data.groups:
        dot = html.Span(
            className=theme.GROUP_DOT_CLASS, style={"background": colors[line.name]}
        )
        name = html.Span(line.name, className=theme.GROUP_NAME_CLASS)
        lines.append(
            html.Button(
                [dot, name, _amount(line.cents, theme.GROUP_AMOUNT_CLASS)],
                type="button",
                className=theme.GROUP_LINE_CLASS,
                **_part(line),
                **{"aria-pressed": "false"},
            )
        )
    return html.Div(lines, className=theme.GROUP_LIST_CLASS)


def _total(label: str, cents: int, is_good: bool = False) -> html.Div:
    """Build one of the three totals under the ring."""
    look = theme.TOTAL_GOOD_CLASS if is_good else theme.TOTAL_AMOUNT_CLASS
    return html.Div(
        [html.Span(label, className=theme.TOTAL_LABEL_CLASS), _amount(cents, look)]
    )


def draw(data: MoneyWent, context: DrawContext) -> html.Div:
    """Draw the ring, the list and the totals.

    Args:
        data: From `read`.
        context: The dates in words, and the groups' color numbers.

    Returns:
        The ring beside its list, and the totals under them. Without spending a quiet
        sentence stands in place of the ring; the date menu above it still works.
    """
    colors = {
        line.name: theme.group_color(line.name, context.group_numbers)
        for line in data.groups
    }
    summary = data.summary
    if data.groups:
        row = [_ring(data, context, colors), _list(data, colors)]
    else:
        row = [quiet_note(NOTHING_TEXT)]
    totals = [
        _total("Money in", summary.in_cents),
        _total("Money out", summary.out_cents),
        _total("Kept", summary.kept_cents, is_good=summary.kept_cents > 0),
    ]
    parts = [
        html.Div(row, className=theme.RING_ROW_CLASS),
        html.Div(totals, className=theme.TOTALS_CLASS),
    ]
    left_out = left_out_message(summary.rows_left_out, summary.currency)
    if left_out:
        # Two classes: one lines the sentence up with the totals, one makes it quiet.
        look = f"{theme.VISUAL_NOTE_CLASS} {theme.VISUAL_QUIET_CLASS}"
        parts.append(html.P(left_out, className=look))
    return html.Div(parts)


VISUAL = Visual(
    key="where-money-went",
    title="Where the money went",
    widths=FULL_ONLY,
    height=612,
    read=read,
    draw=draw,
    can_follow=("category_group",),
)
