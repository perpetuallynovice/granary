"""The refund windows: link a refund to its purchase, or look at such a link.

How it fits the app: a click on the "Item" cell of a refund opens the first window, and
a click on a row that is linked already opens the second (`finance/refund_windows.py`
decides which). The Review page has the first window as well. The callbacks inside it
are in `refund_callbacks.py`; this file only builds the windows and writes their
sentences.

Key ideas for a beginner:

- Each window is a `dbc.Modal`: an in-page window on top of the page.
- "What came back?" is a row of round buttons (`dbc.RadioItems`). Its value names the
  chosen purchase: `12` for a whole row or receipt, `12-3` for piece 3 of it. For an
  ordinary purchase there is only one answer, so the question is hidden, but its value
  is still there. That way one place always says what was chosen.
- The Link button carries the purchase whose lines are on the screen in its own `value`,
  with a short code for those lines. So what is linked is always what was shown: if the
  rows changed in another window meanwhile, Link is refused.

The amounts under "If you link them" are worked out by `finance/refund_links.py`, which
really makes the link, reads the figures, and undoes it again.
"""

import datetime

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import grid, link_picker_view, window_buttons
from app.components.map_view import full_date
from finance import refund_suggestions
from finance.change_preview import MonthChange
from finance.money import format_money
from finance.people import Household
from finance.records import format_row_id
from finance.refund_links import PAID_BY, LinkedRow, LinkPreview, PersonChange
from finance.refund_suggestions import MoneyLeft
from finance.refund_windows import PickedPurchase, PurchaseChoice

# The pages with a refund window. Review Mode has one of its own beside the list's.
TRANSACTIONS = ""
REVIEW = "review"
REVIEW_CARDS = "review-cards"

# Component IDs. On Transactions a part has exactly this ID; elsewhere the page's name
# comes first (`part_id`).
WINDOW_ID = "refund-window"
TITLE_ID = "refund-title"
PICKER_ID = "refund-picker"
SEARCH_ID = "refund-search"
RESULTS_ID = "refund-results"
PURCHASE_ID = "refund-purchase"
CHOICE_ROW_ID = "refund-choice-row"
CHOICE_ID = "refund-choice"
CHANGES_ID = "refund-changes"
MESSAGE_ID = "refund-message"
LINK_ID = "refund-link"
PICK_ID = "refund-pick-another"
NO_PURCHASE_ID = "refund-no-purchase"
CANCEL_ID = "refund-cancel"
SOLD_ID = "refund-sold-instead"
# Two hidden fields: which refund the window is about, and the currency of its figures.
REFUND_ID = "refund-row"
CURRENCY_ID = "refund-currency"

LINKED_WINDOW_ID = "refund-linked-window"
LINKED_TITLE_ID = "refund-linked-title"
LINKED_BODY_ID = "refund-linked-body"
LINKED_MESSAGE_ID = "refund-linked-message"
LINKED_CLOSE_ID = "refund-linked-close"
LINKED_INCOME_ID = "refund-linked-income"
UNLINK_BUTTON_TYPE = "refund-unlink"

# The columns of the resale window's list, but a long shop name goes on over two lines,
# so it can be read in a narrow window. The amount needs less than the standard width.
_LABEL_COLUMN, _AMOUNT_COLUMN, *_OTHER_COLUMNS = link_picker_view.RESULT_COLUMNS
RESULT_COLUMNS = [
    {
        **_LABEL_COLUMN,
        "wrapText": True,
        "autoHeight": True,
        "cellStyle": {"lineHeight": "1.5", "paddingTop": "9px", "paddingBottom": "9px"},
    },
    {**_AMOUNT_COLUMN, "width": 140},
    *_OTHER_COLUMNS,
]

HIDDEN_CLASS = link_picker_view.HIDDEN_CLASS
SEARCH_PLACEHOLDER = "Search descriptions, amounts, dates"
NO_RESULTS_MESSAGE = "Nothing matches. Try other words."
WHOLE_RECEIPT_LABEL = "The whole receipt"

LINKED_MESSAGE = "Linked. The refund now counts where its purchase counts."
NO_PURCHASE_MESSAGE = "Saved. No purchase will be suggested for this row again."
UNLINKED_MESSAGE = "Unlinked. Both rows count on their own again."
ROW_GONE_MESSAGE = "This row changed meanwhile. Close the window and look again."

# Why a purchase is suggested, one sentence per reason.
REASON_TEXTS = {
    refund_suggestions.SAME_AMOUNT: "Same shop, about the same amount.",
    refund_suggestions.BIGGER_PURCHASE: "Same shop, bigger amount.",
    refund_suggestions.SAME_AMOUNT_ELSEWHERE: "Another shop, exactly the same amount.",
}
# The people as a sentence names them.
NO_FIGURE_CHANGES = "No figure changes. The two rows are only connected."
NOTHING_BACK_YET = "Nothing has come back yet."
LEFT_UNKNOWN = "What is left is not known, because an exchange rate is missing."
NO_RATE_NOTE = (
    "An exchange rate is missing. These amounts are in the refund's own currency, and"
    " the charts leave them out."
)
ON_HOLD_TEXT = (
    "This link is on hold, because one of the two rows is a transfer now. Both count as"
    " if they were not linked. Give the row another category, or unlink it."
)
DELETED_LINK_TEXT = (
    "The purchase of this refund is deleted, so the refund counts by itself. To unlink"
    " the two, restore the purchase first."
)
SHARED_TEXT = (
    "This refund was shared over a whole receipt. Unlink puts it together again."
)
SHARED_APART_TEXT = (
    "This refund was shared over a whole receipt. Unlink removes all its links, but it"
    " stays broken up, because a part was changed by hand."
)


def part_id(page: str, part: str) -> str:
    """Name one part of the refund window on one page.

    Args:
        page: `TRANSACTIONS`, `REVIEW` or `REVIEW_CARDS`.
        part: One of the IDs above, such as `LINK_ID`.

    Returns:
        For example `refund-link` or `review-refund-link`.
    """
    return f"{page}-{part}" if page else part


def can_sell_instead(page: str) -> bool:
    """Say whether "I sold something instead" shows.

    It opens the resale window, which only Transactions has.
    """
    return page == TRANSACTIONS


# ---------------------------------------------------------------------------
# Sentences
# ---------------------------------------------------------------------------


def month_text(month: str) -> str:
    """Write a month such as `2025-03` as `March 2025`."""
    return f"{datetime.date.fromisoformat(month + '-01'):%B %Y}"


def row_title(kind: str, row: dict) -> str:
    """Write a window's title: what was clicked.

    Args:
        kind: `Refund` or `Purchase`.
        row: A row of the view, as a dict.

    Returns:
        For example `Refund 40.00 EUR · 5 Nov 2026 · EXAMPLE SHOES`.
    """
    money = format_money(row["amount_cents"], row["currency"])
    return f"{kind} {money} · {full_date(row['txn_date'])} · {row['description']}"


def purchase_text(purchase: PickedPurchase | LinkedRow) -> str:
    """Write a purchase on one line: date, account, the bank's text and the amount."""
    money = format_money(purchase.amount_cents, purchase.currency)
    return (
        f"{full_date(purchase.txn_date)} · {purchase.account_name} · "
        f"{purchase.description} · {money}"
    )


def left_text(preview: LinkPreview, cost_cents: int) -> str:
    """Say what is left of a purchase before this link.

    Args:
        preview: From `refund_links.preview_link`.
        cost_cents: What the purchase (or the chosen piece) cost, as a positive number.

    Returns:
        One sentence.
    """
    if preview.left_before_cents is None:
        return LEFT_UNKNOWN
    if preview.left_before_cents == cost_cents:
        return NOTHING_BACK_YET
    # Below zero, too much came back already: nothing is left, as the warning says too.
    left_cents = max(0, preview.left_before_cents)
    left = format_money(left_cents, preview.purchase_currency)
    about = "about " if preview.left_is_approximate else ""
    return f"Left after earlier refunds: {about}{left}."


def changes_heading(preview: LinkPreview) -> str:
    """Write the line above the changes. An earlier year is named first."""
    if preview.changes_no_figure:
        return NO_FIGURE_CHANGES
    if not preview.changes:
        return "If you link them, no month and no category changes."
    if preview.earlier_years:
        years = ", ".join(str(year) for year in preview.earlier_years)
        noun = "an earlier year changes"
        if len(preview.earlier_years) > 1:
            noun = "earlier years change"
        return f"If you link them, {noun} ({years}):"
    # Income that turns into less spending, or a new person or place, is more than that.
    is_one_month = len({change.month for change in preview.changes}) == 1
    is_one_kind = len({change.kind for change in preview.changes}) == 1
    moves_more = preview.people or preview.moves_something_else
    if is_one_month and is_one_kind and not moves_more:
        return "If you link them, only the category changes:"
    return "If you link them:"


def people_texts(changes: tuple[PersonChange, ...], household: Household) -> list[str]:
    """Say that a refund would count under another person.

    Args:
        changes: From `LinkPreview.people`.
        household: The people, for their names.

    Returns:
        `Counts under Ana instead of Ben.` when who paid and who funded change the
        same way. Else one sentence for each that changes, starting with "Paid by:" or
        "Funded by:". Empty when nobody changes.
    """
    moves = [(one.person_before, one.person_after) for one in changes]
    is_same_move = len(moves) == 2 and moves[0] == moves[1]
    sentences = []
    for one in changes[:1] if is_same_move else changes:
        after = household.name_of(one.person_after)
        before = household.name_of(one.person_before)
        where = f"under {after} instead of {before}."
        if is_same_move:
            sentences.append(f"Counts {where}")
        elif one.field == PAID_BY:
            sentences.append(f"Paid by: counts {where}")
        else:
            sentences.append(f"Funded by: counts {where}")
    return sentences


def change_cells(change: MonthChange) -> list[str]:
    """Write one change as the four cells of its line."""
    sign = "+" if change.change_cents > 0 else ""
    money = f"{sign}{format_money(change.change_cents, change.currency)}"
    return [month_text(change.month), change.category, change.kind, money]


def too_much_text(preview: LinkPreview) -> str:
    """Warn that a refund is bigger than what is left.

    Returns:
        `This is 5.00 EUR more than what is left.`, or "" when it fits.
    """
    if preview.more_than_left_cents == 0:
        return ""
    money = format_money(preview.more_than_left_cents, preview.purchase_currency)
    about = "about " if preview.left_is_approximate else ""
    return f"This is {about}{money} more than what is left."


def counts_as_text(row: dict, left: MoneyLeft) -> str:
    """Say what a purchase still counts as, and where.

    Args:
        row: The clicked row of the view, on either side: a linked refund has its
            purchase's category and counting date.
        left: From `refund_windows.money_left`.

    Returns:
        For example `Counts as 40.00 EUR in Clothes, March 2025.` On the refund's side
        it starts with "The purchase counts", because the title names the refund there.
    """
    subject = "Counts" if row["amount_cents"] < 0 else "The purchase counts"
    where = f"in {row['category']}, {month_text(row['counts_on'][:7])}"
    if left.left_cents is None:
        return f"{subject} {where}. {LEFT_UNKNOWN}"
    about = "about " if left.is_approximate else ""
    money = format_money(abs(left.left_cents), left.currency)
    if left.left_cents < 0:
        # Not `capitalize()`: that would turn EUR into eur.
        about = "About " if left.is_approximate else ""
        return f"{about}{money} more came back than was paid, {where}."
    return f"{subject} as {about}{money} {where}."


# ---------------------------------------------------------------------------
# The parts that change while the refund window is open
# ---------------------------------------------------------------------------


def choice_label(choice: PurchaseChoice) -> str:
    """Write one answer to "What came back?"."""
    money = format_money(choice.amount_cents, choice.currency)
    if choice.category is None:
        return f"{WHOLE_RECEIPT_LABEL} · {money}"
    note = f" · {choice.notes}" if choice.notes else ""
    return f"{choice.category} · {money}{note}"


def choice_options(purchase: PickedPurchase | None) -> list[dict]:
    """Build the round buttons of "What came back?".

    Args:
        purchase: From `refund_windows.describe_purchase`; None gives no buttons.

    Returns:
        One option per choice; its value is the row ID (`12` or `12-3`).
    """
    if purchase is None:
        return []
    return [
        {"label": choice_label(choice), "value": format_row_id(*choice.row)}
        for choice in purchase.choices
    ]


def link_value(row_key: str, preview: LinkPreview) -> str:
    """Write what the Link button carries: the purchase, and which lines were shown."""
    return f"{row_key} {preview.fingerprint}"


def read_link_value(value: str) -> tuple[str, str]:
    """Read back what `link_value` wrote: the row ID and the fingerprint."""
    row_key, _space, fingerprint = value.partition(" ")
    return row_key, fingerprint


def choice_row_class(options: list[dict]) -> str:
    """Show the question only when there is something to choose."""
    return "mb-3" if len(options) > 1 else HIDDEN_CLASS


def purchase_section(purchase: PickedPurchase, reason: str | None, left: str) -> list:
    """Build the lines about the picked purchase.

    Args:
        purchase: The purchase.
        reason: Why the app suggests it; None when it was picked from the list.
        left: The sentence of `left_text`, or "" while no piece is chosen.

    Returns:
        A heading, the purchase, and one line with the reason and what is left.
    """
    heading = "Purchase" if reason is None else "Likely purchase"
    facts = " ".join(text for text in (REASON_TEXTS.get(reason, ""), left) if text)
    return [
        html.Div(heading, className="fw-semibold"),
        html.Div(purchase_text(purchase)),
        html.Div(facts, className="mb-3"),
    ]


def changes_section(preview: LinkPreview, household: Household) -> list:
    """Build "If you link them": the warning, the heading, and what changes.

    Args:
        preview: From `refund_links.preview_link`.
        household: The people, for their names.

    Returns:
        The components: a line for each month and category, then one for each change of
        person.
    """
    parts = []
    warning = too_much_text(preview)
    if warning:
        parts.append(dbc.Alert(warning, color=theme.WARNING_COLOR, className="py-2"))
    parts.append(html.Div(changes_heading(preview), className="fw-semibold"))
    lines = []
    for change in preview.changes:
        *words, money = change_cells(change)
        cells = [html.Td(word) for word in words]
        lines.append(html.Tr([*cells, html.Td(money, className="text-end")]))
    if lines:
        parts.append(
            dbc.Table(
                html.Tbody(lines), borderless=True, size="sm", class_name="w-auto"
            )
        )
    parts += [html.Div(text) for text in people_texts(preview.people, household)]
    if preview.has_no_rate:
        parts.append(html.Div(NO_RATE_NOTE))
    return parts


def linked_section(row: dict, links: list[LinkedRow], left: MoneyLeft | None) -> list:
    """Build the body of the linked window.

    Args:
        row: The clicked row of the view.
        links: From `refund_links.list_links_of`.
        left: From `refund_windows.money_left`.

    Returns:
        One line per linked row, each with its Unlink button, and what the purchase
        still counts as (or that the link is on hold). Without links, one sentence
        that the purchase is deleted.
    """
    # Only a refund can get here without a row to show: a purchase whose refunds are all
    # deleted has no refund line to click.
    if not links:
        return [html.Div(DELETED_LINK_TEXT)]
    is_purchase = row["amount_cents"] < 0
    parts = []
    for link in links:
        text = purchase_text(link)
        if is_purchase:
            money = format_money(link.amount_cents, link.currency)
            text = f"{money} came back on {full_date(link.txn_date)}"
        button = dbc.Button(
            "Unlink",
            id={"type": UNLINK_BUTTON_TYPE, "link": link.refund_link_id},
            color=theme.SECONDARY_BUTTON_COLOR,
            outline=True,
            size="sm",
        )
        line = html.Div([html.Span(text), button], className=theme.NARROWING_BAR_CLASS)
        parts.append(line)

    if any(link.stays_apart for link in links):
        parts.append(html.Div(SHARED_APART_TEXT, className="mb-2"))
    elif any(link.made_by_sharing for link in links):
        parts.append(html.Div(SHARED_TEXT, className="mb-2"))
    if any(link.is_on_hold for link in links):
        parts.append(html.Div(ON_HOLD_TEXT, className="mb-2"))
    if left is not None and not all(link.is_on_hold for link in links):
        parts.append(html.Div(counts_as_text(row, left)))
    return parts


# ---------------------------------------------------------------------------
# The windows
# ---------------------------------------------------------------------------


def _small_link(text: str, component_id: str) -> html.Div:
    """Make a small link on a line of its own, below the buttons of a window.

    The buttons sit side by side in the window's last row. `w-100` (the full width) does
    not fit beside them, so the link moves to the next line.
    """
    button = html.Button(text, id=component_id, className=theme.JUMP_LINK_CLASS)
    return html.Div(button, className="w-100")


def _picker(page: str) -> html.Div:
    """Build a page's search box and list of purchases (hidden until needed)."""
    return html.Div(
        [
            dbc.Input(
                id=part_id(page, SEARCH_ID),
                debounce=True,
                placeholder=SEARCH_PLACEHOLDER,
                className="mb-2",
            ),
            grid.build_grid(
                part_id(page, RESULTS_ID),
                RESULT_COLUMNS,
                NO_RESULTS_MESSAGE,
                row_selection=True,
                plain=True,
                height=theme.WINDOW_LIST_HEIGHT,
            ),
        ],
        id=part_id(page, PICKER_ID),
        className=HIDDEN_CLASS,
    )


def build_refund_window(page: str = TRANSACTIONS) -> dbc.Modal:
    """Build the (closed) window that links a refund to its purchase.

    Args:
        page: `TRANSACTIONS`, `REVIEW` or `REVIEW_CARDS`.

    Returns:
        A `dbc.Modal` the page's callbacks open and fill.
    """
    question = html.Div(
        [
            html.Div("What came back?", className="fw-semibold"),
            dbc.RadioItems(id=part_id(page, CHOICE_ID), options=[]),
        ],
        id=part_id(page, CHOICE_ROW_ID),
        className=HIDDEN_CLASS,
    )
    body = dbc.ModalBody(
        [
            _picker(page),
            html.Div(id=part_id(page, PURCHASE_ID)),
            question,
            html.Div(id=part_id(page, CHANGES_ID)),
            html.Div(id=part_id(page, MESSAGE_ID)),
            html.Div(id=part_id(page, REFUND_ID), hidden=True),
            html.Div(id=part_id(page, CURRENCY_ID), hidden=True),
        ]
    )
    grey = theme.SECONDARY_BUTTON_COLOR
    footer = dbc.ModalFooter(
        [
            dbc.Button(
                "Link",
                id=part_id(page, LINK_ID),
                color=theme.SUCCESS_COLOR,
                disabled=True,
            ),
            dbc.Button(
                "Pick another", id=part_id(page, PICK_ID), color=grey, outline=True
            ),
            dbc.Button(
                "No purchase",
                id=part_id(page, NO_PURCHASE_ID),
                color=grey,
                outline=True,
            ),
            window_buttons.quiet_button("Cancel", part_id(page, CANCEL_ID)),
        ]
    )
    if can_sell_instead(page):
        footer.children.append(_small_link("I sold something instead", SOLD_ID))
    return dbc.Modal(
        [dbc.ModalHeader(dbc.ModalTitle(id=part_id(page, TITLE_ID))), body, footer],
        id=part_id(page, WINDOW_ID),
        size=theme.WINDOW_SIZE,
        scrollable=True,
        is_open=False,
        backdrop="static",
    )


def build_linked_window() -> dbc.Modal:
    """Build the (closed) window for a refund or a purchase that is linked.

    Returns:
        A `dbc.Modal` the page's callbacks open and fill.
    """
    body = dbc.ModalBody(
        [
            html.Div(id=LINKED_BODY_ID, className="mb-3"),
            html.Div(id=LINKED_MESSAGE_ID),
        ]
    )
    footer = dbc.ModalFooter(
        [
            window_buttons.quiet_button("Close", LINKED_CLOSE_ID),
            _small_link("Link to Income instead", LINKED_INCOME_ID),
        ]
    )
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(id=LINKED_TITLE_ID)),
            body,
            footer,
        ],
        id=LINKED_WINDOW_ID,
        size=theme.WINDOW_SIZE,
        scrollable=True,
        is_open=False,
        backdrop="static",
    )
