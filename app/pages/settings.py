"""The Settings page, opened with the gear at the right end of the top bar.

It begins with the People card (who is in the household) and, with two or more people,
the starting day of "Who carried what" on Overview. Then come two settings about
categories: which of them turn money coming in into a refund, and which one a monthly
charge gets when nothing else decides it. Below them are two cards with an on/off
switch, which change no figure and are saved at once. Like
every page file, this only arranges pieces and holds short callbacks (functions Dash
runs when something on the page is used). The rules live in `finance/people.py`,
`finance/settings.py` and `finance/shortcuts.py`; the cards and the wording are in
`app/components/people_card.py` and `app/components/settings_view.py`.

What Save does on the two cards about categories:

1. The choice is what is stored already: "Nothing to save."
2. No past figure would move: it is saved at once.
3. Past figures would move: a warning says by how much, and waits for Confirm.

Their callbacks each serve both cards. `MATCH` in an id stands for "the card that was
used", and the callback reads which one from its Save button's id.
"""

import datetime
import json
import sqlite3
from collections.abc import Callable

import dash
import dash_bootstrap_components as dbc
from dash import MATCH, Input, Output, State, html

from app.components import page_heading, people_card, settings_view
from app.components.messages import error_alert, success_alert
from app.components.settings_view import component_id
from app.database import open_connection
from finance import (
    categories,
    db,
    people,
    same_shop,
    settings,
    shortcuts,
    typed_dates,
)

# in_top_bar=False: the page is its own main tab (so it has no side bar), but it
# gets no tab in the top bar; the gear opens it.
dash.register_page(
    __name__,
    path="/settings",
    name=settings_view.PAGE_TITLE,
    order=13,
    menu_tab="/settings",
    in_top_bar=False,
)

# A setting's choice: a list of categories (refunds) or one (monthly default).
Choice = str | list[str] | None


def layout(**_query: str) -> html.Div:
    """Build the page (Dash calls this each time the page is visited).

    Args:
        _query: Any words after `?` in the address; they are ignored.

    Returns:
        The heading and the cards.
    """
    with open_connection() as connection:
        listed = categories.category_choices(connection, include_special=False)
        stored = settings.read_settings(connection)
        is_offering = settings.is_offering_same_shop(connection)
        shops = same_shop.list_not_offered(connection)
        keys = shortcuts.read_keys(connection)
        are_shortcuts_on = settings.are_shortcuts_on(connection)
        household = people.read_household(connection)
        starting_day = settings.read_starting_day(connection)
    cards = []
    if settings_view.can_show_starting_day(household):
        today = datetime.date.today()
        cards.append(settings_view.build_starting_day_card(starting_day, today))
    return html.Div(
        [
            page_heading.heading(settings_view.PAGE_TITLE),
            people_card.build_card(household),
            *cards,
            settings_view.build_refunds_card(listed, stored.refund_categories),
            settings_view.build_monthly_default_card(listed, stored.monthly_default),
            settings_view.build_offer_card(is_offering, shops),
            settings_view.build_shortcuts_card(keys, are_shortcuts_on),
        ]
    )


# --- the card "People" ---------------------------------------------------------------

# What a change to the people draws again: the whole card, or only the problem above the
# form's buttons. After a problem the card stays, so what was typed is still there.
PEOPLE_OUTPUTS = [
    Output(people_card.CARD_ID, "children", allow_duplicate=True),
    Output(people_card.PROBLEM_ID, "children", allow_duplicate=True),
]


def _people_parts(
    connection: sqlite3.Connection,
    opened: str | None = None,
    message: object = None,
    typed_name: str | None = None,
) -> list:
    """Read the people and draw the card.

    Args:
        connection: The callback's open connection.
        opened: Whose form is open: a person's id, `people_card.NOBODY` for somebody
            new, or None for no form.
        message: What to say about the last change, or None.
        typed_name: A name that was typed and not saved yet, or None.

    Returns:
        The card's parts. The form is left out for somebody who is gone.
    """
    household = people.read_household(connection)
    form = None
    if opened == people_card.NOBODY:
        form = people_card.add_form(household)
    elif opened in household.person_ids:
        found = people.read_belongings(connection, opened)
        form = people_card.edit_form(household, opened, found, typed_name)
    return people_card.card_parts(household, form, opened, message)


def _change_people(change: Callable[[sqlite3.Connection], list]) -> tuple:
    """Make one change to the people from the open form.

    Args:
        change: Stores the change and gives the card's new parts.

    Returns:
        The card and no problem, or the card as it is and the problem.
    """
    try:
        with open_connection() as connection:
            return change(connection), None
    except people.PeopleError as refusal:
        return dash.no_update, error_alert(str(refusal))
    except sqlite3.OperationalError as error:
        return dash.no_update, _database_problem(error)


@dash.callback(
    Output(people_card.CARD_ID, "children"),
    Input(
        {"type": people_card.PRESS_TYPE, "action": dash.ALL, "person": dash.ALL},
        "n_clicks",
    ),
    prevent_initial_call=True,
)
def press_people_button(_clicks: list[int | None]) -> list:
    """Open or close the form, or move somebody up or down.

    Args:
        _clicks: The click counts of all these buttons; `ctx` says which one it was.

    Returns:
        The card's parts.
    """
    # Dash also calls this when a button was only just drawn, with no click yet.
    if not dash.ctx.triggered or not dash.ctx.triggered[0]["value"]:
        return dash.no_update
    action = dash.ctx.triggered_id["action"]
    person_id = dash.ctx.triggered_id["person"]
    steps = {people_card.UP: -1, people_card.DOWN: 1}
    message = None
    with open_connection() as connection:
        try:
            if action in steps:
                people.move_person(connection, person_id, steps[action])
        except people.PeopleError as refusal:
            message = error_alert(str(refusal))
        except sqlite3.OperationalError as error:
            message = _database_problem(error)
        opened = person_id if action == people_card.OPEN else None
        return _people_parts(connection, opened, message)


@dash.callback(
    Output(people_card.NOTE_ID, "children"),
    Input(people_card.COLOR_ID, "value"),
    State(people_card.PERSON_ID, "value"),
    prevent_initial_call=True,
)
def show_color_note(color_family: str | None, person_id: str | None) -> str:
    """Say before saving who gets another color.

    Args:
        color_family: The chosen color, or None.
        person_id: Whom the form is about; empty for somebody new.

    Returns:
        The sentence, or "" when nobody else changes.
    """
    if not color_family:
        return ""
    with open_connection() as connection:
        household = people.read_household(connection)
    move = people.color_after(household, person_id or None, color_family)
    return people_card.color_note(household, move)


def _add_person(
    connection: sqlite3.Connection, name: str, color_family: str | None
) -> list:
    """Store somebody new, and say what still belongs to the others."""
    before = people.read_household(connection)
    added = people.add_person(connection, name, color_family)
    after = people.read_household(connection)
    new_name = after.name_of(added.person_id)
    sentences = [
        f"{new_name} was added.",
        people_card.color_message(after, added.color_move),
    ]
    # One person alone shares nothing.
    if people.can_compare_people(before):
        shared = people.read_shared_by(connection, before.person_ids)
        names = after.names_of(before.person_ids)
        sentences.append(people_card.still_shared_text(names, new_name, shared))
    text = " ".join(one for one in sentences if one)
    return _people_parts(connection, message=success_alert(text))


def _save_person(
    connection: sqlite3.Connection, person_id: str, name: str, color: str | None
) -> list:
    """Store the name and color of somebody who is there."""
    move = people.save_person(connection, person_id, name, color)
    moved = people_card.color_message(people.read_household(connection), move)
    text = f"{settings_view.SAVED_MESSAGE} {moved}".strip()
    return _people_parts(connection, message=success_alert(text))


@dash.callback(
    *PEOPLE_OUTPUTS,
    Input(people_card.SAVE_ID, "n_clicks"),
    Input(people_card.NAME_ID, "n_submit"),
    State(people_card.PERSON_ID, "value"),
    State(people_card.NAME_ID, "value"),
    State(people_card.COLOR_ID, "value"),
    State(people_card.COLOR_BEFORE_ID, "value"),
    prevent_initial_call=True,
)
def save_person(
    clicks: int | None,
    enters: int | None,
    person_id: str | None,
    name: str | None,
    color_family: str | None,
    color_before: str | None,
) -> tuple:
    """Save the form, for somebody new or somebody who is there.

    Args:
        clicks: Save's click count; empty when the form was only just drawn.
        enters: How often Enter was pressed in the name box.
        person_id: Whom the form is about; empty for somebody new.
        name: The name box.
        color_family: The chosen color, or None.
        color_before: The color that was chosen when the form was opened.

    Returns:
        The card with a message, or the problem.
    """
    if not (clicks or enters):
        return dash.no_update, dash.no_update
    if not person_id:
        return _change_people(
            lambda connection: _add_person(connection, name or "", color_family)
        )
    # A color nobody touched is not sent. So a name can be saved without undoing what
    # another window did to the colors meanwhile, or the mark "moved out".
    new_color = None if color_family == color_before else color_family
    return _change_people(
        lambda connection: _save_person(connection, person_id, name or "", new_color)
    )


@dash.callback(
    *PEOPLE_OUTPUTS,
    Input(people_card.MOVED_OUT_ID, "n_clicks"),
    State(people_card.PERSON_ID, "value"),
    State(people_card.NAME_ID, "value"),
    prevent_initial_call=True,
)
def mark_moved_out(
    clicks: int | None, person_id: str | None, typed_name: str | None
) -> tuple:
    """Mark somebody as moved out. The form stays open, with the typed name.

    Args:
        clicks: The button's click count.
        person_id: Whom the form is about.
        typed_name: The name box. It is not saved by this.

    Returns:
        The card, or the problem.
    """
    if not clicks:
        return dash.no_update, dash.no_update

    def change(connection: sqlite3.Connection) -> list:
        """Store the mark and draw the card with the same form."""
        people.mark_moved_out(connection, person_id)
        return _people_parts(connection, person_id, typed_name=typed_name or "")

    return _change_people(change)


@dash.callback(
    Output(people_card.QUESTION_ID, "children"),
    Input({"type": people_card.ASK_TYPE, "is_asking": dash.ALL}, "n_clicks"),
    State(people_card.PERSON_ID, "value"),
    prevent_initial_call=True,
)
def ask_before_removing(_clicks: list[int | None], person_id: str | None) -> object:
    """Show the question after "Remove", and take it away after "Keep".

    Args:
        _clicks: The click counts of both; `ctx` says which one it was.
        person_id: Whom the form is about.

    Returns:
        The question, or None.
    """
    if not dash.ctx.triggered or not dash.ctx.triggered[0]["value"]:
        return dash.no_update
    if not dash.ctx.triggered_id["is_asking"]:
        return None
    with open_connection() as connection:
        household = people.read_household(connection)
    return people_card.remove_question(household.name_of(person_id))


@dash.callback(
    *PEOPLE_OUTPUTS,
    Input(people_card.REMOVE_ID, "n_clicks"),
    State(people_card.PERSON_ID, "value"),
    prevent_initial_call=True,
)
def remove_person(clicks: int | None, person_id: str | None) -> tuple:
    """Remove somebody after the question.

    Args:
        clicks: The click count of "Yes, remove".
        person_id: Whom the form is about.

    Returns:
        The card with a message, or why it was refused.
    """
    if not clicks:
        return dash.no_update, dash.no_update

    def change(connection: sqlite3.Connection) -> list:
        """Remove them and draw the card without a form."""
        name = people.read_household(connection).name_of(person_id)
        costs_changed = people.remove_person(connection, person_id)
        message = success_alert(people_card.removed_message(name, costs_changed))
        return _people_parts(connection, message=message)

    return _change_people(change)


# --- the card "Who carried what" ----------------------------------------------------


@dash.callback(
    Output(settings_view.STARTING_DAY_MESSAGE_ID, "children"),
    Output(settings_view.STARTING_DAY_NOTE_ID, "children"),
    Input(settings_view.STARTING_DAY_SAVE_ID, "n_clicks"),
    Input(settings_view.STARTING_DAY_ID, "n_submit"),
    State(settings_view.STARTING_DAY_ID, "value"),
    prevent_initial_call=True,
)
def save_starting_day(
    clicks: int | None, enters: int | None, text: str | None
) -> tuple[object, object]:
    """Store the day in the box.

    Args:
        clicks: Save's click count.
        enters: How often Enter was pressed in the box.
        text: What the box shows.

    Returns:
        A message, and the sentence under the box.
    """
    if not (clicks or enters):
        return dash.no_update, dash.no_update
    try:
        day = typed_dates.read_typed_date(text)
        # An emptied box is no way to clear the day: "Clear" says what it does.
        if day is None:
            return error_alert(settings_view.NO_DAY_MESSAGE), dash.no_update
        with open_connection() as connection:
            settings.set_starting_day(connection, day, datetime.date.today())
    except (settings.SettingsError, typed_dates.TypedDateError) as refusal:
        return error_alert(str(refusal)), dash.no_update
    except sqlite3.OperationalError as error:
        return _database_problem(error), dash.no_update
    message = success_alert(settings_view.SAVED_MESSAGE)
    return message, settings_view.starting_day_note(day)


@dash.callback(
    Output(settings_view.STARTING_DAY_MESSAGE_ID, "children", allow_duplicate=True),
    Output(settings_view.STARTING_DAY_NOTE_ID, "children", allow_duplicate=True),
    Output(settings_view.STARTING_DAY_ID, "value"),
    Input(settings_view.STARTING_DAY_CLEAR_ID, "n_clicks"),
    prevent_initial_call=True,
)
def clear_starting_day(clicks: int | None) -> tuple[object, object, object]:
    """Take the day away, so that the chart leaves Overview.

    Args:
        clicks: The button's click count.

    Returns:
        A message, the sentence under the box, and an empty box.
    """
    if not clicks:
        return dash.no_update, dash.no_update, dash.no_update
    try:
        with open_connection() as connection:
            settings.set_starting_day(connection, None, datetime.date.today())
    except sqlite3.OperationalError as error:
        return _database_problem(error), dash.no_update, dash.no_update
    message = success_alert(settings_view.CLEARED_MESSAGE)
    return message, settings_view.starting_day_note(None), ""


# --- the two cards about categories -------------------------------------------------


def _stored_choice(connection: sqlite3.Connection, setting: str) -> Choice:
    """Read one setting in the form its card uses."""
    stored = settings.read_settings(connection)
    if setting == settings_view.REFUNDS:
        return list(stored.refund_categories)
    return stored.monthly_default


def _store(connection: sqlite3.Connection, setting: str, choice: Choice) -> None:
    """Save one setting."""
    if setting == settings_view.REFUNDS:
        settings.set_refund_categories(connection, choice)
    else:
        settings.set_monthly_default(connection, choice)


def _warning_lines(
    connection: sqlite3.Connection, setting: str, choice: Choice, stored: Choice
) -> list[str]:
    """Work out what a change would do to past figures, in words.

    Returns:
        The warning's lines, or an empty list when no past figure would move.
    """
    if setting == settings_view.REFUNDS:
        summary = settings.preview_refunds(connection, choice)
    else:
        summary = settings.preview_monthly_default(connection, choice)

    if summary.transaction_count == 0:
        return []
    if setting == settings_view.REFUNDS:
        lines = settings_view.refund_warning_lines(summary)
        old_names, new_names = stored, choice
    else:
        lines = settings_view.monthly_warning_lines(summary, stored, choice)
        old_names, new_names = [stored], [choice]
    given_up = settings.unlisted_names_given_up(connection, old_names, new_names)
    return lines + [settings_view.given_up_line(name) for name in given_up]


def _database_problem(error: sqlite3.OperationalError) -> dbc.Alert:
    """Tell a busy database (try again) from one that cannot be used at all."""
    if db.is_busy_error(error):
        return error_alert(settings_view.BUSY_MESSAGE)
    return error_alert(settings_view.FAILED_MESSAGE)


@dash.callback(
    Output(component_id(settings_view.MESSAGE_TYPE, MATCH), "children"),
    Input(component_id(settings_view.SAVE_TYPE, MATCH), "n_clicks"),
    State(component_id(settings_view.CHOICE_TYPE, MATCH), "value"),
    State(component_id(settings_view.SAVE_TYPE, MATCH), "id"),
    prevent_initial_call=True,
)
def save_choice(n_clicks: int | None, choice: Choice, button_id: dict) -> object:
    """Save a card's choice, or warn first when past figures would move.

    Args:
        n_clicks: How many times Save was clicked.
        choice: What the card's box holds.
        button_id: The Save button's id, which names the setting.

    Returns:
        What to show under the choice: a message or the warning.
    """
    if not n_clicks:
        return dash.no_update
    setting = button_id["setting"]
    # An emptied list can arrive as None.
    if setting == settings_view.REFUNDS:
        choice = sorted(choice or [], key=str.lower)

    try:
        with open_connection() as connection:
            stored = _stored_choice(connection, setting)
            if choice == stored:
                return success_alert(settings_view.NOTHING_TO_SAVE_MESSAGE)
            lines = _warning_lines(connection, setting, choice, stored)
            if lines:
                return settings_view.build_warning(setting, choice, lines)
            _store(connection, setting, choice)
    except settings.SettingsError as refusal:
        return error_alert(str(refusal))
    except sqlite3.OperationalError as error:
        return _database_problem(error)
    return success_alert(settings_view.SAVED_MESSAGE)


@dash.callback(
    Output(
        component_id(settings_view.MESSAGE_TYPE, MATCH),
        "children",
        allow_duplicate=True,
    ),
    Input(component_id(settings_view.CONFIRM_TYPE, MATCH), "n_clicks"),
    State(component_id(settings_view.WARNED_CHOICE_TYPE, MATCH), "value"),
    State(component_id(settings_view.CONFIRM_TYPE, MATCH), "id"),
    prevent_initial_call=True,
)
def confirm_choice(n_clicks: int | None, box_text: str, button_id: dict) -> object:
    """Save the choice the warning was about.

    Args:
        n_clicks: How many times Confirm was clicked; empty when the warning was
            only just drawn, and then nothing happens.
        box_text: The warning's hidden box, holding the choice.
        button_id: The Confirm button's id, which names the setting.

    Returns:
        A message in place of the warning.
    """
    if not n_clicks:
        return dash.no_update
    try:
        with open_connection() as connection:
            choice = settings_view.warned_choice(box_text)
            _store(connection, button_id["setting"], choice)
    except settings.SettingsError as refusal:
        return error_alert(str(refusal))
    except sqlite3.OperationalError as error:
        return _database_problem(error)
    return success_alert(settings_view.SAVED_MESSAGE)


@dash.callback(
    Output(
        component_id(settings_view.MESSAGE_TYPE, MATCH),
        "children",
        allow_duplicate=True,
    ),
    Output(component_id(settings_view.CHOICE_TYPE, MATCH), "value"),
    Input(component_id(settings_view.CANCEL_TYPE, MATCH), "n_clicks"),
    State(component_id(settings_view.CANCEL_TYPE, MATCH), "id"),
    prevent_initial_call=True,
)
def cancel_choice(n_clicks: int | None, button_id: dict) -> tuple[object, object]:
    """Take the warning away and show the stored choice again.

    Args:
        n_clicks: How many times Cancel was clicked; empty when the warning was
            only just drawn.
        button_id: The Cancel button's id, which names the setting.

    Returns:
        Nothing in place of the warning, and the stored choice.
    """
    if not n_clicks:
        return dash.no_update, dash.no_update
    with open_connection() as connection:
        return None, _stored_choice(connection, button_id["setting"])


@dash.callback(
    Output(
        component_id(settings_view.MESSAGE_TYPE, MATCH),
        "children",
        allow_duplicate=True,
    ),
    Input(component_id(settings_view.CHOICE_TYPE, MATCH), "value"),
    prevent_initial_call=True,
)
def clear_message(_choice: Choice) -> None:
    """Take an old message or warning away when the choice changes.

    Args:
        _choice: The new choice (only used as the trigger).

    Returns:
        Nothing to show.
    """
    return None


# --- the card "Offer to file the rest the same way" --------------------------------


@dash.callback(
    Output(settings_view.OFFER_MESSAGE_ID, "children"),
    Input(settings_view.OFFER_SWITCH_ID, "value"),
    prevent_initial_call=True,
)
def turn_offer(is_on: bool) -> object:
    """Turn the offer in Review Mode on or off.

    Args:
        is_on: The switch's new position.

    Returns:
        A message.
    """
    try:
        with open_connection() as connection:
            settings.set_offering_same_shop(connection, bool(is_on))
    except sqlite3.OperationalError as error:
        return _database_problem(error)
    return success_alert(settings_view.SAVED_MESSAGE)


@dash.callback(
    Output(settings_view.OFFER_SHOPS_ID, "children"),
    Output(settings_view.OFFER_MESSAGE_ID, "children", allow_duplicate=True),
    Input({**settings_view.ASK_AGAIN_ID, "index": dash.ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def ask_again(clicks: list[int]) -> tuple:
    """Take back every "Don't ask again".

    Args:
        clicks: The link's click count; the link is there only while there are such
            shops, so the list may be empty.

    Returns:
        The line about the shops (now gone) and a message.
    """
    if not any(clicks):
        return dash.no_update, dash.no_update
    try:
        with open_connection() as connection:
            shops = same_shop.list_not_offered(connection)
            same_shop.offer_again(connection, shops)
    except sqlite3.OperationalError as error:
        return dash.no_update, _database_problem(error)
    return [], success_alert(settings_view.SAVED_MESSAGE)


# --- the card "Keyboard shortcuts" ---------------------------------------------------

# What each of the three callbacks below changes: the lines with the keys, and the
# message under them.
SHORTCUT_OUTPUTS = [
    Output(settings_view.SHORTCUTS_LINES_ID, "children", allow_duplicate=True),
    Output(settings_view.SHORTCUTS_MESSAGE_ID, "children", allow_duplicate=True),
]


def _shortcut_lines(connection: sqlite3.Connection) -> html.Div:
    """Draw the lines with the keys as they are stored now."""
    keys = shortcuts.read_keys(connection)
    return settings_view.shortcut_lines(keys, settings.are_shortcuts_on(connection))


@dash.callback(
    *SHORTCUT_OUTPUTS,
    Input(settings_view.SHORTCUTS_SWITCH_ID, "value"),
    prevent_initial_call=True,
)
def turn_shortcuts(is_on: bool) -> tuple:
    """Turn all shortcuts on or off. The chosen keys are kept.

    Args:
        is_on: The switch's new position.

    Returns:
        The lines, grey when off, and a message.
    """
    try:
        with open_connection() as connection:
            settings.set_shortcuts_on(connection, bool(is_on))
            lines = _shortcut_lines(connection)
    except sqlite3.OperationalError as error:
        return dash.no_update, _database_problem(error)
    return lines, success_alert(settings_view.SAVED_MESSAGE)


@dash.callback(
    *SHORTCUT_OUTPUTS,
    Input(settings_view.PRESSED_KEY_ID, "children"),
    prevent_initial_call=True,
)
def change_key(pressed: str | None) -> tuple:
    """Give an action the key that was pressed.

    Args:
        pressed: What `shortcuts.js` wrote: the action, the key, and whether Cmd, Ctrl
            or Alt was held, as JSON text.

    Returns:
        The lines and a message; a refused key changes nothing.
    """
    if not pressed:
        return dash.no_update, dash.no_update
    answer = json.loads(pressed)
    try:
        with open_connection() as connection:
            shortcuts.change_key(
                connection, answer["action"], answer["key"], answer["with_modifier"]
            )
            lines = _shortcut_lines(connection)
    except shortcuts.ShortcutError as refusal:
        return dash.no_update, error_alert(str(refusal))
    except sqlite3.OperationalError as error:
        return dash.no_update, _database_problem(error)
    return lines, success_alert(settings_view.SAVED_MESSAGE)


@dash.callback(
    *SHORTCUT_OUTPUTS,
    Input(settings_view.SHORTCUTS_RESET_ID, "n_clicks"),
    prevent_initial_call=True,
)
def reset_keys(clicks: int | None) -> tuple:
    """Give every action its usual key again. The switch stays as it is.

    Args:
        clicks: The link's click count.

    Returns:
        The lines and a message.
    """
    if not clicks:
        return dash.no_update, dash.no_update
    try:
        with open_connection() as connection:
            shortcuts.reset_keys(connection)
            lines = _shortcut_lines(connection)
    except sqlite3.OperationalError as error:
        return dash.no_update, _database_problem(error)
    return lines, success_alert(settings_view.RESET_MESSAGE)
