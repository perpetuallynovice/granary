"""The keyboard shortcuts: which actions have one, and which key each has now.

How it fits the app: Review Mode can be used from the keyboard. This file holds the one
list of actions with their usual keys, and stores the keys that the user changed on the
Settings page. A later page gets a shortcut by adding a line to `SHORTCUT_ACTIONS`; no
migration is needed. Pressing the button is the browser's part (`shortcuts.js`).

A key is stored as what it types ("u", "?", "ß") or as its name ("Enter",
"ArrowRight"), the way browsers name keys. It is never a place on the keyboard: the
place that types "y" in English types "z" in German. Capitals do not matter, so a key
that types one character is kept as the small letter.
"""

import sqlite3
from dataclasses import dataclass

from finance import db

ACCEPT = "review_accept"
DELAY = "review_delay"
UNDO = "review_undo"

LONGEST_KEY = 20
# Tab and Esc are how people move around and close things without a mouse.
KEYS_FOR_MOVING_AROUND = ("Tab", "Escape")
# Keys that type nothing: those held with another key, the locks, and what browsers
# answer for an accent key ("Dead") or a key they do not know.
KEYS_THAT_TYPE_NOTHING = (
    *("Shift", "Control", "Alt", "Meta", "AltGraph", "Fn"),
    *("CapsLock", "NumLock", "ScrollLock", "FnLock"),
    *("Dead", "Unidentified", "Process"),
)

MOVING_AROUND_MESSAGE = "Tab and Esc are needed for moving around. Choose another key."
WITH_MODIFIER_MESSAGE = "Choose a key without Cmd, Ctrl or Alt."
UNUSABLE_MESSAGE = "This key cannot be used. Choose another one."


class ShortcutError(ValueError):
    """A key was refused and nothing was stored. The message is for the screen."""


@dataclass(frozen=True)
class ShortcutAction:
    """Something that can be done with a key.

    Attributes:
        name: How it is stored; never change it once it is in use.
        label: How the Settings page names it.
        usual_key: Its key until the user chooses another.
    """

    name: str
    label: str
    usual_key: str


# The one list. The usual keys must all differ (a test checks it).
SHORTCUT_ACTIONS = (
    ShortcutAction(ACCEPT, "Accept the suggestion", "Enter"),
    ShortcutAction(DELAY, "Delay", "ArrowRight"),
    ShortcutAction(UNDO, "Take back the last choice", "u"),
)


def read_keys(connection: sqlite3.Connection) -> dict[str, str]:
    """Read which key each action has now.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        Action name -> key, in the order of the list.
    """
    rows = connection.execute("SELECT action, key FROM shortcut_keys")
    changed = {row["action"]: row["key"] for row in rows}
    return {
        action.name: changed.get(action.name, action.usual_key)
        for action in SHORTCUT_ACTIONS
    }


def _clean_key(key: str, with_modifier: bool) -> str:
    """Refuse a key that cannot be a shortcut, and write the others in one way.

    Args:
        key: What the browser says was pressed.
        with_modifier: True when Cmd, Ctrl or Alt was held.

    Returns:
        The key as it is stored.

    Raises:
        ShortcutError: If it cannot be used.
    """
    if key in KEYS_FOR_MOVING_AROUND:
        raise ShortcutError(MOVING_AROUND_MESSAGE)
    if with_modifier:
        raise ShortcutError(WITH_MODIFIER_MESSAGE)
    if not key or len(key) > LONGEST_KEY or key in KEYS_THAT_TYPE_NOTHING:
        raise ShortcutError(UNUSABLE_MESSAGE)
    # `lower`, not `casefold`, which would turn "ß" into "ss".
    return key.lower() if len(key) == 1 else key


def change_key(
    connection: sqlite3.Connection, action: str, key: str, with_modifier: bool = False
) -> None:
    """Give an action another key.

    Args:
        connection: An open connection from `db.connect()`.
        action: The action's name.
        key: What the browser says was pressed.
        with_modifier: True when Cmd, Ctrl or Alt was held.

    Raises:
        ShortcutError: If the key cannot be used or another action has it. Nothing is
            stored.
        KeyError: If there is no such action.
    """
    actions = {one.name: one for one in SHORTCUT_ACTIONS}
    wanted = actions[action]
    clean = _clean_key(key, with_modifier)
    with db.write_transaction(connection):
        # Asked inside the transaction, so two windows cannot take one key at the same
        # moment. The table alone could not tell: usual keys are not stored in it.
        for name, current in read_keys(connection).items():
            if name != action and current == clean:
                raise ShortcutError(
                    f"{key_name(clean)} is already used for: {actions[name].label}."
                )
        connection.execute("DELETE FROM shortcut_keys WHERE action = ?", (action,))
        if clean != wanted.usual_key:
            connection.execute(
                "INSERT INTO shortcut_keys (action, key) VALUES (?, ?)", (action, clean)
            )


def reset_keys(connection: sqlite3.Connection) -> None:
    """Give every action its usual key again. The switch for all is left alone.

    Args:
        connection: An open connection from `db.connect()`.
    """
    with db.write_transaction(connection):
        connection.execute("DELETE FROM shortcut_keys")


# How a person reads the keys whose browser name is not what is printed on them.
_KEY_NAMES = {
    "ArrowRight": "→",
    "ArrowLeft": "←",
    "ArrowUp": "↑",
    "ArrowDown": "↓",
    " ": "Space",
}


def key_name(key: str) -> str:
    """Write a key the way a person reads it.

    Args:
        key: The stored key.

    Returns:
        For example `→`, `Space`, `U` or `Enter`.
    """
    if key in _KEY_NAMES:
        return _KEY_NAMES[key]
    capital = key.upper()
    # The capital of "ß" is two letters; then the small letter is clearer.
    return capital if len(key) == 1 and len(capital) == 1 else key
