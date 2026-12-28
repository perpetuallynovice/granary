"""The panel of one opened category, with its small forms.

How it fits the app: on the Categories page a click on a category opens this panel
under its group. It says what the category is and how much it is used, and offers
quiet links (Rename, Move, ...). A link opens its ONE form under the links, in the
same place as the last one, so two forms can never be open together.

Every link is a button with an id made of two parts, `{"type": ..., "form": ...}`.
Dash calls that a *pattern id*: one callback on the page can listen to all buttons of
the type, also those that appear later inside a form ("Cancel" is one of them).

This file only draws. The callbacks are in `app/pages/categories.py`, the changes
themselves in `finance/categories.py` and `finance/category_changes.py`.
"""

from collections.abc import Mapping

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import color_choice
from app.components.change_text import income_and_spending_line, months_text
from app.components.messages import count_text
from finance import group_colors
from finance.category_changes import MergePreview
from finance.money import format_money
from finance.queries import CategoryAmounts

GROUP_SUGGESTIONS_ID = "category-group-suggestions"

# A hidden box holding which category the forms act on.
OPEN_NAME_ID = "category-open-name"
FORM_ID = "category-form"
FORM_LINK_TYPE = "category-form-link"

# The forms a link can open. `CLOSED` is what Cancel asks for.
RENAME, MOVE, MEANING = "rename", "move", "meaning"
MERGE, DELETE_FORM = "merge", "delete"
RENAME_GROUP, CLOSED = "rename-group", "closed"
LINK_LABELS = {
    RENAME: "Rename",
    MOVE: "Move",
    MEANING: "Meaning",
    MERGE: "Merge",
    DELETE_FORM: "Delete",
}

NAME_BOX_ID = "category-form-name"
RENAME_SAVE_ID = "category-rename-save"
GROUP_BOX_ID = "category-form-group"
MOVE_SAVE_ID = "category-move-save"
MEANING_BOX_ID = "category-form-meaning"
MEANING_SAVE_ID = "category-meaning-save"
DELETE_ID = "category-delete"
GROUP_NAME_BOX_ID = "category-form-group-name"
# Hidden: the group being renamed, and the group it would be joined with.
GROUP_OLD_ID = "category-group-old"
GROUP_JOIN_NAME_ID = "category-group-join-name"
GROUP_SAVE_ID = "category-group-save"
GROUP_COLOR_ID = "category-group-color"
# Hidden: the color the group had when the form was opened.
GROUP_COLOR_BEFORE_ID = "category-group-color-before"
GROUP_COLOR_NOTE_ID = "category-group-color-note"
GROUP_QUESTION_ID = "category-group-question"
GROUP_JOIN_ID = "category-group-join"

MERGE_TARGET_ID = "category-merge-target"
MERGE_WARNING_ID = "category-merge-warning"
# Hidden: the category the warning on screen was worked out for.
MERGE_CONFIRMED_ID = "category-merge-confirmed"
MERGE_ID = "category-merge"

NO_BREAK_SPACE = "\u00a0"

CATEGORY_SAVED_MESSAGE = "Category saved."
CATEGORY_DELETED_MESSAGE = "Category deleted."
GROUP_SAVED_MESSAGE = "Group saved."
MERGED_MESSAGE = "Merged '{source}' into '{target}'."
BACKUP_FAILED_MESSAGE = "The backup could not be made, so nothing was merged."
FINAL_TEXT = "This cannot be undone here. The app makes a backup first."
SAME_TOTALS_TEXT = "Income and spending stay the same."
SAVE_FAILED_MESSAGE = "That change was not saved. Please try again."


def form_link(form: str, label: str) -> dbc.Button:
    """Build a quiet link that opens a form (or closes it, for `CLOSED`).

    Args:
        form: One of the form names above.
        label: The words to click.

    Returns:
        A button that looks like a link.
    """
    return dbc.Button(
        label,
        id={"type": FORM_LINK_TYPE, "form": form},
        color=theme.TEXT_BUTTON_COLOR,
        className=theme.PANEL_LINK_CLASS,
    )


def _buttons(button: dbc.Button) -> html.Div:
    """Put a form's button and Cancel beside each other."""
    return html.Div(
        [button, form_link(CLOSED, "Cancel")], className=theme.PANEL_BUTTONS_CLASS
    )


def _links() -> html.Div:
    """Build the row of links, with a dot between two of them."""
    parts: list = []
    for form, label in LINK_LABELS.items():
        if parts:
            parts.append(html.Span("·", className=theme.MUTED_TEXT_CLASS))
        parts.append(form_link(form, label))
    return html.Div(parts, className=theme.PANEL_LINKS_CLASS)


def _amounts_sentence(label: str, own_cents: int, extra_cents: int, code: str) -> str:
    """Write one kind of money, with the two amounts apart and never added."""
    # A no-break space keeps an amount and its currency on one line.
    own, extra = (
        format_money(cents, code).replace(" ", NO_BREAK_SPACE)
        for cents in (own_cents, extra_cents)
    )
    return f"{label}: {own}. Also from other categories: {extra}."


def amounts_text(amounts: CategoryAmounts) -> str:
    """Write what a category holds itself and as an extra, apart.

    Args:
        amounts: What `queries.get_category_amounts` worked out.

    Returns:
        The sentences, or "" when no other category's row also belongs here (its
        own amount alone is already on the charts).
    """
    if not amounts.has_extra_rows:
        return ""
    code = amounts.currency
    has_income = amounts.earned_cents != 0 or amounts.extra_earned_cents != 0
    has_spending = amounts.spent_cents != 0 or amounts.extra_spent_cents != 0
    sentences = []
    if has_spending or not has_income:
        sentences.append(
            _amounts_sentence(
                "Last 12 months", amounts.spent_cents, amounts.extra_spent_cents, code
            )
        )
    if has_income:
        sentences.append(
            _amounts_sentence(
                "Money in, last 12 months",
                amounts.earned_cents,
                amounts.extra_earned_cents,
                code,
            )
        )
    if amounts.rows_left_out:
        rows = count_text(amounts.rows_left_out, "row has", "rows have")
        sentences.append(f"{rows} no exchange rate.")
    return " ".join(sentences)


def build_panel(category: dict, amounts: CategoryAmounts | None = None) -> html.Div:
    """Build the panel of one opened category.

    Args:
        category: One row of `categories.list_categories`, as a dictionary.
        amounts: Its amounts of the last 12 months, or None to show none.

    Returns:
        Its name, its meaning, how much it is used, the links, and an empty place
        for the form a link opens.
    """
    rules_text = count_text(int(category["rules_using"]), "rule", "rules")
    rows_text = count_text(int(category["rows_using"]), "row", "rows")
    lines = []
    meaning = meaning_text(category)
    if meaning:
        lines.append(html.P(meaning, className="mb-1"))
    lines.append(
        html.P(
            f"Used by {rules_text} and {rows_text}.",
            className=f"{theme.MUTED_TEXT_CLASS} mb-1",
        )
    )
    amounts_line = amounts_text(amounts) if amounts is not None else ""
    if amounts_line:
        lines.append(html.P(amounts_line, className="mb-1"))
    return html.Div(
        [
            dbc.Input(id=OPEN_NAME_ID, type="hidden", value=category["name"]),
            html.H3(category["name"]),
            *lines,
            _links(),
            html.Div(id=FORM_ID),
        ],
        className=theme.CATEGORY_PANEL_CLASS,
    )


def meaning_text(category: dict) -> str:
    """Return a category's meaning, or "" (pandas may write "not a number")."""
    return category["meaning"] if isinstance(category["meaning"], str) else ""


# --- The forms --------------------------------------------------------------------


def group_color_note(numbers: Mapping[str, int], group: str, number: int) -> str:
    """Say before saving which other group gets this group's color.

    Args:
        numbers: Every group's color number.
        group: The group whose form is open.
        number: The chosen color.

    Returns:
        Such as "Home gets teal instead.", or "" when no other group changes.
    """
    other = group_colors.group_after(numbers, group, number)
    if other is None or group not in numbers:
        return ""
    return f"{other} gets {theme.group_color_name(numbers[group])} instead."


def _group_color_choice(numbers: Mapping[str, int], group: str) -> html.Div:
    """Build the 14 colors, each with the group that has it."""
    users = {number: name for name, number in numbers.items()}
    labeled = zip(theme.GROUP_COLOR_LABELS, theme.GROUP_COLORS, strict=True)
    options = [
        color_choice.ColorOption(number, label, color, users.get(number, "free"))
        for number, (label, color) in enumerate(labeled, start=1)
    ]
    # A group from the 15th on has a lighter color, which is not among the choices.
    own = numbers.get(group)
    chosen = own if own in range(1, len(options) + 1) else None
    return html.Div(
        [
            color_choice.build(GROUP_COLOR_ID, "Color of the group", options, chosen),
            dbc.Input(id=GROUP_COLOR_BEFORE_ID, type="hidden", value=chosen),
            html.Div(
                id=GROUP_COLOR_NOTE_ID, className=theme.COLOR_NOTE_CLASS, role="status"
            ),
        ],
        className="mt-3",
    )


def _box_form(label: str, box: dbc.Input, save_id: str, *below: object) -> html.Div:
    """Build a form with one box and Save.

    Args:
        label: The words above the box.
        box: The box.
        save_id: The id of its Save button.
        below: Anything that goes under Save.

    Returns:
        The form.
    """
    return html.Div(
        [
            dbc.Label(label, html_for=box.id),
            box,
            html.Div(dbc.Button("Save", id=save_id), className="mt-2"),
            *below,
        ],
        className=theme.PANEL_FORM_CLASS,
    )


def rename_form(category: dict) -> html.Div:
    """Build the Rename form: the name, ready to be changed."""
    box = dbc.Input(id=NAME_BOX_ID, value=category["name"])
    return _box_form("New name", box, RENAME_SAVE_ID)


def move_form(category: dict) -> html.Div:
    """Build the Move form, with the link to rename the whole group instead."""
    group_name = category["group_name"]
    box = dbc.Input(id=GROUP_BOX_ID, value=group_name, list=GROUP_SUGGESTIONS_ID)
    link = form_link(RENAME_GROUP, f"Rename the group '{group_name}' instead")
    return _box_form("Group", box, MOVE_SAVE_ID, html.Div(link, className="mt-2"))


def meaning_form(category: dict) -> html.Div:
    """Build the Meaning form."""
    box = dbc.Input(id=MEANING_BOX_ID, value=meaning_text(category))
    return _box_form("Meaning", box, MEANING_SAVE_ID)


def group_form(category: dict, numbers: Mapping[str, int]) -> html.Div:
    """Build the form that renames the category's whole group, or colors it.

    Args:
        category: The opened category.
        numbers: Every group's color number.

    Returns:
        The form.
    """
    group_name = category["group_name"]
    box = dbc.Input(id=GROUP_NAME_BOX_ID, value=group_name)
    return html.Div(
        [
            dbc.Label(f"New name for the group '{group_name}'", html_for=box.id),
            box,
            _group_color_choice(numbers, group_name),
            _buttons(dbc.Button("Save", id=GROUP_SAVE_ID)),
            dbc.Input(id=GROUP_OLD_ID, type="hidden", value=group_name),
            html.Div(id=GROUP_QUESTION_ID),
        ],
        className=theme.PANEL_FORM_CLASS,
    )


def join_question(
    group_name: str, other: str, count: int, is_color_chosen: bool = False
) -> html.Div:
    """Ask before two groups become one.

    Args:
        group_name: The group being renamed.
        other: The group that already has the new name.
        count: How many categories would move.
        is_color_chosen: True when another color was chosen in the same form. The
            joined group keeps the other group's color, so the question says so.

    Returns:
        The question with Join and Cancel. A hidden box keeps the name that was
        asked about, so typing on in the box above cannot change what Join does.
    """
    categories_text = count_text(count, "category", "categories")
    return html.Div(
        [
            html.P(
                f"'{other}' already exists. Put the {categories_text} of"
                f" '{group_name}' in it?"
            ),
            html.P(f"It keeps the color of '{other}'." if is_color_chosen else None),
            dbc.Input(id=GROUP_JOIN_NAME_ID, type="hidden", value=other),
            _buttons(dbc.Button("Join", id=GROUP_JOIN_ID)),
        ],
        className=theme.PANEL_FORM_CLASS,
    )


def merge_form(name: str, choices: list[str]) -> html.Div:
    """Build the Merge form: into which category, and a place for the warning.

    Args:
        name: The opened category.
        choices: Every category of the list; the opened one is left out.

    Returns:
        The form.
    """
    return html.Div(
        [
            dbc.Label(f"Merge '{name}' into", html_for=MERGE_TARGET_ID),
            dbc.Select(
                id=MERGE_TARGET_ID,
                options=[choice for choice in choices if choice != name],
                placeholder="Category",
            ),
            html.Div(id=MERGE_WARNING_ID),
        ],
        className=theme.PANEL_FORM_CLASS,
    )


def _merge_reach_line(target: str, preview: MergePreview) -> str:
    """Say how many transactions and rules a merge changes."""
    summary = preview.summary
    rules_text = count_text(preview.rule_count, "rule", "rules")
    if summary.transaction_count == 0:
        return f"This moves {rules_text} to '{target}'. No transactions move."
    rows_text = count_text(summary.transaction_count, "transaction", "transactions")
    reach = f"{rows_text} ({months_text(summary)}) and {rules_text}"
    # When the target starts to count as a refund, its own rows change too, and they
    # are in the count although they do not move.
    if preview.becomes_refund == target:
        return f"This changes {reach}, counting those already in '{target}'."
    return f"This moves {reach} to '{target}'."


def merge_warning_lines(target: str, preview: MergePreview) -> list[str]:
    """Write the warning before a merge.

    Args:
        target: The category that stays.
        preview: What `category_changes.preview_merge` worked out.

    Returns:
        The sentences, one per line on screen.
    """
    summary = preview.summary
    lines = [_merge_reach_line(target, preview)]
    if summary.extras_changed_count:
        others = count_text(
            summary.extras_changed_count, "other transaction", "other transactions"
        )
        lines.append(f"On {others} only the extra categories change.")
    if preview.becomes_refund is not None:
        lines.append(f"Money in under '{preview.becomes_refund}' becomes a refund.")
    changed = [line for line in summary.lines if line.income_change_cents != 0]
    lines += [income_and_spending_line(line) for line in changed]
    if not changed:
        lines.append(SAME_TOTALS_TEXT)
    return [*lines, FINAL_TEXT]


def merge_warning(target: str, preview: MergePreview) -> html.Div:
    """Build the warning with its Merge and Cancel buttons.

    Args:
        target: The category that stays. A hidden box keeps it, so Merge can only
            do what this warning describes.
        preview: What `category_changes.preview_merge` worked out.

    Returns:
        The warning.
    """
    lines = merge_warning_lines(target, preview)
    return html.Div(
        [
            *[html.P(line, className="mb-1") for line in lines],
            dbc.Input(id=MERGE_CONFIRMED_ID, type="hidden", value=target),
            _buttons(dbc.Button("Merge", id=MERGE_ID)),
        ],
        className=theme.PANEL_FORM_CLASS,
    )


def delete_form(name: str, problem: str | None) -> html.Div:
    """Build the Delete form, or say why the category cannot be deleted.

    Args:
        name: The category.
        problem: What `categories.delete_problem` said.

    Returns:
        The question with Delete and Cancel, or only the reason.
    """
    if problem is not None:
        return html.Div(html.P(problem), className=theme.PANEL_FORM_CLASS)
    return html.Div(
        [
            html.P(f"Delete '{name}'? Nothing uses it."),
            _buttons(
                dbc.Button(
                    "Delete", id=DELETE_ID, color=theme.ERROR_COLOR, outline=True
                )
            ),
        ],
        className=theme.PANEL_FORM_CLASS,
    )
