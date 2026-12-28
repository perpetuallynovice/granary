"""The three category groups with the most spending: a small worked example."""

from collections.abc import Mapping

from dash import html

from app.visuals.frame import part_note
from app.visuals.visual import HALF_OR_FULL, DrawContext, Source, Visual
from finance import queries
from finance.money import format_whole_dollars
from finance.queries import TARGET_SPENDING, ChartTarget

HOW_MANY = 3


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, str]
) -> list[dict]:
    """Read the spending of each group and keep the largest few."""
    frame = queries.get_spending_by_group(source.connection, filters, source.read_rows)
    rows = [row for row in frame.to_dict("records") if row["spent_cents"] > 0]
    rows.sort(key=lambda row: row["spent_cents"], reverse=True)
    return rows[:HOW_MANY]


def draw(rows: list[dict], context: DrawContext) -> html.Div | None:
    """Draw one button per group. With no rows the frame shows its quiet sentence."""
    if not rows:
        return None
    lines = []
    for row in rows:
        # A part says what a button stands for. It is what makes hovering, clicking
        # and the link to the transactions work.
        part = ChartTarget(TARGET_SPENDING, category_group=row["category_group"])
        words = f"{row['category_group']}: {format_whole_dollars(row['spent_cents'])}"
        lines.append(html.Button(words, type="button", **part_note(part)))
    return html.Div([html.P(f"Largest groups {context.period_text}"), *lines])


VISUAL = Visual(
    key="largest-groups",
    title="The largest groups",
    widths=HALF_OR_FULL,
    height=240,
    read=read,
    draw=draw,
    has_person=True,
    can_follow=("category_group",),
)
