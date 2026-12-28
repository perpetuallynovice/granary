"""Transfers between you: money that moved from one person's account to another's.

A refund that arrived with somebody other than the buyer is listed too, as money sent.
When refunds count when they arrived it is not, so this follows the refund switch.
"""

from collections.abc import Mapping

import pandas as pd
from dash import html

from app.components import people_view
from app.visuals import frame
from app.visuals.visual import FULL_ONLY, DrawContext, Source, Visual, has_two_people
from finance import queries


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, str]
) -> pd.DataFrame:
    """Read the transfers."""
    return queries.get_person_transfers(source.connection, filters)


def draw(transfers: pd.DataFrame, context: DrawContext) -> html.Div:
    """Draw the table with the total of each direction, or a sentence without any."""
    section = people_view.transfers_section(transfers, context.household)
    return frame.text_block([section])


VISUAL = Visual(
    key="person-transfers",
    title="Transfers between you",
    widths=FULL_ONLY,
    height=42,
    read=read,
    draw=draw,
    can_show=has_two_people,
)
