"""The Settings page's cards, and the warning shown before a change.

This file only builds display pieces, so tests can reach it without a browser. The
settings themselves are explained in `finance/settings.py`.

The two cards about categories work the same way (a choice, a Save button, a place for
messages), so their ids are written as dictionaries such as
`{"type": "settings-save", "setting": "refunds"}`. Dash calls these
"pattern-matching ids": one callback can serve both cards, and it is told which
card was used by the `setting` part.

The warning carries a hidden box with the choice it was worked out for. Confirm
saves what that box holds, so it can only ever save what was warned about.

A card with an on/off switch changes no figure, so it saves at once, without a warning.
"""

import datetime
import json
from collections.abc import Mapping, Sequence

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import date_box, page_heading, window_buttons
from app.components.change_text import income_and_spending_line, reach_text
from finance.categories import UNCATEGORIZED_GROUP, UNCATEGORIZED_NAME
from finance.change_preview import ChangeSummary
from finance.money import format_money
from finance.people import Household, can_compare_people
from finance.shortcuts import SHORTCUT_ACTIONS, key_name

PAGE_TITLE = "Settings"

# The `setting` part of the ids.
REFUNDS = "refunds"
MONTHLY_DEFAULT = "monthly-default"

# The `type` part of the ids.
CHOICE_TYPE = "settings-choice"
SAVE_TYPE = "settings-save"
MESSAGE_TYPE = "settings-message"
WARNED_CHOICE_TYPE = "settings-warned-choice"
CONFIRM_TYPE = "settings-confirm"
CANCEL_TYPE = "settings-cancel"

REFUNDS_TITLE = "Money in counts as a refund"
REFUNDS_HELP = "Money coming into these categories is never counted as income."
REFUNDS_PLACEHOLDER = "No category chosen"
MONTHLY_TITLE = "Default category for monthly charges"
MONTHLY_HELP = (
    "A monthly charge that no hand choice, rule, shop memory or Claude suggestion"
    " names gets this category and waits on Review. Uncategorized means that nothing"
    " is chosen for it."
)
MONTHLY_NOTE = "All other transactions, including income, start as Uncategorized."

OFFER_SWITCH_ID = "settings-offer-switch"
OFFER_MESSAGE_ID = "settings-offer-message"
OFFER_SHOPS_ID = "settings-offer-shops"
ASK_AGAIN_ID = {"type": "settings-ask-again", "index": 0}
OFFER_TITLE = "Offer to file the rest the same way"
OFFER_HELP = (
    "After you file the same shop twice under one category, Review Mode offers to file"
    " its other waiting rows too."
)
ASK_AGAIN_LABEL = "Ask again"

SHORTCUTS_SWITCH_ID = "settings-shortcuts-switch"
SHORTCUTS_LINES_ID = "settings-shortcuts-lines"
SHORTCUTS_MESSAGE_ID = "settings-shortcuts-message"
SHORTCUTS_RESET_ID = "settings-shortcuts-reset"
# `shortcuts.js` writes the pressed key into this hidden field.
PRESSED_KEY_ID = "settings-pressed-key"
SHORTCUTS_TITLE = "Keyboard shortcuts"
SHORTCUTS_HELP = "For Review Mode."
PRESS_A_KEY_LABEL = "Press a key"
RESET_LABEL = "Reset to the usual keys"
RESET_MESSAGE = "The usual keys are back."

# The starting day of "Who carried what" on Overview.
STARTING_DAY_ID = "settings-starting-day"
STARTING_DAY_SAVE_ID = "settings-starting-day-save"
STARTING_DAY_CLEAR_ID = "settings-starting-day-clear"
STARTING_DAY_NOTE_ID = "settings-starting-day-note"
STARTING_DAY_MESSAGE_ID = "settings-starting-day-message"
CARRIED_TITLE = "Who carried what"
CARRIED_HELP = (
    "A chart on Overview: what each of you paid, whose cost it was, and your income,"
    " from this day until today."
)
STARTING_DAY_LABEL = "Starting day"
CLEAR_LABEL = "Clear"
NO_STARTING_DAY_NOTE = "Who carried what shows on Overview once a day is set."
CLEARED_MESSAGE = "Cleared. Whom each cost is for stays as it is."
NO_DAY_MESSAGE = "Type a day first."

date_box.connect(STARTING_DAY_ID)

NOT_LISTED_MARK = " (not in your list yet)"
NOTHING_TO_SAVE_MESSAGE = "Nothing to save."
SAVED_MESSAGE = "Saved."
BUSY_MESSAGE = (
    "Nothing was changed: the app is busy saving something else, such as a bank"
    " sync. Try again in a moment."
)
FAILED_MESSAGE = "Nothing was changed: the database could not be read or written."
KEPT_STAYS_TEXT = "What you kept stays the same."
STILL_WAITING_TEXT = "These charges still wait on Review."


def component_id(component_type: str, setting: object) -> dict:
    """Write the id of one part of one card.

    Args:
        component_type: One of the `..._TYPE` names above.
        setting: `REFUNDS`, `MONTHLY_DEFAULT`, or Dash's `MATCH`.

    Returns:
        The pattern-matching id.
    """
    return {"type": component_type, "setting": setting}


def choice_options(listed: Sequence[str], stored: Sequence[str]) -> list[dict]:
    """List what a card offers: the category list, plus stored names not in it.

    Args:
        listed: The names in the category list, in display order.
        stored: The names the setting holds now.

    Returns:
        Options for a `dcc.Dropdown`, the unlisted names last and marked.
    """
    options = [{"label": name, "value": name} for name in listed]
    for name in stored:
        if name not in listed:
            options.append({"label": name + NOT_LISTED_MARK, "value": name})
    return options


def default_label(name: str) -> str:
    """Write a monthly default for the screen; only the built-in name differs.

    Args:
        name: The stored name, such as `uncategorized` or `Phone`.

    Returns:
        `Uncategorized` for the built-in name, any other name as it is.
    """
    return UNCATEGORIZED_GROUP if name == UNCATEGORIZED_NAME else name


def monthly_default_options(listed: Sequence[str], stored: str) -> list[dict]:
    """List what the monthly card offers: `Uncategorized` first, then the list.

    Args:
        listed: The names in the category list, in display order.
        stored: The default chosen now.

    Returns:
        Options for a `dcc.Dropdown`. `transfer` is not offered.
    """
    built_in = {
        "label": default_label(UNCATEGORIZED_NAME),
        "value": UNCATEGORIZED_NAME,
    }
    # The built-in name is already there, so it must not be added again as a
    # stored name that is "not in your list yet".
    other_stored = [] if stored == UNCATEGORIZED_NAME else [stored]
    return [built_in, *choice_options(listed, other_stored)]


def _card(
    setting: str, title: str, help_texts: Sequence[str], choice: dcc.Dropdown
) -> html.Div:
    """Build one card: title, explanation, the choice beside Save, messages."""
    return page_heading.card(
        html.H2(title),
        *[html.P(text, className=theme.MUTED_TEXT_CLASS) for text in help_texts],
        html.Div(
            [
                html.Div(choice, className=theme.SETTING_CHOICE_CLASS),
                dbc.Button("Save", id=component_id(SAVE_TYPE, setting)),
            ],
            className=theme.SETTING_ROW_CLASS,
        ),
        html.Div(
            id=component_id(MESSAGE_TYPE, setting),
            className=theme.SETTING_MESSAGE_CLASS,
        ),
    )


def build_refunds_card(listed: Sequence[str], stored: Sequence[str]) -> html.Div:
    """Build the card that chooses the refund categories.

    Args:
        listed: The names in the category list.
        stored: The refund categories chosen now.

    Returns:
        The card; none, one or several categories can be chosen.
    """
    choice = dcc.Dropdown(
        id=component_id(CHOICE_TYPE, REFUNDS),
        options=choice_options(listed, stored),
        value=list(stored),
        multi=True,
        placeholder=REFUNDS_PLACEHOLDER,
    )
    return _card(REFUNDS, REFUNDS_TITLE, [REFUNDS_HELP], choice)


def build_monthly_default_card(listed: Sequence[str], stored: str) -> html.Div:
    """Build the card that chooses the default category for monthly charges.

    Args:
        listed: The names in the category list.
        stored: The default chosen now.

    Returns:
        The card; exactly one category is always chosen.
    """
    choice = dcc.Dropdown(
        id=component_id(CHOICE_TYPE, MONTHLY_DEFAULT),
        options=monthly_default_options(listed, stored),
        value=stored,
        clearable=False,
    )
    texts = [MONTHLY_HELP, MONTHLY_NOTE]
    return _card(MONTHLY_DEFAULT, MONTHLY_TITLE, texts, choice)


def _switch_card(
    title: str, help_text: str, switch_id: str, is_on: bool, *parts: object
) -> html.Div:
    """Build a card with an on/off switch, which is saved at once.

    Args:
        title: The card's title; the switch stands right of it.
        help_text: The explanation.
        switch_id: The switch's ID.
        is_on: Its stored position.
        *parts: What comes below.

    Returns:
        The card.
    """
    # The label is read out by a screen reader; for everybody else the title says it.
    switch = dbc.Switch(
        id=switch_id,
        value=is_on,
        label=html.Span(title, className="visually-hidden"),
    )
    return page_heading.card(
        html.Div([html.H2(title), switch], className=theme.SETTING_SWITCH_CLASS),
        html.P(help_text, className=theme.MUTED_TEXT_CLASS),
        *parts,
    )


def can_show_shops_not_offered(shops: Sequence[str]) -> bool:
    """Say whether "Not asked for: ..." shows: only when there is such a shop."""
    return bool(shops)


def shops_line(shops: Sequence[str]) -> list:
    """Build "Not asked for: BACKHAUS HAFEN. Ask again".

    Args:
        shops: The shops for which "Don't ask again" was pressed.

    Returns:
        The sentence and its link, or nothing.
    """
    if not can_show_shops_not_offered(shops):
        return []
    link = dbc.Button(
        ASK_AGAIN_LABEL,
        id=ASK_AGAIN_ID,
        color=theme.LINK_BUTTON_COLOR,
        size="sm",
        n_clicks=0,
    )
    return [f"Not asked for: {', '.join(shops)}.", link]


def build_offer_card(is_on: bool, shops: Sequence[str]) -> html.Div:
    """Build the card about filing a shop's other rows the same way.

    Args:
        is_on: Whether Review Mode may offer it.
        shops: The shops for which "Don't ask again" was pressed.

    Returns:
        The card.
    """
    return _switch_card(
        OFFER_TITLE,
        OFFER_HELP,
        OFFER_SWITCH_ID,
        is_on,
        html.Div(shops_line(shops), id=OFFER_SHOPS_ID),
        html.Div(id=OFFER_MESSAGE_ID, className=theme.SETTING_MESSAGE_CLASS),
    )


def can_show_starting_day(household: Household) -> bool:
    """Say whether the card "Who carried what" shows: with somebody to share with."""
    return can_compare_people(household)


def starting_day_note(day: datetime.date | None) -> str:
    """Say that the chart is not on Overview yet, or nothing once a day is set."""
    return NO_STARTING_DAY_NOTE if day is None else ""


def build_starting_day_card(
    day: datetime.date | None, today: datetime.date
) -> html.Div:
    """Build the card that chooses from which day on "Who carried what" counts.

    Args:
        day: The stored day, or None.
        today: Today's date; the calendar offers nothing later.

    Returns:
        The card.
    """
    box = date_box.build(STARTING_DAY_ID, day=day, last_allowed=today)
    clear = dbc.Button(
        CLEAR_LABEL, id=STARTING_DAY_CLEAR_ID, color=theme.LINK_BUTTON_COLOR
    )
    return page_heading.card(
        html.H2(CARRIED_TITLE),
        html.P(CARRIED_HELP, className=theme.MUTED_TEXT_CLASS),
        html.Div(
            [
                html.Label(STARTING_DAY_LABEL, htmlFor=STARTING_DAY_ID),
                box,
                dbc.Button("Save", id=STARTING_DAY_SAVE_ID),
                clear,
            ],
            className=theme.SETTING_ROW_CLASS,
        ),
        html.P(
            starting_day_note(day),
            id=STARTING_DAY_NOTE_ID,
            className=theme.SETTING_NOTE_CLASS,
        ),
        html.Div(id=STARTING_DAY_MESSAGE_ID, className=theme.SETTING_MESSAGE_CLASS),
    )


def shortcut_lines(keys: Mapping[str, str], is_on: bool) -> html.Div:
    """Build one line per action, with its key as a button.

    Args:
        keys: The current keys.
        is_on: Whether shortcuts are switched on. When off the keys stay visible, in
            grey, and cannot be changed.

    Returns:
        The lines. A button holds both of its texts; `shortcuts.js` shows the second
        one while it waits for a key.
    """
    cells = []
    for action in SHORTCUT_ACTIONS:
        name = key_name(keys[action.name])
        button = html.Button(
            [
                html.Span(name, className="fern-key-name"),
                html.Span(PRESS_A_KEY_LABEL, className="fern-key-ask"),
            ],
            className=theme.button_class(f"outline-{theme.OUTLINE_BUTTON_COLOR}"),
            disabled=not is_on,
            title=f"Change the key for: {action.label}",
            **{"data-shortcut-action": action.name},
        )
        cells += [html.Span(action.label), button]
    css_class = theme.SHORTCUT_LINES_CLASS
    if not is_on:
        css_class += f" {theme.SHORTCUT_LINES_OFF_CLASS}"
    return html.Div(cells, className=css_class)


def build_shortcuts_card(keys: Mapping[str, str], is_on: bool) -> html.Div:
    """Build the card about the keyboard shortcuts.

    Args:
        keys: The current keys.
        is_on: Whether they are switched on.

    Returns:
        The card.
    """
    reset = dbc.Button(
        RESET_LABEL,
        id=SHORTCUTS_RESET_ID,
        color=theme.LINK_BUTTON_COLOR,
        className="p-0",
    )
    return _switch_card(
        SHORTCUTS_TITLE,
        SHORTCUTS_HELP,
        SHORTCUTS_SWITCH_ID,
        is_on,
        html.Div(shortcut_lines(keys, is_on), id=SHORTCUTS_LINES_ID),
        reset,
        html.Div(id=PRESSED_KEY_ID, hidden=True),
        html.Div(id=SHORTCUTS_MESSAGE_ID, className=theme.SETTING_MESSAGE_CLASS),
    )


# --- The warning --------------------------------------------------------------------


def refund_warning_lines(summary: ChangeSummary) -> list[str]:
    """Write the warning for a new list of refund categories.

    Args:
        summary: What `finance.settings.preview_refunds` worked out.

    Returns:
        The lines, one of them for each currency.
    """
    amounts = [income_and_spending_line(line) for line in summary.lines]
    return [reach_text(summary), *amounts, KEPT_STAYS_TEXT]


def monthly_warning_lines(
    summary: ChangeSummary, old_name: str, new_name: str
) -> list[str]:
    """Write the warning for a new monthly default.

    Args:
        summary: What `finance.settings.preview_monthly_default` worked out.
        old_name: The default stored now.
        new_name: The chosen default.

    Returns:
        The lines, one of them for each currency.
    """
    old_label, new_label = default_label(old_name), default_label(new_name)
    amounts = []
    for line in summary.lines:
        amount = format_money(line.moved_cents, line.currency)
        amounts.append(f"{amount} moves from {old_label} to {new_label}.")
    return [reach_text(summary), *amounts, STILL_WAITING_TEXT]


def given_up_line(name: str) -> str:
    """Say that a name taken off is not in the list, so it is harder to put back."""
    return (
        f"'{name}' is not in your category list. To choose it again later, first add"
        " it on the Categories page."
    )


def build_warning(
    setting: str, choice: str | list[str], lines: Sequence[str]
) -> dbc.Alert:
    """Build the warning with its Confirm and Cancel buttons.

    Args:
        setting: Which card it belongs to.
        choice: The choice it was worked out for; Confirm saves exactly this.
        lines: The sentences to show, one per line.

    Returns:
        The yellow box.
    """
    return dbc.Alert(
        [
            *[html.P(line, className="mb-1") for line in lines],
            dbc.Input(
                id=component_id(WARNED_CHOICE_TYPE, setting),
                type="hidden",
                # JSON is a way to write a list as text, which is all a box holds.
                value=json.dumps(choice),
            ),
            html.Div(
                [
                    dbc.Button("Confirm", id=component_id(CONFIRM_TYPE, setting)),
                    window_buttons.quiet_button(
                        "Cancel", component_id(CANCEL_TYPE, setting)
                    ),
                ],
                className="d-flex gap-2 mt-3",
            ),
        ],
        color=theme.WARNING_COLOR,
    )


def warned_choice(box_text: str) -> str | list[str]:
    """Read back the choice a warning's hidden box holds."""
    return json.loads(box_text)
