"""From income to spending: where the money came from, where it went, what was kept.

A *Sankey* chart: streams as wide as their amounts run from income on the left into the
household in the middle, and out to spending and "Kept" on the right.
It is drawn without Plotly: every stream is a `<button>` cut to its shape
(`flow_shapes.py`), and every name and amount is ordinary text beside it.

Two drawings are built, one for a wide card and one for a narrow card, and the style
sheet shows the one that fits. When small streams are joined into "Everything else",
the drawing with all of them is built too and stays hidden until it is clicked
(`visuals.js`).
"""

import dataclasses
import json
import textwrap
from collections.abc import Mapping, Sequence

from dash import html

from app import theme
from app.components import people_names
from app.components.drill_down import shown_category
from app.components.transactions_grid import left_out_message
from app.visuals import flow_shapes
from app.visuals.frame import part_note, quiet_note
from app.visuals.visual import (
    HALF_OR_FULL,
    Control,
    DrawContext,
    Source,
    Visual,
)
from finance import money_streams, queries
from finance.money import format_money_sign, format_whole_dollars
from finance.money_streams import Stream, Streams
from finance.people import Household, can_compare_people

INCOME_BY_PERSON = "person"
INCOME_BY_SOURCE = "source"
SPENDING_BY_CATEGORY = "category"
SPENDING_BY_GROUP = "group"

INCOME = Control(
    "income",
    "Income by",
    ((INCOME_BY_PERSON, "Person"), (INCOME_BY_SOURCE, "Source")),
    INCOME_BY_PERSON,
    shows_label=True,
    can_show=can_compare_people,
    # By person, somebody who lives alone would have one single stream.
    when_hidden=INCOME_BY_SOURCE,
)
SPENDING = Control(
    "spending",
    "Spending by",
    ((SPENDING_BY_CATEGORY, "Categories"), (SPENDING_BY_GROUP, "Groups")),
    SPENDING_BY_CATEGORY,
    shows_label=True,
)

TOTAL_INCOME_WORDS = "Total income"
TOTAL_WORDS = "Total"
SHOW_FEWER = "Show fewer"
# Names on the left, when one of them is joint: about how many letters fit in a line in
# a card of 460 px (a window of 600 px), how many lines a row has room for, and the
# height of one more, in pixels.
LETTERS_IN_LINE = 21
USUAL_NAME_LINES = 2
NAME_LINE_PX = 18.0
# What `visuals.js` reads: which of the two drawings a click shows.
OPEN = "open"
CLOSED = "closed"
# How much of the card's white is mixed into a group's color, to calm the streams.
STREAM_PALENESS = 0.3
# How far "Kept" goes from the lightest savings shade toward the middle one.
KEPT_DEPTH = 0.6
# The drawn height in a wide window with many streams. It holds the room until the
# chart arrives; then `fern.css` lets the chart take exactly its own height.
HEIGHT = 787

# Two people can only be together in one way; three can form several groups.
PEOPLE_WITH_ONE_GROUP = 2


def read(
    source: Source, filters: queries.Filters, controls: Mapping[str, str]
) -> Streams:
    """Read the streams, both sides adding up to the same cents."""
    return queries.get_money_streams(
        source.connection,
        filters,
        by_source=controls[INCOME.key] == INCOME_BY_SOURCE,
        by_group=controls[SPENDING.key] == SPENDING_BY_GROUP,
        read_rows=source.read_rows,
    )


# --- What each stream is called and colored ---------------------------------------


def _names(streams: Streams, household: Household) -> dict[Stream, str]:
    """Write each stream's name as the screen shows it.

    A person's stream shows the person's name. A source that several people have
    gets the owner behind it, such as "Salary (Ana)".
    """
    owners: dict[str, set[str]] = {}
    for one in streams.all_incoming:
        if one.person is not None:
            owners.setdefault(one.name, set()).add(one.person)
    names = {}
    for one in (*streams.incoming, *streams.all_incoming):
        name = one.name
        if name == one.person:
            name = people_names.owner_name(household, one.person)
        else:
            name = shown_category(name)
            if one.person is not None and len(owners.get(one.name, ())) > 1:
                owner = people_names.owner_name(household, one.person)
                name = f"{name} ({owner})"
        names[one] = name
    for one in (*streams.outgoing, *streams.all_outgoing):
        names[one] = shown_category(one.name)
    return names


def _income_color(one: Stream, streams: Streams, household: Household) -> str:
    """Give an income stream its person's color: a shade per source.

    One stream for all of a person's income is light. From three people on there can be
    several joint groups. Those have their full color, as in the other charts, because a
    light shade of one group could be the color of another.
    """
    family = theme.family_of(household, one.person)
    if one.name == one.person:
        can_be_several = len(household.people) > PEOPLE_WITH_ONE_GROUP
        if can_be_several and not household.is_person(one.person):
            return family.main
        return family.light
    # The person's sources, largest first, give the rank.
    own = sorted(
        (other for other in streams.all_incoming if other.person == one.person),
        key=lambda other: (-other.cents, other.name),
    )
    return theme.person_source_shade(family, own.index(one), len(own))


def _color(
    one: Stream,
    streams: Streams,
    group_numbers: Mapping[str, int],
    household: Household,
) -> str:
    """Give a stream its color."""
    if one.kind == money_streams.KIND_INCOME:
        return _income_color(one, streams, household)
    if one.kind == money_streams.KIND_SPENDING:
        color = theme.group_color(one.category_group, group_numbers)
        return theme.blend(color, theme.CARD_COLOR, STREAM_PALENESS)
    if one.kind == money_streams.KIND_KEPT:
        # A grey-blue between the two lighter savings shades, as the sketch draws it.
        return theme.blend(*theme.SAVINGS_GRADIENT[:2], KEPT_DEPTH)
    return theme.NEUTRAL_GRADIENT[1]


def _is_joint(one: Stream, household: Household) -> bool:
    """Say whether an income stream belongs to several people together."""
    return len(household.members.get(one.person, ())) > 1


def _room_for_names(names: Sequence[str], size: flow_shapes.Size) -> flow_shapes.Size:
    """Make the left rows higher when a name needs more than the usual two lines.

    Without this the names of many people together would run into the next label.

    Args:
        names: The names on the left side.
        size: Wide or narrow.

    Returns:
        The same size, or one with higher rows on the left.
    """
    lines = max((len(textwrap.wrap(one, LETTERS_IN_LINE)) for one in names), default=0)
    if lines <= USUAL_NAME_LINES:
        return size
    extra = (lines - USUAL_NAME_LINES) * NAME_LINE_PX
    return dataclasses.replace(size, left_row=size.left_row + extra)


# --- The parts of one drawing -------------------------------------------------------


def _notes(one: Stream) -> dict[str, str]:
    """Say what an element stands for, so that `visuals.js` can find and select it."""
    if one.kind == money_streams.KIND_EVERYTHING_ELSE:
        held = [other.target.as_point() for other in one.holds if other.target]
        return {"data-holds": json.dumps(held), "data-opens": OPEN}
    if one.target is None:
        return {}
    return part_note(one.target)


def _amount(cents: int, currency: str, class_name: str) -> html.Span:
    """Write whole dollars; the browser shows the cents while the pointer is on it."""
    exact = format_money_sign(cents, currency)
    return html.Span(format_whole_dollars(cents), title=exact, className=class_name)


def _label(
    one: Stream,
    name: str,
    shape: flow_shapes.Shape,
    currency: str,
) -> html.Button | html.Div:
    """Build a stream's name and amount, beside its outer end.

    A stream that can be clicked gets a button, so the keyboard reaches it.
    """
    content = [
        html.Span(name, className=theme.FLOW_NAME_CLASS),
        _amount(one.cents, currency, theme.FLOW_AMOUNT_CLASS),
    ]
    style = {"top": f"{shape.row_top:.1f}px", "height": f"{shape.row_height:.1f}px"}
    notes = _notes(one)
    if not notes:
        return html.Div(content, className=theme.FLOW_LABEL_CLASS, style=style)
    if one.target is not None:
        notes["aria-pressed"] = "false"
    return html.Button(
        content,
        type="button",
        className=theme.FLOW_LABEL_CLASS,
        style=style,
        **notes,
    )


def _stream(
    one: Stream, name: str, shape: flow_shapes.Shape, color: str
) -> html.Button | html.Div:
    """Build the colored shape of one stream."""
    style = {"background": color, "clipPath": flow_shapes.clip_path(shape)}
    notes = _notes(one)
    if not notes:
        return html.Div(className=theme.FLOW_STREAM_CLASS, style=style)
    # The label beside it is the button for keyboard and screen reader.
    return html.Button(
        type="button",
        tabIndex=-1,
        title=f"{name}: {format_whole_dollars(one.cents)}",
        className=f"{theme.FLOW_STREAM_CLASS} {theme.FLOW_CLICKABLE_CLASS}",
        style=style,
        **notes,
    )


def _middle(streams: Streams, bar: flow_shapes.Bar) -> list[html.Div]:
    """Build the middle bar and the words above it."""
    words = TOTAL_INCOME_WORDS if streams.is_only_income else TOTAL_WORDS
    place = {"left": f"{bar.across:.2f}%"}
    label = html.Div(
        [
            html.Div(words, className=theme.FLOW_NAME_CLASS),
            _amount(streams.total_cents, streams.currency, theme.FLOW_AMOUNT_CLASS),
        ],
        className=theme.FLOW_TOTAL_CLASS,
        style={**place, "top": f"{bar.top - flow_shapes.TOP_ROOM + 4:.1f}px"},
    )
    height = {"top": f"{bar.top:.1f}px", "height": f"{bar.height:.1f}px"}
    upright = html.Div(className=theme.FLOW_BAR_CLASS, style={**place, **height})
    return [label, upright]


def _drawing(
    streams: Streams,
    incoming: Sequence[Stream],
    outgoing: Sequence[Stream],
    size: flow_shapes.Size,
    group_numbers: Mapping[str, int],
    household: Household,
) -> html.Div:
    """Build one drawing: left labels, the streams, right labels.

    Args:
        streams: Everything read, for names, colors and the total.
        incoming: The left side as this drawing shows it.
        outgoing: The right side as this drawing shows it.
        size: Wide or narrow.
        group_numbers: The color number of each category group.
        household: The people, for their names and colors.

    Returns:
        The drawing.
    """
    columns = [
        [one.cents for one in incoming],
        [streams.total_cents],
        [one.cents for one in outgoing],
    ]
    names = _names(streams, household)
    has_joint = any(_is_joint(one, household) for one in incoming)
    roomy = size
    if has_joint:
        roomy = _room_for_names([names[one] for one in incoming], size)
    drawn = flow_shapes.lay_out(columns, roomy)
    by_column = {0: list(incoming), 2: list(outgoing)}
    labels: dict[int, list] = {0: [], 2: []}
    shapes = []
    for shape in drawn.shapes:
        one = by_column[shape.column][shape.position]
        color = _color(one, streams, group_numbers, household)
        shapes.append(_stream(one, names[one], shape, color))
        label = _label(one, names[one], shape, streams.currency)
        labels[shape.column].append(label)

    height = {"height": f"{drawn.height:.0f}px"}
    canvas = html.Div(
        [html.Div(shapes, **{"aria-hidden": "true"}), *_middle(streams, drawn.bars[0])],
        className=theme.FLOW_CANVAS_CLASS,
        style=height,
    )
    sides = [
        html.Div(labels[column], className=side_class, style=height)
        for column, side_class in (
            (0, theme.FLOW_LEFT_CLASS),
            (2, theme.FLOW_RIGHT_CLASS),
        )
    ]
    look = (
        theme.FLOW_WIDE_CLASS if size is flow_shapes.WIDE else theme.FLOW_NARROW_CLASS
    )
    if has_joint:
        look = f"{look} {theme.FLOW_JOINT_CLASS}"
    return html.Div([sides[0], canvas, sides[1]], className=look)


def _state(streams: Streams, state: str, context: DrawContext) -> html.Div:
    """Build both sizes of the chart, closed or with "Everything else" open."""
    is_open = state == OPEN
    incoming = streams.all_incoming if is_open else streams.incoming
    outgoing = streams.all_outgoing if is_open else streams.outgoing
    parts: list = [
        _drawing(
            streams, incoming, outgoing, size, context.group_numbers, context.household
        )
        for size in (flow_shapes.WIDE, flow_shapes.NARROW)
    ]
    if is_open:
        fewer = html.Button(
            SHOW_FEWER,
            type="button",
            className=theme.FLOW_FEWER_CLASS,
            **{"data-opens": CLOSED},
        )
        parts.append(fewer)
    return html.Div(parts, hidden=is_open, **{"data-flow-state": state})


def draw(streams: Streams, context: DrawContext) -> html.Div | None:
    """Draw the streams.

    Args:
        streams: From `read`.
        context: The groups' color numbers and the people.

    Returns:
        The chart, or None when there is nothing in the dates.
    """
    left_out = left_out_message(streams.rows_left_out, streams.currency)
    if not streams.total_cents:
        return html.Div(quiet_note(left_out)) if left_out else None
    states = [_state(streams, CLOSED, context)]
    has_more = (
        streams.all_incoming != streams.incoming
        or streams.all_outgoing != streams.outgoing
    )
    if has_more:
        states.append(_state(streams, OPEN, context))
    if left_out:
        states.append(html.P(left_out, className=theme.VISUAL_NOTE_CLASS))
    return html.Div(states, className=theme.FLOW_CLASS)


VISUAL = Visual(
    key="money-flow",
    title="From income to spending",
    widths=HALF_OR_FULL,
    height=HEIGHT,
    read=read,
    draw=draw,
    empty_text="No income or spending in these dates.",
    controls=(INCOME, SPENDING),
    has_person=True,
    can_follow=("category_group", "category", "person", "source"),
)
