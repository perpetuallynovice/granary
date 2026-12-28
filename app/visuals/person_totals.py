"""Earned and paid, by person: a table with one line per person.

It has no person choice, because it always shows everybody. It shows no difference and
no share on purpose: it is not a scoreboard.
"""

import dataclasses
from collections.abc import Mapping

import pandas as pd
from dash import html

from app.components import people_view
from app.components.transactions_grid import left_out_message
from app.visuals import frame
from app.visuals.visual import FULL_ONLY, DrawContext, Source, Visual, has_two_people
from finance import queries


@dataclasses.dataclass(frozen=True)
class PersonTotals:
    """The totals, and money into a checking account that has no category yet."""

    totals: pd.DataFrame
    uncategorized: pd.DataFrame


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, str]
) -> PersonTotals:
    """Read both tables."""
    return PersonTotals(
        queries.get_person_totals(source.connection, filters, source.read_rows),
        queries.get_uncategorized_income(source.connection, filters, source.read_rows),
    )


def draw(data: PersonTotals, context: DrawContext) -> html.Div:
    """Draw the table with the notes that belong to it."""
    left_out = int(data.totals["rows_left_out"].sum())
    return frame.text_block(
        [
            frame.note(left_out_message(left_out, context.filters.currency)),
            people_view.totals_table(data.totals, context.household),
            people_view.uncategorized_income_note(
                data.uncategorized, context.household
            ),
            frame.note(people_view.joint_rows_note(data.totals, context.household)),
        ]
    )


VISUAL = Visual(
    key="person-totals",
    title="Earned and paid, by person",
    widths=FULL_ONLY,
    height=238,
    read=read,
    draw=draw,
    can_show=has_two_people,
)
