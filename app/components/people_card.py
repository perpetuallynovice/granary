"""The People card on Settings: who is in the household, and the form to change it.

How it fits the app: `finance/people.py` holds the rules and does every change. This
file only builds what is seen: a line per person, the form that opens in the card, and
every sentence. The callbacks are in `app/pages/settings.py`.

One form is open at a time, for somebody new or for one person. The form carries the
person's id in a hidden box, so a button always acts on whom the form shows.

Some buttons exist once per person. Their ids are dictionaries ("pattern-matching ids"),
so one callback can hear all of them and is told which one was pressed.
"""

import dataclasses

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import color_choice, page_heading, window_buttons
from app.components.messages import count_text
from finance import people
from finance.people import Belongings, ColorMove, Household, Person

CARD_ID = "people-card"

# The buttons of the list, and Cancel.
PRESS_TYPE = "people-press"
OPEN = "open"
CLOSE = "close"
UP = "up"
DOWN = "down"
# Stands for "somebody new" where a person's id would be. No person has an empty id.
NOBODY = ""

NAME_ID = "people-name"
COLOR_ID = "people-color"
# Hidden: whom the form is about, and the color they had when it was opened.
PERSON_ID = "people-person"
COLOR_BEFORE_ID = "people-color-before"
NOTE_ID = "people-color-note"
PROBLEM_ID = "people-problem"
SAVE_ID = "people-save"
MOVED_OUT_ID = "people-moved-out"
# "Remove Ana" opens the question, "Keep" closes it again.
ASK_TYPE = "people-ask"
QUESTION_ID = "people-question"
REMOVE_ID = "people-remove"

TITLE = "People"
HELP = (
    "Who is in the household. Changing a name, the order or a color changes no amount."
)
HELP_ALONE = (
    "Your name and color. Add a person to see who earned and paid what; until then the"
    " app leaves those parts out."
)
MOVED_OUT_WORD = "moved out"


# --- Sentences -------------------------------------------------------------------


def belongings_text(found: Belongings) -> str:
    """Write counts as one phrase, such as "2 accounts and 1 stay".

    Args:
        found: The counts, at least one of them above zero.

    Returns:
        The phrase. What there is none of is left out.
    """
    counted = [
        (found.accounts, "account", "accounts"),
        (found.stays, "stay", "stays"),
        (found.flights, "flight", "flights"),
        (found.corrections, "transaction", "transactions"),
        (found.marks, "amount of brokerage money", "amounts of brokerage money"),
        (found.estimates, "estimate", "estimates"),
    ]
    return people.join_names(
        [count_text(count, one, many) for count, one, many in counted if count]
    )


def _belong(found: Belongings) -> str:
    """Give the verb that fits the counts: "1 stay belongs", "2 stays belong"."""
    total = sum(dataclasses.astuple(found))
    return "belongs" if total == 1 else "belong"


def _color_name(color_family: str) -> str:
    """Write a color's name inside a sentence."""
    return theme.FAMILY_LABELS[color_family].lower()


def color_note(household: Household, move: ColorMove | None) -> str:
    """Say before saving who gets another color.

    Args:
        household: The people.
        move: From `people.color_after`.

    Returns:
        Such as "Ben gets indigo instead.", or "" when nobody does.
    """
    if move is None:
        return ""
    name = household.name_of(move.person_id)
    return f"{name} gets {_color_name(move.color_family)} instead."


def color_message(household: Household, move: ColorMove | None) -> str:
    """Say after saving who really got another color, or ""."""
    if move is None:
        return ""
    name = household.name_of(move.person_id)
    return f"{name} now has {_color_name(move.color_family)}."


def starting_name_note(household: Household) -> str:
    """Say in the form for somebody new that the first person has no name yet, or "".

    From two people on the app writes names beside amounts, and "Me" says nothing there.
    """
    if not people.has_starting_name(household):
        return ""
    name = people.STARTING_NAME
    return f"You are still called “{name}” here. Edit gives you your own name."


def still_shared_text(names: str, new_name: str, shared: Belongings) -> str:
    """Say after adding somebody what still belongs to those who were there before.

    Args:
        names: Their names, as one phrase.
        new_name: Who was added.
        shared: What they share, from `people.read_shared_by`.

    Returns:
        The sentences, or "" when they share nothing.
    """
    if not shared:
        return ""
    text = f"{belongings_text(shared)} still {_belong(shared)} to {names}."
    if shared.accounts:
        text += f" If {new_name} owns an account too, change it on Accounts."
    return text


def not_removable_text(name: str, found: Belongings) -> str:
    """Say why somebody cannot be removed."""
    return (
        f"{belongings_text(found)} {_belong(found)} to {name}, alone or with others,"
        f" so {name} cannot be removed."
    )


def removed_message(name: str, costs_changed: int) -> str:
    """Say after removing somebody what became of the costs for everybody.

    Args:
        name: Who was removed.
        costs_changed: From `people.remove_person`.

    Returns:
        One sentence, or two when there were such costs.
    """
    if not costs_changed:
        return f"{name} was removed."
    costs = count_text(costs_changed, "cost", "costs")
    verb = "is" if costs_changed == 1 else "are"
    return f"{name} was removed. {costs} for everybody {verb} now for the others."


# --- The list --------------------------------------------------------------------


def press_id(action: str, person_id: str = NOBODY) -> dict:
    """Write the id of a button of the list.

    Args:
        action: `OPEN`, `CLOSE`, `UP` or `DOWN`.
        person_id: Whom it is about.

    Returns:
        The pattern-matching id.
    """
    return {"type": PRESS_TYPE, "action": action, "person": person_id}


def _person_line(household: Household, person: Person) -> html.Div:
    """Build one person's line: the dot, the name, and Up, Down and Edit.

    One person alone has no order, so no Up and Down.
    """
    name = [person.name]
    if household.has_moved_out(person.person_id):
        name.append(html.Span(MOVED_OUT_WORD))
    first, last = household.person_ids[0], household.person_ids[-1]
    buttons = [
        # The title says whose button it is, for the mouse and for a screen reader.
        window_buttons.quiet_button(
            label,
            press_id(action, person.person_id),
            disabled=is_off,
            title=f"{label}: {person.name}",
        )
        for label, action, is_off in (
            ("Up", UP, person.person_id == first),
            ("Down", DOWN, person.person_id == last),
            ("Edit", OPEN, False),
        )
        if action == OPEN or people.can_compare_people(household)
    ]
    return html.Div(
        [
            html.Span(className=theme.OWNER_DOT_CLASSES[person.color_family]),
            html.Div(name, className=theme.PERSON_NAME_CLASS),
            html.Div(buttons, className=theme.PERSON_BUTTONS_CLASS),
        ],
        className=theme.PERSON_LINE_CLASS,
    )


def card_parts(
    household: Household,
    form: html.Div | None = None,
    opened: str | None = None,
    message: object = None,
) -> list:
    """Build everything in the card.

    Args:
        household: The people.
        form: The open form, or None.
        opened: Whom the form is about: a person's id, or `NOBODY` for somebody new. The
            form stands under that person's line, and at the end for somebody new.
        message: What to say about the last change, or None.

    Returns:
        The heading, the lines, the form or the button that opens one, and the message.
    """
    text = HELP if people.can_compare_people(household) else HELP_ALONE
    parts = [html.H2(TITLE), html.P(text, className=theme.MUTED_TEXT_CLASS)]
    for person in household.people:
        parts.append(_person_line(household, person))
        if form is not None and person.person_id == opened:
            parts.append(form)
    if form is not None and opened == NOBODY:
        parts.append(form)
    else:
        parts.append(dbc.Button("Add a person", id=press_id(OPEN), className="mt-3"))
    parts.append(html.Div(message, className=theme.SETTING_MESSAGE_CLASS))
    return parts


def build_card(household: Household) -> html.Div:
    """Build the card as it is when the page opens."""
    return page_heading.card(html.Div(card_parts(household), id=CARD_ID))


# --- The form --------------------------------------------------------------------


def color_options(household: Household) -> list[color_choice.ColorOption]:
    """List the colors for people, each with the names of those who have it."""
    options = []
    for family in people.COLOR_FAMILIES:
        users = [one.name for one in household.people if one.color_family == family]
        options.append(
            color_choice.ColorOption(
                value=family,
                name=theme.FAMILY_LABELS[family],
                color=theme.COLOR_FAMILIES[family].main,
                used_by=", ".join(users),
            )
        )
    return options


def _form(
    household: Household,
    person_id: str,
    title: str,
    name: str,
    color_family: str | None,
    *below: object,
) -> html.Div:
    """Build the form's boxes, its buttons, and what comes below them."""
    save = dbc.Button("Save", id=SAVE_ID)
    cancel = window_buttons.quiet_button("Cancel", press_id(CLOSE))
    name_box = dbc.Input(id=NAME_ID, value=name, autofocus=True, autocomplete="off")
    return html.Div(
        [
            html.H3(title),
            dbc.Input(id=PERSON_ID, type="hidden", value=person_id),
            dbc.Input(id=COLOR_BEFORE_ID, type="hidden", value=color_family),
            dbc.Label("Name", html_for=NAME_ID),
            name_box,
            color_choice.build(
                COLOR_ID, "Color", color_options(household), color_family
            ),
            html.Div(id=NOTE_ID, className=theme.COLOR_NOTE_CLASS, role="status"),
            html.Div(id=PROBLEM_ID, className="mt-3"),
            html.Div([save, cancel], className="d-flex gap-2 mt-3"),
            *below,
        ],
        className=theme.PERSON_FORM_CLASS,
    )


def add_form(household: Household) -> html.Div:
    """Build the form for somebody new, with the first free color chosen."""
    suggested = people.free_color(household)
    note = starting_name_note(household)
    below = [html.P(note, className=f"{theme.MUTED_TEXT_CLASS} mt-3")] if note else []
    return _form(household, NOBODY, "Add a person", "", suggested, *below)


def edit_form(
    household: Household,
    person_id: str,
    found: Belongings,
    typed_name: str | None = None,
) -> html.Div:
    """Build the form for somebody who is there.

    Args:
        household: The people.
        person_id: Whom it is about.
        found: What belongs to them, from `people.read_belongings`.
        typed_name: A name that was typed and not saved yet, or None.

    Returns:
        The form. For somebody who has moved out no color is chosen.
    """
    name = household.name_of(person_id)
    family = household.color_family_of(person_id)
    return _form(
        household,
        person_id,
        f"Edit {name}",
        name if typed_name is None else typed_name,
        None if household.has_moved_out(person_id) else family,
        html.Div(
            _leaving_parts(household, person_id, found),
            className=theme.PERSON_LEAVING_CLASS,
        ),
    )


def _quiet_text_button(label: str, component_id: str | dict) -> dbc.Button:
    """Build an underlined button in the quiet color."""
    return dbc.Button(
        label,
        id=component_id,
        color=theme.TEXT_BUTTON_COLOR,
        className=theme.QUIET_TEXT_BUTTON_CLASS,
    )


def _leaving_parts(household: Household, person_id: str, found: Belongings) -> list:
    """Build the lower part of the form: "Moved out", "Remove", or why not."""
    name = household.name_of(person_id)
    if not household.may_leave(person_id):
        reason = (
            f"Somebody has to be in the household, so {name} can neither be removed nor"
            " marked as moved out."
        )
        return [html.P(reason)]
    if household.has_moved_out(person_id):
        parts = [html.P(f"{name} has moved out. Choose a color to undo this.")]
    else:
        explanation = (
            f"{name} gets dark grey and goes to the end of the list, and new stays and"
            " flights start without them. Costs that arrive from now on are for the"
            " others. Nothing that exists changes."
        )
        parts = [_quiet_text_button("Moved out", MOVED_OUT_ID), html.P(explanation)]
    if found:
        return [*parts, html.P(not_removable_text(name, found))]
    remove = _quiet_text_button(f"Remove {name}", ask_id(True))
    return [*parts, remove, html.Div(id=QUESTION_ID)]


def ask_id(is_asking: bool) -> dict:
    """Write the id of "Remove Ana" (True) or of "Keep" (False)."""
    return {"type": ASK_TYPE, "is_asking": is_asking}


def remove_question(name: str) -> html.Div:
    """Ask before somebody is removed. Neither answer is a green button."""
    return html.Div(
        [
            html.P(
                f"Remove {name}? Nothing belongs to them. Costs that were for"
                " everybody are then for the others."
            ),
            window_buttons.quiet_button("Yes, remove", REMOVE_ID, className="me-2"),
            window_buttons.quiet_button("Keep", ask_id(False)),
        ],
        className=theme.PERSON_QUESTION_CLASS,
    )
