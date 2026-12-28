"""A page made from a list of visuals, and the callbacks that serve all of them.

How it fits the app: a page such as Overview hands its list of placed visuals to
`build`. Each one becomes a frame with an outline. Then the browser script
`visual_loading.js` gives the places their turn, one after the other from the top, and
the callback `draw_place` below answers with the drawn chart.

The first visual that is shown gives the page its heading: its title stands above its
card instead of inside it. Only `build` knows which one is first. The visual itself does
not, so any visual can be moved to the top.

Two visuals made for half the width share a row when they stand next to each other. Any
other visual fills its row, so no order of the list leaves a hole. That too goes by
position, and only `build` knows it.

Two Dash ideas a beginner needs:

- A *callback* is a function Dash runs when something on the page changes.
- `MATCH` in an id means "whichever place it was". The callback then runs for that one
  place only, so charts can neither block nor break one another.

What happens when a person changes a date or a switch:

1. `keep_settings` puts all choices of that place into the place's Store.
2. The changed Store makes `draw_place` draw that chart again.

What happens when a person selects a part of a chart: `visuals.js` highlights it
everywhere at once, without asking Python. It then puts the part into a Store, and
`show_label` answers with the words and the link at the bottom of the window. A double
click goes through `open_rows` instead.

When the page opens, the browser fills the Stores with what this tab remembers. A small
function in `visuals.js` then sets the menus to match.
"""

import datetime
import logging
import uuid
from collections.abc import Sequence

import dash
from dash import ALL, MATCH, ClientsideFunction, Input, Output, State, html
from dash.development.base_component import Component
from dash.exceptions import PreventUpdate

from app import theme
from app.components import drill_down, page_heading
from app.components.filter_bar import START_DATE_AFTER_END_MESSAGE
from app.database import open_connection, read_household
from app.visuals import catalog, frame, reading, selection
from app.visuals.visual import (
    HALF_OR_FULL,
    PERSON_CONTROL,
    DrawContext,
    PlacedVisual,
    PlaceSettings,
    Visual,
)
from finance import date_choices, people, queries, refund_choice
from finance.account_totals import BalancePart
from finance.queries import TARGET_SPENDING, ChartTarget

logger = logging.getLogger(__name__)

# A year typed digit by digit is "0002", then "0020", then "0202". Those are real dates
# to Python, so a date before this year counts as not finished yet.
FIRST_YEAR = 1990


def _check_places(placed_visuals: Sequence[PlacedVisual]) -> None:
    """Refuse a page list with a mistake in it.

    Raises:
        ValueError: If a place is used twice or a visual does not exist.
    """
    seen = set()
    for placed in placed_visuals:
        if placed.place in seen:
            raise ValueError(f"The place {placed.place!r} is on this page twice")
        seen.add(placed.place)
        try:
            catalog.find(placed.visual)
        except KeyError as error:
            raise ValueError(str(error)) from None


def shares_row(places: Sequence[tuple[PlacedVisual, Visual]]) -> list[bool]:
    """Say which visuals of a page stand beside a neighbor.

    It walks down the list once. Two neighbors that can both be half as wide make a
    pair, and the walk goes on after them. So the third of three finds its neighbor
    taken and fills a row alone. A place with a row of its own (`own_row`) is never half
    of a pair. The order of the list never changes.

    Args:
        places: The placed visuals that are really shown, from top to bottom.

    Returns:
        For each visual, in the same order: True when it shares its row.
    """
    shares = [False] * len(places)
    position = 0
    while position < len(places) - 1:
        pair = places[position : position + 2]
        if all(v.widths == HALF_OR_FULL and not p.own_row for p, v in pair):
            shares[position] = shares[position + 1] = True
            position += 2
        else:
            position += 1
    return shares


def _windows(shown: Sequence[tuple[PlacedVisual, Visual]]) -> list[Component]:
    """Build the windows that the shown visuals need, each of them once.

    Two visuals, or two copies of one, can share a window: a second one would have the
    same ids.
    """
    different = dict.fromkeys(visual.window for _placed, visual in shown)
    return [build_window() for build_window in different if build_window]


def build(
    placed_visuals: Sequence[PlacedVisual],
    page_name: str = "",
    notice: Component | None = None,
) -> html.Div:
    """Build a page from its list of visuals.

    Args:
        placed_visuals: The visuals, from top to bottom.
        page_name: The heading for a page on which no visual can be shown.
        notice: A warning to show at the top of the page, or None.

    Returns:
        The heading and the frames, each with an outline. No visual's data is read here.
        The outer element has a `key` that is new on every call.

    Raises:
        ValueError: If a place is used twice or a visual does not exist.
    """
    _check_places(placed_visuals)
    shown: list[tuple[PlacedVisual, Visual]] = []
    with open_connection() as connection:
        household = people.read_household(connection)
        for placed in placed_visuals:
            visual = catalog.find(placed.visual)
            if visual.can_show(connection):
                shown.append((placed, visual))

    # The first visual's title becomes the page's heading, so its card leaves it out.
    title = shown[0][1].title if shown else page_name
    shares = shares_row(shown)
    places = []
    for position, (placed, visual) in enumerate(shown):
        place = frame.build_place(
            placed,
            visual,
            household,
            shows_title=position > 0,
            shares_row=shares[position],
        )
        places.append(place)

    heading = page_heading.heading(title, frame.refund_switch())
    visuals = html.Div(places, className=theme.VISUALS_CLASS)
    go_to_rows = drill_down.go_to_rows_location()
    # The notice comes first, so that nothing stands between a title and its card.
    # A "key" tells React (the browser library under Dash) which element is which.
    # Without a new one, going back to this page before the other page has arrived
    # makes React reuse what is on the screen. A reused Store gets its usual settings
    # again and writes them over what the tab remembers. A new key makes every visit
    # build a fresh page, whose Stores read the remembered settings.
    return html.Div(
        [
            notice,
            heading,
            visuals,
            go_to_rows,
            *frame.selection_parts(),
            *_windows(shown),
        ],
        key=uuid.uuid4().hex,
    )


def _typed_day(text: object) -> datetime.date | None:
    """Read a date box, or None while it is empty or half typed."""
    if not isinstance(text, str):
        return None
    try:
        day = datetime.date.fromisoformat(text)
    except ValueError:
        return None
    return day if day.year >= FIRST_YEAR else None


def _chosen_range(
    kept: PlaceSettings, start_text: object, end_text: object, today: datetime.date
) -> tuple[datetime.date, datetime.date]:
    """Give the dates of a custom range while a person is choosing them.

    An empty or half-typed box is not a mistake. The date it had counts until then; when
    "Custom range" was only just chosen, the range starts as the dates shown before.
    """
    shown_start, shown_end = kept.date_range(today)
    return _typed_day(start_text) or shown_start, _typed_day(end_text) or shown_end


def changed_settings(
    visual: Visual,
    kept: PlaceSettings,
    dates: str,
    typed: tuple[object, object],
    controls: dict[str, object],
    today: datetime.date,
    household: people.Household,
) -> tuple[PlaceSettings, str]:
    """Work out a place's settings after a person changed one of its menus.

    Args:
        visual: The visual at this place.
        kept: The settings until now.
        dates: The date choice now.
        typed: What the From and the To box hold.
        controls: The value of each switch on the page now, the person among them. A
            switch that is hidden from one person is missing here and keeps its value.
        today: Today's date.
        household: The people who can be chosen.

    Returns:
        The new settings, and a message ("" when all is well). From after To gives the
        message, and the chart keeps its last dates.
    """
    message = ""
    start = end = None
    if dates == date_choices.CUSTOM:
        start, end = _chosen_range(kept, *typed, today)
        if start > end:
            message = START_DATE_AFTER_END_MESSAGE
            dates, start, end = kept.dates, kept.start, kept.end

    controls = {**kept.controls, PERSON_CONTROL: kept.person, **controls}
    # Reading it back through `from_store` checks every value once more.
    changed = {
        "dates": dates,
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "person": controls[PERSON_CONTROL],
        "controls": controls,
    }
    return PlaceSettings.from_store(visual, changed, household), message


@dash.callback(
    Output(frame.part_id(frame.SETTINGS_TYPE, MATCH), "data"),
    Output(frame.part_id(frame.DATES_LABEL_TYPE, MATCH), "children"),
    Output(frame.part_id(frame.MESSAGE_TYPE, MATCH), "children"),
    Input(frame.part_id(frame.DATES_TYPE, MATCH), "value"),
    Input(frame.part_id(frame.START_TYPE, MATCH), "value"),
    Input(frame.part_id(frame.END_TYPE, MATCH), "value"),
    Input(frame.control_id(MATCH, ALL), "value"),
    State(frame.part_id(frame.SETTINGS_TYPE, MATCH), "data"),
    State(frame.part_id(frame.PLACE_TYPE, MATCH), "data-visual"),
    prevent_initial_call=True,
)
def keep_settings(
    dates: str,
    start_text: str | None,
    end_text: str | None,
    _control_values: list[str],
    kept: dict | None,
    visual_key: str,
) -> tuple:
    """Keep a place's choices after one of its menus changed.

    Args:
        dates: The date choice.
        start_text: The From box.
        end_text: The To box.
        _control_values: The switches' values. Which switch each belongs to is read
            from `dash.ctx`, because their number differs per visual.
        kept: The place's Store until now.
        visual_key: Which visual stands there.

    Returns:
        The new Store (left alone when nothing changed, so nothing is drawn again), the
        words on the date button, and the message.
    """
    visual = catalog.find(visual_key)
    household = read_household()
    controls = {
        item["id"]["control"]: item.get("value") for item in dash.ctx.inputs_list[3]
    }
    settings, message = changed_settings(
        visual,
        PlaceSettings.from_store(visual, kept, household),
        dates,
        (start_text, end_text),
        controls,
        datetime.date.today(),
        household,
    )
    data = settings.as_store()
    return (
        dash.no_update if data == kept else data,
        frame.dates_label(settings, visual),
        message,
    )


# When the browser has filled a Store from its memory, the menus have to show it. This
# runs in the browser, so it costs no request (`app/assets/visuals.js`).
dash.clientside_callback(
    ClientsideFunction(namespace="visuals", function_name="showSettings"),
    Output(frame.part_id(frame.DATES_TYPE, MATCH), "value"),
    Output(frame.part_id(frame.START_TYPE, MATCH), "value"),
    Output(frame.part_id(frame.END_TYPE, MATCH), "value"),
    Output(frame.control_id(MATCH, ALL), "value"),
    Input(frame.part_id(frame.SETTINGS_TYPE, MATCH), "modified_timestamp"),
    State(frame.part_id(frame.SETTINGS_TYPE, MATCH), "data"),
    State(frame.part_id(frame.DATES_TYPE, MATCH), "value"),
    State(frame.part_id(frame.START_TYPE, MATCH), "value"),
    State(frame.part_id(frame.END_TYPE, MATCH), "value"),
    State(frame.control_id(MATCH, ALL), "value"),
    prevent_initial_call=True,
)


def focus_from_store(
    visual: Visual, data: object, household: people.Household
) -> ChartTarget | None:
    """Read what a focusing place was told to show. Anything else counts as nothing.

    Args:
        visual: The visual at this place.
        data: What the browser sent; it may be anything.
        household: The people; a part of somebody it does not know counts as nothing.

    Returns:
        A spending target naming a group or a category, without a month, or None.
    """
    part = drill_down.known_target(data, household)
    if part is None or part.kind != TARGET_SPENDING or part.counted_person:
        return None
    named = {"category_group": part.category_group, "category": part.category}
    if not any(named[field] for field in visual.can_focus if field in named):
        return None
    return ChartTarget(TARGET_SPENDING, **named)


def draw_visual(
    visual: Visual,
    place: str,
    settings: PlaceSettings,
    refunds: str,
    focus: ChartTarget | None = None,
) -> html.Div:
    """Read a visual's data and draw it.

    Args:
        visual: The visual.
        place: The place it is drawn in.
        settings: What was chosen there. A choice whose switch is hidden from one
            person does not count.
        refunds: The page's refund choice.
        focus: The group or category to show alone, or None.

    Returns:
        The new content of the place's body. When anything goes wrong it says so in
        this place only, and the other charts load as usual.
    """
    today = datetime.date.today()
    # The one place in the app that catches every kind of error: whatever is wrong with
    # one chart, the page must go on. Only the error's kind is written down, because
    # its text could hold figures or descriptions.
    try:
        household = read_household()
        settings = settings.in_effect(visual, household)
        filters = settings.filters(visual, today, refunds)
        data = reading.read_visual(visual, filters, settings.controls, focus)
        context = DrawContext(
            place=place,
            title=visual.title,
            period_text=frame.date_text(settings, today),
            filters=filters,
            controls=settings.controls,
            group_numbers=reading.read_group_numbers(),
            household=household,
            focus=focus,
        )
        return frame.drawn(visual.draw(data, context), visual)
    except Exception as error:
        logger.error("%s could not be drawn: %s", visual.key, type(error).__name__)
        return frame.failed()


@dash.callback(
    Output(frame.part_id(frame.BODY_TYPE, MATCH), "children"),
    Input(frame.part_id(frame.TURN_TYPE, MATCH), "data"),
    Input(frame.part_id(frame.SETTINGS_TYPE, MATCH), "data"),
    Input(frame.REFUNDS_ID, "value"),
    Input(frame.part_id(frame.FOCUS_TYPE, MATCH), "data"),
    State(frame.part_id(frame.PLACE_TYPE, MATCH), "data-visual"),
    prevent_initial_call=True,
)
def draw_place(
    turn: int | None,
    kept: dict | None,
    refunds: str,
    focus: dict | None,
    visual_key: str,
) -> html.Div:
    """Draw one place: when its turn comes, or what it shows changes.

    Args:
        turn: Set by `visual_loading.js` when it is this place's turn; None before.
        kept: The place's settings.
        refunds: The page's refund choice.
        focus: The part `visuals.js` asked a focusing place to show.
        visual_key: Which visual stands there.

    Returns:
        The drawn chart.

    Raises:
        PreventUpdate: If it has not been this place's turn yet, or only the refund
            switch changed and this visual does not follow it.
    """
    if not turn:
        raise PreventUpdate
    visual = catalog.find(visual_key)
    is_refund_change = dash.ctx.triggered_id == frame.REFUNDS_ID
    if is_refund_change and not visual.follows_refunds:
        raise PreventUpdate
    place = dash.ctx.outputs_list["id"]["place"]
    household = read_household()
    settings = PlaceSettings.from_store(visual, kept, household)
    return draw_visual(
        visual, place, settings, refunds, focus_from_store(visual, focus, household)
    )


@dash.callback(
    Output(frame.REFUNDS_HOLDER_ID, "hidden"),
    Input(frame.part_id(frame.SETTINGS_TYPE, ALL), "data"),
    State(frame.part_id(frame.PLACE_TYPE, ALL), "data-visual"),
)
def hide_refund_switch(kept: list[dict | None], visual_keys: list[str]) -> bool:
    """Hide the refund switch while it could not change any chart on the page.

    Args:
        kept: The settings of every place.
        visual_keys: Which visual stands in each place.

    Returns:
        True to hide it. The rule is `can_show_refund_choice` in `finance/`.
    """
    today = datetime.date.today()
    household = read_household()
    ranges = []
    with open_connection() as connection:
        for data, visual_key in zip(kept, visual_keys, strict=True):
            visual = catalog.find(visual_key)
            if not visual.follows_refunds:
                continue
            if visual.first_day is not None:
                first_day = visual.first_day(connection)
                if first_day is not None:
                    ranges.append((first_day, today))
                continue
            settings = PlaceSettings.from_store(visual, data, household)
            ranges.append(settings.date_range(today))
        return not refund_choice.can_show_refund_choice(connection, ranges)


def _refunds_in_use(refunds: str, is_hidden: bool) -> str:
    """Give the refund choice for a link. A hidden switch means the usual choice."""
    return refund_choice.WITH_PURCHASE if is_hidden else refunds


def _address_of(
    chosen: selection.Selection,
    visual_keys: list[str],
    kept: list[dict | None],
    refunds: str,
    household: people.Household,
) -> str | None:
    """Write the address behind a selected part, with its own chart's settings.

    Args:
        chosen: What is selected, and in which place.
        visual_keys: Which visual stands in each place of the page.
        kept: The settings of each place, in the same order.
        refunds: The refund choice in use.
        household: The people.

    Returns:
        The address, or None when the page has no such place.
    """
    # In both callbacks the first State is the list of places, in the order of the page.
    for item, visual_key, data in zip(
        dash.ctx.states_list[0], visual_keys, kept, strict=True
    ):
        if item["id"]["place"] == chosen.place:
            visual = catalog.find(visual_key)
            settings = PlaceSettings.from_store(visual, data, household)
            settings = settings.in_effect(visual, household)
            today = datetime.date.today()
            return selection.address(chosen.part, visual, settings, refunds, today)
    return None


@dash.callback(
    Output(frame.LABEL_ID, "hidden"),
    Output(frame.LABEL_WORDS_ID, "children"),
    Output(frame.LABEL_LINK_ID, "href"),
    Output(frame.LABEL_OPEN_ID, "hidden"),
    Input(frame.SELECTION_ID, "data"),
    Input(frame.part_id(frame.SETTINGS_TYPE, ALL), "data"),
    Input(frame.REFUNDS_ID, "value"),
    Input(frame.REFUNDS_HOLDER_ID, "hidden"),
    State(frame.part_id(frame.PLACE_TYPE, ALL), "data-visual"),
    prevent_initial_call=True,
)
def show_label(
    selected: dict | None,
    kept: list[dict | None],
    refunds: str,
    is_switch_hidden: bool,
    visual_keys: list[str],
) -> tuple:
    """Show what is selected at the bottom of the window, with its link.

    Args:
        selected: What the browser put into the Store, or None.
        kept: The settings of every place. A change of dates changes the link too.
        refunds: The refund switch.
        is_switch_hidden: Whether that switch is hidden.
        visual_keys: Which visual stands in each place.

    Returns:
        Whether the label is hidden, its words, the link's address, and whether the
        link is hidden (a balance has none).
    """
    household = read_household()
    chosen = selection.Selection.from_store(selected, household)
    if chosen is None:
        return True, "", dash.no_update, False
    if isinstance(chosen.part, BalancePart):
        return _balance_label(chosen.part, household)

    in_use = _refunds_in_use(refunds, is_switch_hidden)
    address = _address_of(chosen, visual_keys, kept, in_use, household)
    if address is None:
        return True, "", dash.no_update, False
    place_name = None
    if chosen.part.place_id is not None:
        with open_connection() as connection:
            place_name = queries.get_place_name(connection, chosen.part.place_id)
    words = selection.words(chosen.part, household, place_name)
    return False, words, address, False


def _balance_label(part: BalancePart, household: people.Household) -> tuple:
    """Give the label of an account or a person: its words, and no link."""
    account_name = None
    if part.account_id is not None:
        with open_connection() as connection:
            account_name = queries.get_account_name(connection, part.account_id)
    words = selection.words(part, household, account_name)
    if words is None:
        return True, "", dash.no_update, False
    return False, words, dash.no_update, True


@dash.callback(
    Output(drill_down.GO_TO_ROWS_ID, "href"),
    Input(frame.OPEN_ID, "data"),
    State(frame.part_id(frame.PLACE_TYPE, ALL), "data-visual"),
    State(frame.part_id(frame.SETTINGS_TYPE, ALL), "data"),
    State(frame.REFUNDS_ID, "value"),
    State(frame.REFUNDS_HOLDER_ID, "hidden"),
    prevent_initial_call=True,
)
def open_rows(
    wanted: dict | None,
    visual_keys: list[str],
    kept: list[dict | None],
    refunds: str,
    is_switch_hidden: bool,
) -> str:
    """Open the transactions of a part that was double-clicked.

    Args:
        wanted: The part and its place, written by the browser.
        visual_keys: Which visual stands in each place.
        kept: The settings of every place.
        refunds: The refund switch.
        is_switch_hidden: Whether that switch is hidden.

    Returns:
        The address to go to: the same one the label's link has.

    Raises:
        PreventUpdate: If there is nothing to open.
    """
    household = read_household()
    chosen = selection.Selection.from_store(wanted, household)
    address = None
    if chosen is not None:
        in_use = _refunds_in_use(refunds, is_switch_hidden)
        address = _address_of(chosen, visual_keys, kept, in_use, household)
    if address is None:
        raise PreventUpdate
    return address
