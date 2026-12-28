"""What a button needs so that a key can press it.

How it fits the app: a button that has a shortcut carries the key in an HTML attribute,
`data-shortcut="Enter"`, and names it in its hover text. `app/assets/shortcuts.js`
presses the button that carries the typed key. So a key can never do more than its
button, and where there is no button the key does nothing.

A word for a beginner: an attribute that starts with `data-` means nothing to the
browser itself; it is a note for the page's own code. The Bootstrap buttons do not take
such notes, so these buttons are plain `html.Button`s with Bootstrap's class names.
"""

import sqlite3
from collections.abc import Mapping

from finance import settings, shortcuts
from finance.shortcuts import key_name

# The place in which shortcuts work, for `shortcuts.js`.
AREA = {"data-shortcut-area": "review"}


def can_use_shortcuts(is_on: bool) -> bool:
    """Say whether buttons carry a key: only while the switch on Settings is on."""
    return is_on


def button_extras(action: str, keys: Mapping[str, str], is_on: bool) -> dict[str, str]:
    """Give the attributes of one button.

    Args:
        action: The action's name, from `finance/shortcuts.py`.
        keys: The current keys.
        is_on: Whether shortcuts are switched on.

    Returns:
        The key and the hover text, or nothing when shortcuts are off.
    """
    if not can_use_shortcuts(is_on):
        return {}
    key = keys[action]
    return {"data-shortcut": key, "title": f"Shortcut: {key_name(key)}"}


def current_extras(connection: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Give the attributes for every action, as they are now.

    Args:
        connection: The callback's own connection.

    Returns:
        Action name -> attributes.
    """
    keys = shortcuts.read_keys(connection)
    is_on = settings.are_shortcuts_on(connection)
    return {action: button_extras(action, keys, is_on) for action in keys}
