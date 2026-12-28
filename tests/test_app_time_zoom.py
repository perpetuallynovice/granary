"""Tests for zooming into a stretch of time on a chart.

A chart is zoomable in two places that must agree: its figure leaves the bottom
axis unlocked (`common.polish(..., time_zoom=True)`), and its card carries the
hint, the "Show all" button and the class `time_zoom.js` looks for
(`chart_card(..., time_zoom=True)`). The behaviour in the browser itself (the
dragging) cannot be tested here.
"""

from pathlib import Path

import plotly.graph_objects as go
from dash import dcc, html

from app import theme
from app.components import chart_card as chart_card_module
from app.components.chart_card import chart_card
from app.figures import common

APP_FOLDER = Path(__file__).resolve().parent.parent / "app"

# The figure files with days or months along the bottom.
TIME_FIGURES = {
    "income_by_month",
    "savings_projection",
    "value_over_time",
    "who_paid",
}


def _parts(component: object) -> list[object]:
    """Every component and string in a component tree."""
    if isinstance(component, (list, tuple)):
        return [found for child in component for found in _parts(child)]
    if component is None:
        return []
    children = getattr(component, "children", None)
    return [component, *_parts(children)]


def _graph(card: object) -> dcc.Graph:
    """The one graph inside a card."""
    return next(part for part in _parts(card) if isinstance(part, dcc.Graph))


def _buttons_named_show_all(component: object) -> list[html.Button]:
    """The "Show all" buttons inside a component tree."""
    return [
        part
        for part in _parts(component)
        if isinstance(part, html.Button)
        and part.children == chart_card_module.ZOOM_RESET_LABEL
    ]


def _drawn_figure() -> go.Figure:
    """A tiny figure with one bar."""
    return go.Figure(go.Bar(x=["2026-01"], y=[1]))


def test_an_ordinary_figure_locks_both_axes() -> None:
    """Check: a chart without a timeline cannot be zoomed or slid."""
    layout = common.polish(_drawn_figure()).layout

    assert layout.xaxis.fixedrange is True
    assert layout.yaxis.fixedrange is True


def test_a_time_figure_zooms_sideways_only() -> None:
    """Check: the bottom axis is free, the up-and-down one is locked."""
    layout = common.polish(_drawn_figure(), time_zoom=True).layout

    assert layout.xaxis.fixedrange is False
    assert layout.yaxis.fixedrange is True


def test_a_figure_with_only_a_note_cannot_be_zoomed() -> None:
    """Check: dragging across "nothing to show" does nothing."""
    layout = common.empty_figure("Nothing").layout

    assert layout.xaxis.fixedrange is True
    assert layout.yaxis.fixedrange is True


def test_a_zoom_card_has_a_hidden_button_the_class_and_the_hint() -> None:
    """Check: what a time chart's card adds."""
    card = chart_card("Title", "g", time_zoom=True)

    (button,) = _buttons_named_show_all(card)
    assert button.hidden is True
    assert theme.SHOW_ALL_CLASS in button.className
    assert _graph(card).className == theme.TIME_ZOOM_CHART_CLASS
    assert chart_card_module.ZOOM_HINT in _parts(card)
    # The script resets on a double click, not Plotly.
    assert _graph(card).config["doubleClick"] is False


def test_an_ordinary_card_has_no_zoom_parts() -> None:
    """Check: no button, hint or class without `time_zoom`."""
    card = chart_card("Title", "g")

    assert _buttons_named_show_all(card) == []
    assert chart_card_module.ZOOM_HINT not in _parts(card)
    assert _graph(card).className is None


def test_exactly_the_time_figures_unlock_the_bottom_axis() -> None:
    """Check: no other figure file asks for zoom."""
    asking = {
        path.stem
        for path in (APP_FOLDER / "figures").glob("*.py")
        if "polish(figure, time_zoom=True)" in path.read_text(encoding="utf-8")
    }

    assert asking == TIME_FIGURES


def test_as_many_cards_turn_zoom_on_as_there_are_time_figures() -> None:
    """Check: a new time figure is not left without its button, or the reverse."""
    cards = sum(
        path.read_text(encoding="utf-8").count("time_zoom=True")
        for folder in ("components", "pages", "visuals")
        for path in (APP_FOLDER / folder).glob("*.py")
        if path.name != "chart_card.py"
    )

    assert cards == len(TIME_FIGURES)


def test_the_script_names_the_theme_classes() -> None:
    """Check: `time_zoom.js` looks for the classes Python writes."""
    script = (APP_FOLDER / "assets" / "time_zoom.js").read_text(encoding="utf-8")

    assert theme.TIME_ZOOM_CHART_CLASS in script
    assert theme.SHOW_ALL_CLASS in script
