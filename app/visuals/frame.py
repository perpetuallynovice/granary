"""The shared frame of every visual: title, menus, outline, and its quiet messages.

How it fits the app: a visual only draws its own picture. Everything around it is built
here, the same for all, so the page looks like one thing and a new chart has nothing to
copy.

Ideas a beginner needs:

- A *pattern-matching id* is a Dash id written as a dictionary, such as
  `{"type": "visual-body", "place": "ring"}`. The callbacks in `page.py` name the type
  and leave the place open (`MATCH`), so one callback serves every visual.
- An *outline* is a pale empty shape of the chart's size. It holds the room until the
  chart arrives, so nothing on the page jumps.
- A `data-...` attribute is a note on a page element that scripts can read. The browser
  scripts `visuals.js` and `visual_loading.js` find their way by them.
"""

import datetime
import json

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import dcc, html
from dash.development.base_component import Component

from app import theme
from app.components.chart_card import (
    DEFAULT_GRAPH_CONFIG,
    ZOOM_HINT,
    ZOOM_RESET_LABEL,
)
from app.components.transactions_grid import TRANSACTIONS_ADDRESS
from app.visuals.visual import (
    PERSON_CONTROL,
    Control,
    PlacedVisual,
    PlaceSettings,
    Visual,
)
from finance import date_choices, queries, refund_choice
from finance.people import Household, can_compare_people

# The "type" part of each pattern-matching id.
PLACE_TYPE = "visual-place"
SETTINGS_TYPE = "visual-settings"
TURN_TYPE = "visual-turn"
BODY_TYPE = "visual-body"
DATES_TYPE = "visual-dates"
START_TYPE = "visual-start"
END_TYPE = "visual-end"
DATES_LABEL_TYPE = "visual-dates-label"
MESSAGE_TYPE = "visual-message"
CONTROL_TYPE = "visual-control"
# What a focusing place is to show alone. `visuals.js` writes it, `draw_place` reads it.
FOCUS_TYPE = "visual-focus"

# These exist once per page: what is selected, what to open, and the label's parts.
SELECTION_ID = "visual-selection"
OPEN_ID = "visual-open"
REFUNDS_ID = "visual-refunds"
REFUNDS_HOLDER_ID = "visual-refunds-holder"
LABEL_ID = "visual-label"
LABEL_WORDS_ID = "visual-label-words"
LABEL_LINK_ID = "visual-label-link"
LABEL_OPEN_ID = "visual-label-open"
REFUNDS_LABEL = "Refunds:"
REFUND_WORDS = (
    (refund_choice.WITH_PURCHASE, "with their purchase"),
    (refund_choice.ON_ARRIVAL, "when they arrived"),
)
SEE_TRANSACTIONS = "See transactions"
CLEAR_NAME = "Clear the selection"

DATE_LABELS = {
    date_choices.LAST_12_MONTHS: "Last 12 months",
    date_choices.THIS_YEAR: "This year",
    date_choices.LAST_MONTH: "Last month",
    date_choices.LAST_7_DAYS: "Last 7 days",
    date_choices.EVERYTHING: "Everything",
    date_choices.CUSTOM: "Custom range",
}
FAILED_TEXT = "This chart could not be shown. Reload the page to try again."
LOADING_TEXT = "Loading"
# How to use a chart whose parts can be selected.
CLICK_HINT = "Click to select, double-click to see its transactions"
FROM_LABEL = "From"
TO_LABEL = "To"

# What a body holds, written in its `data-state` for the loading script.
STATE_OUTLINE = "outline"
STATE_DRAWN = "drawn"
STATE_EMPTY = "empty"
STATE_FAILED = "failed"


def part_id(part_type: str, place: str) -> dict:
    """Build the id of one part of a place.

    Args:
        part_type: One of the `..._TYPE` names above.
        place: The place's key.

    Returns:
        The id as a dictionary.
    """
    return {"type": part_type, "place": place}


def control_id(place: object, control: object) -> dict:
    """Build the id of one switch of a place."""
    return {"type": CONTROL_TYPE, "place": place, "control": control}


def part_note(part: queries.ChartTarget) -> dict[str, str]:
    """Write what an element stands for, so that it can be selected.

    Args:
        part: The part of the chart, such as "spending in the group Food".

    Returns:
        The attribute to give the element: `html.Button(..., **part_note(part))`.
    """
    return {"data-part": json.dumps(part.as_point())}


def person_control(household: Household) -> Control:
    """Build the person choice: everyone, then each person by name."""
    options = [(queries.EVERYONE, "Everyone")]
    options += [(person.person_id, person.name) for person in household.people]
    return Control(PERSON_CONTROL, "Person", tuple(options), queries.EVERYONE)


def switch(
    component_id: object,
    label: str,
    options: list,
    value: str,
    is_remembered: bool = False,
) -> html.Div:
    """Build a row of choices of which one is on.

    Underneath they are radio buttons, so the arrow keys work. Bootstrap's `btn-check`
    hides the round button itself, and `fern.css` draws the words as a pill.

    Args:
        component_id: The id of the radio buttons.
        label: What is being chosen, read aloud by a screen reader.
        options: The choices, as (value, words shown).
        value: The value that is on.
        is_remembered: True when the browser tab itself keeps the choice. The switches
            of a chart do not need it: the chart's Store remembers them.

    Returns:
        The switch.
    """
    radio = dbc.RadioItems(
        id=component_id,
        options=[{"value": key, "label": words} for key, words in options],
        value=value,
        inline=True,
        inputClassName="btn-check",
        labelClassName=theme.SEGMENT_CLASS,
        persistence=is_remembered,
        persistence_type="session",
    )
    return html.Div(
        radio, role="group", className=theme.SEGMENTS_CLASS, **{"aria-label": label}
    )


def dates_label(settings: PlaceSettings, visual: Visual) -> str:
    """Write what the date button shows.

    Args:
        settings: The settings of the place.
        visual: The visual there; a switch in its date menu may add words.

    Returns:
        The choice or a custom range's dates, such as "Last 12 months, by month".
    """
    if settings.dates == date_choices.CUSTOM:
        words = [date_choices.range_text(settings.start, settings.end)]
    else:
        words = [DATE_LABELS[settings.dates]]
    for control in visual.controls:
        if control.button_word:
            chosen = dict(control.options)[settings.controls[control.key]]
            words.append(f"{control.button_word} {chosen.lower()}")
    return ", ".join(words)


def _date_box(part_type: str, place: str, label: str) -> html.Label:
    """Build the From or the To box of a custom range."""
    box = dbc.Input(id=part_id(part_type, place), type="date")
    return html.Label([html.Span(label), box], className=theme.DATE_BOX_CLASS)


def _menu_switch(place: str, control: Control) -> html.Div:
    """Build a switch that stands inside the date menu, under its own words."""
    choices = dbc.RadioItems(
        id=control_id(place, control.key),
        options=[{"value": key, "label": text} for key, text in control.options],
        value=control.usual,
    )
    heading = html.Div(control.label, className=theme.VISUAL_QUIET_CLASS)
    return html.Div(
        [heading, choices],
        role="group",
        className=theme.DATE_SWITCH_CLASS,
        **{"aria-label": control.label},
    )


def date_menu(place: str, visual: Visual) -> html.Details:
    """Build the date button of a place and the menu it opens.

    A `<details>` element is the browser's own "click to open": it works with the
    keyboard and needs no callback.

    Args:
        place: The place's key.
        visual: The visual there: its title (so a screen reader can tell the menus
            apart), its date choices and any switch that belongs in the menu.

    Returns:
        The menu, closed, on the visual's usual dates.
    """
    choices = dbc.RadioItems(
        id=part_id(DATES_TYPE, place),
        options=[
            {"value": key, "label": DATE_LABELS[key]} for key in visual.date_choices
        ],
        value=visual.usual_dates,
    )
    # `fern.css` shows the two boxes only while "Custom range" is chosen.
    boxes = html.Div(
        [
            _date_box(START_TYPE, place, FROM_LABEL),
            _date_box(END_TYPE, place, TO_LABEL),
        ],
        className=theme.DATE_BOXES_CLASS,
    )
    switches = [
        _menu_switch(place, control)
        for control in visual.controls
        if control.is_in_date_menu
    ]
    message = html.Div(
        id=part_id(MESSAGE_TYPE, place),
        className=theme.PROBLEM_TEXT_CLASS,
        role="alert",
    )
    summary = html.Summary(
        [
            html.Span(f"Dates of {visual.title}: ", className="visually-hidden"),
            html.Span(
                dates_label(PlaceSettings.usual(visual), visual),
                id=part_id(DATES_LABEL_TYPE, place),
            ),
        ],
        className=theme.DATE_BUTTON_CLASS,
    )
    inside = [choices, boxes, *switches, message]
    return html.Details(
        [summary, html.Div(inside, className=theme.DATE_LIST_CLASS)],
        className=theme.DATE_MENU_CLASS,
    )


def _tick_box(place: str, control: Control) -> html.Div:
    """Build one box to tick, with its words beside it."""
    box = dbc.Checkbox(
        id=control_id(place, control.key), label=control.label, value=control.usual
    )
    return html.Div(box, className=theme.TICK_BOX_CLASS)


def _title(visual: Visual, shows_title: bool) -> html.Div:
    """Build the title with its quiet lines, or the quiet lines alone."""
    lines: list = [html.H2(visual.title)] if shows_title else []
    if visual.subtitle:
        lines.append(html.Div(visual.subtitle, className=theme.VISUAL_QUIET_CLASS))
    # The two hints share one line, so a chart never gains a line.
    hints = [visual.hint] if visual.hint else []
    if visual.time_zoom:
        hints.append(ZOOM_HINT)
    if hints:
        text = theme.HINT_SEPARATOR.join(hints)
        lines.append(html.Div(text, className=theme.VISUAL_QUIET_CLASS))
    return html.Div(lines, className=theme.VISUAL_TITLE_CLASS)


def _header(
    placed: PlacedVisual, visual: Visual, household: Household, shows_title: bool
) -> html.Div:
    """Build the row above a chart: title, switches, "Show all" and the date menu."""
    controls = [one for one in visual.controls if one.can_show(household)]
    if visual.has_person and can_compare_people(household):
        controls.insert(0, person_control(household))
    tools: list = []
    if visual.time_zoom:
        # `time_zoom.js` shows this button while the chart is zoomed.
        tools.append(
            html.Button(
                ZOOM_RESET_LABEL,
                type="button",
                hidden=True,
                className=theme.SHOW_ALL_BUTTON_CLASS,
            )
        )
    for control in controls:
        if control.is_in_date_menu:
            continue
        if control.is_tick_box:
            tools.append(_tick_box(placed.place, control))
            continue
        choices = switch(
            control_id(placed.place, control.key),
            control.label,
            list(control.options),
            control.usual,
        )
        if control.shows_label:
            words = html.Span(f"{control.label}:", className=theme.VISUAL_QUIET_CLASS)
            choices = html.Div([words, choices], className=theme.LABELLED_SWITCH_CLASS)
        if control.not_in_focus:
            choices = html.Div(choices, className=theme.NOT_IN_FOCUS_CLASS)
        tools.append(choices)
    # A visual without dates keeps its menu out of sight: the callbacks that serve every
    # place expect it to be there.
    tools.append(html.Div(date_menu(placed.place, visual), hidden=not visual.has_dates))
    return html.Div(
        [
            _title(visual, shows_title),
            html.Div(tools, className=theme.VISUAL_TOOLS_CLASS),
        ],
        className=theme.VISUAL_HEADER_CLASS,
    )


def outline() -> html.Div:
    """Build the pale shape that holds a chart's room until it is drawn."""
    words = html.Span(LOADING_TEXT, className="visually-hidden")
    return html.Div(
        words, className=theme.OUTLINE_CLASS, **{"data-state": STATE_OUTLINE}
    )


def quiet_note(text: str) -> html.P:
    """Build the sentence that stands in place of a chart without anything to draw."""
    return html.P(text, className=theme.EMPTY_NOTE_CLASS)


def note(text: str) -> html.P | None:
    """Build a sentence above or below a chart, or nothing when there is no text."""
    return html.P(text, className=theme.VISUAL_NOTE_CLASS) if text else None


def text_block(parts: list) -> html.Div:
    """Build the inside of a visual that is made of words or a table, not a chart."""
    return html.Div(parts, className=theme.VISUAL_NOTE_CLASS)


def drawn(content: Component | None, visual: Visual) -> html.Div:
    """Wrap what a visual drew, or its quiet sentence when it drew nothing.

    Args:
        content: What `draw` returned.
        visual: The visual.

    Returns:
        The new content of the place's body.
    """
    state = STATE_DRAWN
    if content is None:
        content, state = quiet_note(visual.empty_text), STATE_EMPTY
    return html.Div(content, **{"data-state": state})


def failed() -> html.Div:
    """Build the message for a chart that could not be drawn. It names no data."""
    return html.Div(quiet_note(FAILED_TEXT), **{"data-state": STATE_FAILED})


def chart(
    figure: go.Figure,
    height: int,
    visual: Visual,
    graph_config: dict | None = None,
) -> dcc.Graph:
    """Build a Plotly chart the way every visual shows one.

    Args:
        figure: The finished figure.
        height: Its height in pixels.
        visual: The visual it belongs to (it says whether a drag zooms).
        graph_config: Plotly settings laid over the app's usual ones.

    Returns:
        The graph.
    """
    config = dict(DEFAULT_GRAPH_CONFIG)
    if visual.time_zoom:
        # `time_zoom.js` undoes a zoom; Plotly's own way goes back too far.
        config["doubleClick"] = False
    config.update(graph_config or {})
    classes = []
    if visual.hint:
        classes.append(theme.CLICKABLE_CHART_CLASS)
    if visual.time_zoom:
        classes.append(theme.TIME_ZOOM_CHART_CLASS)
    return dcc.Graph(
        figure=figure,
        config=config,
        responsive=True,
        style={"height": f"{height}px"},
        className=" ".join(classes) or None,
    )


def refund_switch() -> html.Div:
    """Build the page's refund switch, hidden until its callback says it is needed."""
    choices = switch(
        REFUNDS_ID,
        REFUNDS_LABEL,
        list(REFUND_WORDS),
        refund_choice.WITH_PURCHASE,
        is_remembered=True,
    )
    return html.Div(
        [html.Span(REFUNDS_LABEL, className=theme.VISUAL_QUIET_CLASS), choices],
        id=REFUNDS_HOLDER_ID,
        hidden=True,
        className=theme.REFUND_SWITCH_CLASS,
    )


def selection_parts() -> list[Component]:
    """Build what a page needs once, so that parts of its charts can be selected.

    Returns:
        Two Stores the browser script writes to ("this was selected", "open this"), and
        the label at the bottom of the window, hidden until something is selected.
    """
    label = html.Div(
        [
            html.Span(id=LABEL_WORDS_ID, className=theme.SELECTION_WORDS_CLASS),
            # The dot and the link, hidden together for a part that opens nothing.
            html.Span(
                [
                    html.Span("\u00b7", **{"aria-hidden": "true"}),
                    dcc.Link(
                        SEE_TRANSACTIONS, id=LABEL_LINK_ID, href=TRANSACTIONS_ADDRESS
                    ),
                ],
                id=LABEL_OPEN_ID,
                className=theme.SELECTION_OPEN_CLASS,
            ),
            html.Span("\u00b7", **{"aria-hidden": "true"}),
            html.Button(
                "\u00d7",
                type="button",
                title=CLEAR_NAME,
                className=theme.SELECTION_CLEAR_CLASS,
                **{"aria-label": CLEAR_NAME},
            ),
        ],
        id=LABEL_ID,
        hidden=True,
        role="status",
        className=theme.SELECTION_LABEL_CLASS,
    )
    # "memory" means: forgotten as soon as the page is left.
    return [
        dcc.Store(id=SELECTION_ID, storage_type="memory"),
        dcc.Store(id=OPEN_ID, storage_type="memory"),
        label,
    ]


def build_place(
    placed: PlacedVisual,
    visual: Visual,
    household: Household,
    shows_title: bool = True,
    shares_row: bool = False,
) -> html.Section:
    """Build one place of a page: the frame with an outline in it.

    Args:
        placed: Where it stands and under which key.
        visual: The visual that belongs there.
        household: The people, for the choice of a person.
        shows_title: False when the page already shows this title as its heading. It is
            then left out here; everything else stays the same.
        shares_row: True when the page puts it beside its neighbor. It then takes half
            the row in a wide window; otherwise it always takes the whole row.

    Returns:
        The place. Its data is read later, when its turn comes.
    """
    place = placed.place
    usual = PlaceSettings.usual(visual)
    # `card` is Bootstrap's white box.
    classes = [theme.VISUAL_CLASS, "card"]
    if shares_row:
        classes.append(theme.VISUAL_HALF_CLASS)
    notes = {
        "data-place": place,
        "data-visual": visual.key,
        "data-can-follow": json.dumps(visual.can_follow),
        "data-can-focus": json.dumps(visual.can_focus),
    }
    if placed.anchor:
        notes["data-anchor"] = placed.anchor
    # A chart that zooms in time is always a Plotly chart, whatever its switches say.
    # `visual_loading.js` then fetches that large library early.
    if visual.time_zoom:
        notes["data-plotly"] = "yes"
    return html.Section(
        [
            # "session" means: the browser keeps it until the tab is closed.
            dcc.Store(
                id=part_id(SETTINGS_TYPE, place),
                storage_type="session",
                data=usual.as_store(),
            ),
            # A number the loading script raises when it is this visual's turn.
            dcc.Store(id=part_id(TURN_TYPE, place)),
            # "memory": a focus is forgotten as soon as the page is left.
            dcc.Store(id=part_id(FOCUS_TYPE, place), storage_type="memory"),
            _header(placed, visual, household, shows_title),
            html.Div(
                outline(),
                id=part_id(BODY_TYPE, place),
                className=theme.VISUAL_BODY_CLASS,
                style={"minHeight": f"{visual.height}px"},
            ),
        ],
        id=part_id(PLACE_TYPE, place),
        className=" ".join(classes),
        **notes,
    )


def date_text(settings: PlaceSettings, today: datetime.date) -> str:
    """Write a place's dates so that they can follow a word such as "Spent"."""
    start, end = settings.date_range(today)
    return date_choices.describe(settings.dates, start, end)
