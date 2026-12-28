"""A titled card that holds one chart, which the heading can fold away.

Any later chart drops into this card; a callback fills in the figure. The
card heading is a fold button (see `app/components/fold.py`): one click hides
the chart and leaves the heading, another click shows it again. Every chart
starts open each time a page is built; nothing is remembered.

Two Dash ideas a beginner needs:

- A *callback* is a function Dash runs when something on the page changes
  (here, a click).
- `MATCH` is a stand-in for "whichever chart was clicked". A callback written
  with `MATCH` runs for that one chart only, so folding one chart can never
  touch another.

The fold callback lives in this file, so any page that imports the card gets
the fold with no extra work.

Zoom: a chart with time along the bottom turns it on with `time_zoom=True`.
Dragging sideways then zooms into that stretch of time, and a "Show all"
button appears in the heading (`app/assets/time_zoom.js` runs it, in the
browser). Every other chart has its axes locked, so dragging does nothing.
The figure function must agree: it calls `common.polish(..., time_zoom=True)`,
and a test checks that the two match.
"""

import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, callback, dcc, html

from app import theme
from app.components import fold

# The `kind` part of every chart card's fold ids.
CHART_KIND = "chart"

# The words added to the hint of a chart that can be zoomed.
ZOOM_HINT = "Drag across to zoom in"
ZOOM_RESET_LABEL = "Show all"

# Plotly's settings for every chart in the app.
# - The toolbar ("mode bar") is off: it popped up over the legend.
# - A double click goes back to the whole chart.
# - The "axis drag handles" (dragging the month labels to slide them) are off,
#   so dragging across the chart is the only way to zoom.
# - `showSendToCloud` is the toolbar's "Share chart..." button, which would send
#   the chart's data to plotly.com. The app must never do that (constitution,
#   PRIVACY), so the button is switched off AND removed by name, and the
#   address it would post to is blanked.
DEFAULT_GRAPH_CONFIG = {
    "displaylogo": False,
    "displayModeBar": False,
    "doubleClick": "reset",
    "showAxisDragHandles": False,
    "showSendToCloud": False,
    "modeBarButtonsToRemove": ["sendDataToCloud"],
    "plotlyServerURL": "",
}


def chart_card(
    title: str,
    graph_id: str,
    height: int | None = None,
    subtitle: str | None = None,
    graph_config: dict | None = None,
    time_zoom: bool = False,
) -> dbc.Card:
    """Build a card with a title and an empty graph.

    Args:
        title: The card's heading.
        graph_id: The `dcc.Graph` ID, so a callback can set its figure.
        height: The chart's height in pixels; defaults to `theme.CHART_HEIGHT`.
        subtitle: Optional one-line hint under the heading, in quieter text.
        graph_config: Optional Plotly config settings, merged OVER the default
            ones (so a key given here wins).
        time_zoom: True for a chart with time (days, weeks or months) along
            the bottom. It adds the zoom hint, the hidden "Show all" button and
            the class the zoom script looks for. The figure must also be built
            with `common.polish(..., time_zoom=True)`.

    Returns:
        The card component.
    """
    chart_height = theme.CHART_HEIGHT if height is None else height

    # Start from a copy of the default settings (so the shared constant is
    # never changed), then let the caller's settings win.
    config = dict(DEFAULT_GRAPH_CONFIG)
    # Plotly's own double-click goes back to the ends the graph had when it was
    # first drawn, which was before its data arrived. On a zoomable chart
    # `time_zoom.js` does the reset instead.
    if time_zoom:
        config["doubleClick"] = False
    if graph_config:
        config.update(graph_config)

    # The style sets the height and the figure sets none, so the graph fills
    # the card; `responsive=True` lets it resize with the window.
    graph = dcc.Graph(
        id=graph_id,
        config=config,
        responsive=True,
        style={"height": f"{chart_height}px"},
        className=theme.TIME_ZOOM_CHART_CLASS if time_zoom else None,
    )

    # The heading is the fold button. The graph id doubles as the fold's name:
    # Dash already needs it to be unique on a page, so a new chart gets its
    # fold with no extra argument. The subtitle stays visible when folded.
    heading = [
        fold.fold_button(CHART_KIND, graph_id, title, theme.CHART_FOLD_BUTTON_CLASS)
    ]
    if subtitle:
        heading.append(html.Div(subtitle, className=f"small {theme.MUTED_TEXT_CLASS}"))
    hints = []
    if time_zoom:
        hints.append(ZOOM_HINT)
        # First in the heading, so that floating it right puts it level with
        # the title.
        heading.insert(0, _show_all_button())
    if hints:
        heading.append(
            html.Div(
                theme.HINT_SEPARATOR.join(hints),
                className=f"small {theme.MUTED_TEXT_CLASS}",
            )
        )
    header = dbc.CardHeader(heading, className=theme.CARD_HEADER_CLASS)

    # `dbc.CardBody` has no `hidden` property, so a plain Div around it
    # carries the fold's `hidden` state.
    body = html.Div(
        dbc.CardBody(graph),
        id=fold.fold_id(fold.FOLD_BODY_TYPE, CHART_KIND, graph_id),
        hidden=False,
    )
    # A borderless card with a soft shadow reads as a panel rather than a
    # table cell. These are Bootstrap utility classes.
    return dbc.Card([header, body], className=theme.CHART_CARD_CLASS)


def _show_all_button() -> html.Button:
    """Build the button that undoes a zoom. It starts hidden.

    Returns:
        A real `<button>`. `time_zoom.js` shows it while the chart is zoomed.
    """
    return html.Button(
        ZOOM_RESET_LABEL,
        type="button",
        hidden=True,
        className=theme.SHOW_ALL_BUTTON_CLASS,
    )


@callback(
    Output(fold.fold_id(fold.FOLD_BODY_TYPE, CHART_KIND, MATCH), "hidden"),
    Output(fold.fold_id(fold.FOLD_BUTTON_TYPE, CHART_KIND, MATCH), "aria-expanded"),
    Output(fold.fold_id(fold.FOLD_MARKER_TYPE, CHART_KIND, MATCH), "children"),
    Input(fold.fold_id(fold.FOLD_BUTTON_TYPE, CHART_KIND, MATCH), "n_clicks"),
    State(fold.fold_id(fold.FOLD_BODY_TYPE, CHART_KIND, MATCH), "hidden"),
    prevent_initial_call=True,
)
def flip_chart_fold(_clicks: int, hidden_now: bool) -> tuple[bool, str, str]:
    """Fold or open the one chart whose heading was clicked.

    No database, no figure and no stored value is involved: this only
    changes three display properties of the clicked card.

    Args:
        _clicks: The button's click count (only its change matters).
        hidden_now: Whether the chart body is hidden right now.

    Returns:
        The body's `hidden`, the button's `aria-expanded` and the marker.
    """
    look = fold.toggled_look(hidden_now)
    return look.hidden, look.aria_expanded, look.marker
