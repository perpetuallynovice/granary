"""The Break Up window: its layout and the small pieces that fill it.

Key ideas for a beginner:

- A *modal* (`dbc.Modal`) is a window that opens on top of the page. It is
  part of the page, not a separate browser window or an `alert()` pop-up.
- The lines of the split are an editable grid inside the window. The grid's
  `virtualRowData` property holds the rows as they are NOW, including edits
  not yet saved, so a callback can read what was typed.
- A hidden `dcc.Input` carries one whole number about the window itself: the
  history version it opened on. It is not data and not a `dcc.Store`; it lets
  Save and Undo tell `finance` which version the person was looking at, so a
  split changed from another laptop is not silently overwritten.

No money maths happens here. The window only turns rows into `SplitLine`
objects and back; `finance/break_up.py` does every calculation and check.
"""

from collections.abc import Sequence

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import grid, people_names, window_buttons
from finance import break_up, split_history
from finance.break_up import SplitLine
from finance.money import format_money
from finance.people import Household, can_compare_people, can_tick_people

# Component IDs: the page's callbacks refer to these by name.
WINDOW_ID = "break-up-window"
HEADER_ID = "break-up-header"
LINES_ID = "break-up-lines"
ADD_LINE_ID = "break-up-add-line"
REMOVE_LINE_ID = "break-up-remove-line"
EVENLY_COUNT_ID = "break-up-evenly-count"
EVENLY_BUTTON_ID = "break-up-evenly"
SHARED_AMOUNT_ID = "break-up-shared-amount"
SHARED_BUTTON_ID = "break-up-shared"
REMAINING_ID = "break-up-remaining"
PROBLEMS_ID = "break-up-problems"
SAVE_ID = "break-up-save"
CANCEL_ID = "break-up-cancel"
UNDO_ID = "break-up-undo"
UNDO_CONFIRM_ID = "break-up-undo-confirm"
UNDO_YES_ID = "break-up-undo-yes"
UNDO_NO_ID = "break-up-undo-no"
HISTORY_ID = "break-up-history"
OPENED_VERSION_ID = "break-up-opened-version"

# Bootstrap's "do not show" utility class. The Undo button wears it while the
# row is not split.
HIDDEN_CLASS = "d-none"

DEFAULT_EVENLY_COUNT = 2
NOT_RECORDED_TEXT = "Saved: not recorded"
NO_ITEM_TEXT = "no item"
UNREADABLE_REMAINING_TEXT = "Remaining: check the amounts"
NO_HISTORY_TEXT = "This row has never been broken up."


def _for_column(household: Household) -> dict:
    """Describe the column "For": a menu, or tick boxes from three people on."""
    choices = [value for value, _words in people_names.for_options(household)]
    column = {
        **grid.select_column(FOR_FIELD, "For", [LIKE_THE_RECEIPT, *choices]),
        "valueFormatter": {"function": "forWords(params)"},
        "flex": 1,
        "minWidth": 140,
    }
    if not can_tick_people(household):
        return column
    # The boxes stand in the cell itself, and the line grows with them.
    boxes = {
        "cellRenderer": "ForBoxes",
        "editable": False,
        "autoHeight": True,
        "minWidth": 180,
    }
    return {**column, **boxes}


def line_columns(
    category_choices: list[str], household: Household | None = None
) -> list[dict]:
    """Describe the columns of the lines grid.

    Args:
        category_choices: The categories a line can be given. The empty choice
            comes first, so a line's category can be cleared.
        household: The people, for the column "For". There is none in a household of
            one, or when only the field names are needed.

    Returns:
        The column definitions. A category already on a line stays in its cell even
        when it is not one of the choices.
    """
    # The smallest widths add up to the window's own on a screen of 900 pixels, so with
    # one or two people nothing needs scrolling sideways.
    has_for = household is not None and can_compare_people(household)
    # One person is not asked, but what is stored for a piece must survive a save.
    kept_for = {"field": FOR_FIELD, "hide": True}
    return [
        {**grid.editable_text_column("amount", "Amount"), "width": 100},
        {
            **grid.select_column("category", "Category", ["", *category_choices]),
            "flex": 1,
            "minWidth": 125,
        },
        _for_column(household) if has_for else kept_for,
        {**grid.editable_text_column("notes", "Note"), "flex": 1, "minWidth": 100},
        # The piece this line came from, so its item link can follow it. Hidden.
        {"field": "split_id", "hide": True},
        # "Shared or personal", which no screen offers any more. Saving
        # writes every piece again, so without this field an old mark would be lost.
        {"field": "for_whom", "hide": True},
    ]


# The field of the column "For", and its first choice: nothing chosen.
FOR_FIELD = "for_people"
LIKE_THE_RECEIPT = ""
FOR_NOT_KEPT_TEXT = (
    "The history does not keep whom a piece was for. After an undo, the row"
    " is for whoever the receipt is for."
)

HISTORY_COLUMNS = ["Amount", "Category", "Note", "Item"]

# The characters of a saved time that matter on screen: `2026-11-01T14:05`.
SAVED_TIME_LENGTH = 16


# ---------------------------------------------------------------------------
# Rows and lines
# ---------------------------------------------------------------------------


def _none_if_blank(value: object) -> str | None:
    """Turn an empty grid cell into None, and anything else into text.

    Args:
        value: A cell value from the grid (None, "", or text).

    Returns:
        The text, or None when the cell is empty.
    """
    if value is None or str(value).strip() == "":
        return None
    return str(value)


def lines_from_rows(rows: list[dict] | None) -> list[SplitLine]:
    """Turn the lines grid's rows into `SplitLine` objects.

    Args:
        rows: The grid's `virtualRowData` (or None before it has loaded).

    Returns:
        One `SplitLine` per row, in order. An empty amount cell reads as "".
    """
    lines = []
    for row in rows or []:
        lines.append(
            SplitLine(
                amount_text=str(row.get("amount") or ""),
                category=_none_if_blank(row.get("category")),
                notes=_none_if_blank(row.get("notes")),
                for_whom=_none_if_blank(row.get("for_whom")),
                for_people=people_names.for_people(row.get(FOR_FIELD)),
                split_id=row.get("split_id"),
            )
        )
    return lines


def rows_from_lines(lines: list[SplitLine]) -> list[dict]:
    """Turn `SplitLine` objects into rows for the lines grid.

    Args:
        lines: The lines to show.

    Returns:
        One dict per line, with a `row_key` (the grid needs one per row).
    """
    rows = []
    for position, line in enumerate(lines):
        rows.append(
            {
                "row_key": str(position),
                "amount": line.amount_text,
                "category": line.category,
                "notes": line.notes,
                "for_whom": line.for_whom,
                FOR_FIELD: people_names.for_value(line.for_people),
                "split_id": line.split_id,
            }
        )
    return rows


def blank_line_row() -> dict:
    """Make one empty line row (the shape every row has).

    Returns:
        A row dict with every field empty.
    """
    return rows_from_lines([SplitLine(amount_text="")])[0]


def remaining_text(remaining_cents: int | None, currency: str) -> str:
    """Write the live "Remaining" line.

    Args:
        remaining_cents: What is left to cover, or None when a line cannot be
            read (from `break_up.remaining_cents`).
        currency: The receipt's currency.

    Returns:
        For example `Remaining: 0.01 NZD`.
    """
    if remaining_cents is None:
        return UNREADABLE_REMAINING_TEXT
    return f"Remaining: {format_money(remaining_cents, currency)}"


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def _short_time(moment: str) -> str:
    """Shorten a stored time for the screen.

    Args:
        moment: ISO text such as `2026-11-01T14:05:00`.

    Returns:
        `2026-11-01 14:05`.
    """
    return moment.replace("T", " ")[:SAVED_TIME_LENGTH]


def version_heading(version: split_history.SplitVersion) -> str:
    """Write the one-line heading of a history version.

    Args:
        version: One saved version.

    Returns:
        For example `Version 2 · Saved 2026-11-01 14:05 · replaced at
        2026-11-01 14:20`. A split from before history existed says
        `Saved: not recorded`.
    """
    if version.saved_at is None:
        saved = NOT_RECORDED_TEXT
    else:
        saved = f"Saved {_short_time(version.saved_at)}"

    if version.end_kind == split_history.CURRENT or version.ended_at is None:
        state = split_history.CURRENT
    else:
        state = f"{version.end_kind} at {_short_time(version.ended_at)}"
    return f"Version {version.version_number} · {saved} · {state}"


def _link_text(name: str | None, role: str | None) -> str:
    """Write an item link as text.

    Args:
        name: The item's name, or None.
        role: The link's role, or None.

    Returns:
        `Van · cost`, or `no item`.
    """
    if name is None or role is None:
        return NO_ITEM_TEXT
    return f"{name} · {role}"


def item_text(
    version: split_history.SplitVersion, piece: split_history.HistoryPiece
) -> str:
    """Say what a piece was linked to, and what changed by the time it ended.

    The "as ended" part is shown only when it differs from "as saved".

    Args:
        version: The version the piece belongs to.
        piece: One piece.

    Returns:
        `Van · cost`, `no item`, or `Van · cost (as ended: no item)`.
    """
    saved = _link_text(piece.saved_item_name, piece.saved_item_role)
    if version.end_kind == split_history.CURRENT:
        return saved
    ended = _link_text(piece.ended_item_name, piece.ended_item_role)
    if ended == saved:
        return saved
    return f"{saved} (as ended: {ended})"


def piece_cells(
    version: split_history.SplitVersion, piece: split_history.HistoryPiece
) -> list[str]:
    """Write the cells of one piece's row in a history table.

    Args:
        version: The version the piece belongs to.
        piece: One piece.

    Returns:
        Amount, category, note, and item, as text.
    """
    return [
        format_money(piece.amount_cents, piece.currency),
        piece.category or "",
        piece.notes or "",
        item_text(version, piece),
    ]


def _version_block(version: split_history.SplitVersion) -> html.Div:
    """Build the block for one history version.

    Args:
        version: One saved version.

    Returns:
        A heading and a small table of its pieces.
    """
    header = html.Thead(
        html.Tr([html.Th(name) for name in HISTORY_COLUMNS]),
    )
    body = html.Tbody(
        [
            html.Tr([html.Td(cell) for cell in piece_cells(version, piece)])
            for piece in version.pieces
        ]
    )
    return html.Div(
        [
            html.H6(version_heading(version)),
            dbc.Table([header, body], size="sm", bordered=True, responsive=True),
        ],
        className="mb-3",
    )


def history_children(
    versions: list[split_history.SplitVersion],
    lines: Sequence[SplitLine] = (),
    household: Household | None = None,
) -> list:
    """Build the History section: one block per version, newest first.

    Args:
        versions: From `break_up.open_break_up(...).history`.
        lines: The current lines. When one has its own "For", a sentence says that the
            history does not keep it.
        household: The people. One person never sees a "For", so not the sentence.

    Returns:
        Components for the section; a plain sentence when there is no history.
    """
    if not versions:
        return [html.P(NO_HISTORY_TEXT, className=theme.MUTED_TEXT_CLASS)]
    warning = []
    says_for = household is None or can_compare_people(household)
    if says_for and any(line.for_people for line in lines):
        warning = [html.P(FOR_NOT_KEPT_TEXT, className=theme.MUTED_TEXT_CLASS)]
    return [*warning, *[_version_block(version) for version in versions]]


# ---------------------------------------------------------------------------
# The header and the window
# ---------------------------------------------------------------------------


def header_children(window: break_up.BreakUpWindow) -> list:
    """Build the lines that say which receipt is open.

    Args:
        window: From `break_up.open_break_up`.

    Returns:
        Components: the date, account, description, and the bank's amount.
    """
    amount = format_money(window.amount_cents, window.currency)
    return [
        html.Div(f"{window.txn_date} · {window.account_name}"),
        html.Div(window.description, className="fw-bold"),
        html.Div(f"The bank's amount: {amount}"),
        html.Div(
            f"Type each line without a minus sign, in {window.currency}.",
            className=theme.MUTED_TEXT_CLASS,
        ),
    ]


def _helper_row() -> dbc.Row:
    """Build the row of helper buttons above the lines.

    Returns:
        "Add line", "Remove line", "split evenly", and "spread a shared cost".
    """
    return dbc.Row(
        [
            dbc.Col(dbc.Button("Add line", id=ADD_LINE_ID, size="sm"), width="auto"),
            dbc.Col(
                dbc.Button(
                    "Remove line",
                    id=REMOVE_LINE_ID,
                    color=theme.ERROR_COLOR,
                    size="sm",
                ),
                width="auto",
            ),
            dbc.Col(
                dbc.InputGroup(
                    [
                        dbc.InputGroupText("Split evenly into"),
                        dbc.Input(
                            id=EVENLY_COUNT_ID,
                            type="number",
                            min=break_up.MINIMUM_LINES,
                            step=1,
                            value=DEFAULT_EVENLY_COUNT,
                        ),
                        dbc.Button("Split evenly", id=EVENLY_BUTTON_ID),
                    ],
                    size="sm",
                ),
                width="auto",
            ),
            dbc.Col(
                dbc.InputGroup(
                    [
                        dbc.InputGroupText("Shared cost"),
                        dbc.Input(id=SHARED_AMOUNT_ID, placeholder="for example 8.25"),
                        dbc.Button("Spread it", id=SHARED_BUTTON_ID),
                    ],
                    size="sm",
                ),
                width="auto",
            ),
        ],
        className="g-2 mb-2",
    )


def _undo_section() -> list:
    """Build "Undo break up" and the question it asks first.

    Returns:
        The button and a hidden confirm section.
    """
    return [
        dbc.Button(
            "Undo break up",
            id=UNDO_ID,
            color=theme.ERROR_COLOR,
            outline=True,
            className=HIDDEN_CLASS,
        ),
        dbc.Collapse(
            html.Div(
                [
                    html.Span(
                        "Put the single row back? The pieces are removed, but "
                        "the history keeps them.",
                        className="me-2",
                    ),
                    dbc.Button("Yes, undo", id=UNDO_YES_ID, color=theme.ERROR_COLOR),
                    window_buttons.quiet_button("No, keep it", UNDO_NO_ID),
                ],
                className="mt-2",
            ),
            id=UNDO_CONFIRM_ID,
            is_open=False,
        ),
    ]


def build_break_up_window(
    category_choices: list[str], household: Household
) -> dbc.Modal:
    """Build the (closed) Break Up window.

    Args:
        category_choices: Every category, for the lines' drop-down.
        household: The people, for the column "For".

    Returns:
        A `dbc.Modal`. The page's callbacks open it and fill every part.
    """
    body = dbc.ModalBody(
        [
            html.Div(id=HEADER_ID, className="mb-2"),
            _helper_row(),
            grid.build_grid(
                LINES_ID,
                line_columns(category_choices, household),
                "No lines.",
                row_selection=True,
                plain=True,
                height=theme.WINDOW_GRID_HEIGHT,
                context=people_names.grid_context(household),
            ),
            html.Div(id=REMAINING_ID, className="fw-bold mt-2"),
            html.Div(id=PROBLEMS_ID, className="mt-2"),
            html.Hr(),
            html.H5("History"),
            html.Div(id=HISTORY_ID),
            # One whole number about the window; see the module docstring.
            dcc.Input(id=OPENED_VERSION_ID, type="number", className=HIDDEN_CLASS),
        ]
    )
    footer = dbc.ModalFooter(
        [
            *_undo_section(),
            dbc.Button(
                "Save", id=SAVE_ID, color=theme.SUCCESS_COLOR, className="ms-auto"
            ),
            window_buttons.quiet_button("Cancel", CANCEL_ID),
        ]
    )
    return dbc.Modal(
        [dbc.ModalHeader(dbc.ModalTitle("Break up")), body, footer],
        id=WINDOW_ID,
        size=theme.WINDOW_SIZE,
        scrollable=True,
        is_open=False,
        backdrop="static",
    )
