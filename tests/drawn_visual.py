"""Helpers for the tests of the Investments visuals: draw one and read what it says.

A drawn visual is a tree of Dash components. These helpers walk through that tree, so a
test can ask for the words on the screen or for a certain button.
"""

import datetime
import types
from collections.abc import Iterator, Mapping

import pytest
from dash import dcc, html
from dash.development.base_component import Component
from household import TWO

from app.visuals.visual import DrawContext, Source, Visual
from finance.queries import Filters

TODAY = datetime.date(2026, 12, 25)
YEAR = (datetime.date(2026, 1, 1), TODAY)
EVER = (datetime.date(1990, 1, 1), TODAY)


class FixedDate(datetime.date):
    """A date whose "today" is always Dec 25, 2026."""

    @classmethod
    def today(cls) -> datetime.date:
        """Give the test's own today."""
        return TODAY


def fix_today(monkeypatch: pytest.MonkeyPatch, *modules: object) -> None:
    """Make "today" Dec 25, 2026 in some modules, whatever the computer's clock says."""
    clock = types.SimpleNamespace(date=FixedDate, timedelta=datetime.timedelta)
    for module in modules:
        monkeypatch.setattr(module, "datetime", clock)


def draw(
    visual: Visual,
    connection: object,
    dates: tuple[datetime.date, datetime.date] = YEAR,
    controls: Mapping[str, object] | None = None,
) -> Component | None:
    """Read and draw a visual, as its frame would."""
    filters = Filters(*dates)
    controls = dict(controls or {})
    data = visual.read(Source(connection, lambda: None), filters, controls)
    context = DrawContext("place", visual.title, "", filters, controls, {}, TWO)
    return visual.draw(data, context)


def parts_of(component: object) -> Iterator[Component]:
    """Give a component and everything inside it, from top to bottom."""
    if isinstance(component, list | tuple):
        for item in component:
            yield from parts_of(item)
    elif isinstance(component, Component):
        yield component
        yield from parts_of(getattr(component, "children", None))


def pieces_of(component: object) -> Iterator[str]:
    """Give every piece of text, in the order it stands on the screen."""
    if isinstance(component, str):
        yield component
    elif isinstance(component, list | tuple):
        for item in component:
            yield from pieces_of(item)
    elif isinstance(component, Component):
        yield from pieces_of(getattr(component, "children", None))


def words_in(component: object) -> str:
    """Join all text, with one space between any two pieces."""
    return " ".join(" ".join(pieces_of(component)).split())


def with_class(component: object, name: str) -> list[Component]:
    """Find the parts with a style class."""
    return [
        part
        for part in parts_of(component)
        if name in (getattr(part, "className", None) or "").split()
    ]


def figure_in(component: object) -> object:
    """Give the one Plotly figure inside a component."""
    [graph] = [part for part in parts_of(component) if isinstance(part, dcc.Graph)]
    return graph.figure


def headings_in(component: object) -> list[str]:
    """Give the owner headings."""
    return [part.children for part in parts_of(component) if isinstance(part, html.H3)]
