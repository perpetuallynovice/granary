"""Read a visual's data, and keep it until something changes.

Two things are kept, in the same memory (`finance/kept_results.py`):

- the converted rows for some filters. Most visuals add up the same rows, so they
  share one read of them;
- each visual's finished data. On a second visit nothing has to be added up again.

A kept result is used only while the database has not changed since it was read, so it
never shows an old figure. The key of a kept result holds everything that decides it,
today's date too, because the Map counts days up to today.
"""

import datetime
import sqlite3
from collections.abc import Mapping

from app import database
from app.visuals.visual import Source, Visual
from finance import group_colors, queries


def _shared_rows(connection: sqlite3.Connection, filters: queries.Filters) -> list:
    """Give the converted rows for some filters, read once for all visuals."""
    key = ("rows", filters, datetime.date.today())
    return database.kept_results().get(
        key, lambda: queries.read_converted_rows(connection, filters)
    )


def read_visual(
    visual: Visual,
    filters: queries.Filters,
    controls: Mapping[str, object],
    focus: queries.ChartTarget | None = None,
) -> object:
    """Read what a visual needs, or give what is kept from last time.

    Args:
        visual: The visual.
        filters: Its dates, person, currency and refund choice.
        controls: The value of each of its switches.
        focus: The group or category it is to show alone, or None.

    Returns:
        Whatever the visual's `read` function returns, as the caller's own copy.
    """

    def read() -> object:
        """Open a connection and read. Only called when nothing usable is kept."""
        with database.open_connection() as connection:
            source = Source(connection, _shared_rows, focus)
            return visual.read(source, filters, controls)

    switches = tuple(sorted(controls.items()))
    key = ("visual", visual.key, filters, switches, focus, datetime.date.today())
    return database.kept_results().get(key, read)


def read_group_numbers() -> dict[str, int]:
    """Give the color number of each category group."""

    def read() -> dict[str, int]:
        """Open a connection and read them."""
        with database.open_connection() as connection:
            return group_colors.read_numbers(connection)

    return database.kept_results().get(("group numbers",), read)
