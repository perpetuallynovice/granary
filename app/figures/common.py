"""Helpers shared by every chart in `app/figures/`.

Each figure function returns a Plotly `go.Figure` (a chart described as data).
When there is nothing to draw, every chart shows the same kind of note, so the
helper lives here once.
"""

import html

import plotly.graph_objects as go

from app import theme


def plain_text(text: str) -> str:
    """Make a name safe for a Plotly text, so that it shows exactly as typed.

    Plotly reads a few HTML tags in its texts: a person called `<b>Ana</b>` would show
    as a bold "Ana". Quotes are left alone, because Plotly shows `&quot;` as it stands.
    """
    return html.escape(text, quote=False)


def empty_figure(message: str) -> go.Figure:
    """Make a chart with no data, just a centered note and no axes.

    No height is set here: the chart card's style decides the height, and a
    figure height would stop the graph from resizing with the window.

    Args:
        message: The note to show, such as "No spending in this range".

    Returns:
        The empty figure.
    """
    figure = go.Figure()

    # A note in the middle of the plot area ("paper" coordinates run 0 to 1
    # across the whole chart), with the axes hidden so no empty grid shows.
    figure.add_annotation(
        text=message, x=0.5, y=0.5, xref="paper", yref="paper", showarrow=False
    )
    figure.update_xaxes(visible=False, fixedrange=True)
    figure.update_yaxes(visible=False, fixedrange=True)
    figure.update_layout(template=theme.FIGURE_TEMPLATE)
    return figure


def polish(figure: go.Figure, time_zoom: bool = False) -> go.Figure:
    """Give a chart the shared, cleaner look every figure uses.

    It applies the template, makes the chart background see-through so the
    card shows behind it, softens the grid, puts the legend above the plot,
    and makes the hover box easy to read. It also locks both axes, so dragging
    cannot zoom. Each figure calls this last, so the look is changed in one
    place.

    Args:
        figure: The figure to style. It is changed in place.
        time_zoom: True when time runs along the bottom: a sideways drag then
            zooms into that stretch. The up-and-down axis stays locked. The
            chart's card must be built with `time_zoom=True` too.

    Returns:
        The same figure, so the call can end a `return` line.
    """
    grid_color = theme.faded_color(theme.CHART_NEUTRAL_COLOR, theme.GRID_LINE_OPACITY)
    figure.update_layout(
        template=theme.FIGURE_TEMPLATE,
        paper_bgcolor=theme.TRANSPARENT,
        plot_bgcolor=theme.TRANSPARENT,
        font={"size": theme.CHART_FONT_SIZE},
        margin=theme.CHART_MARGIN,
        hovermode="x unified",
        hoverlabel={"font_size": theme.CHART_FONT_SIZE},
        bargap=theme.BAR_GAP,
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "left",
            "x": 0,
            "title_text": "",
        },
    )

    # Light horizontal grid only; no vertical lines, no heavy zero line.
    figure.update_xaxes(showgrid=False, zeroline=False, title=None)
    figure.update_yaxes(
        gridcolor=grid_color, zeroline=False, showline=False, tickformat=",.0f"
    )

    # "fixedrange" is Plotly's word for an axis that cannot be zoomed or slid.
    figure.update_layout(xaxis_fixedrange=not time_zoom, yaxis_fixedrange=True)
    return figure


def draw_zero_line(figure: go.Figure) -> None:
    """Draw the line at zero as light as the other lines of the grid.

    `polish` leaves it out, because most charts have bars that already stand on it.

    Args:
        figure: The figure; it is changed in place.
    """
    color = theme.faded_color(theme.CHART_NEUTRAL_COLOR, theme.GRID_LINE_OPACITY)
    figure.update_yaxes(zeroline=True, zerolinecolor=color, zerolinewidth=1)
