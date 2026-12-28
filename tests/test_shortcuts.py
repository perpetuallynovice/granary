"""Tests for the keyboard shortcuts' keys (`finance/shortcuts.py`).

What a key press does is tested in a real browser, in `test_app_shortcuts_browser.py`.
"""

import sqlite3
from pathlib import Path

import pytest

from finance import db, settings, shortcuts
from finance.shortcuts import ACCEPT, DELAY, UNDO, ShortcutError

USUAL = {ACCEPT: "Enter", DELAY: "ArrowRight", UNDO: "u"}


def stored(connection: sqlite3.Connection) -> dict[str, str]:
    """Helper: the table as it is."""
    rows = connection.execute("SELECT action, key FROM shortcut_keys")
    return {row["action"]: row["key"] for row in rows}


def refused(connection: sqlite3.Connection, *arguments: object) -> str:
    """Helper: a change that is refused and stores nothing; gives the message."""
    before = shortcuts.read_keys(connection)
    with pytest.raises(ShortcutError) as caught:
        shortcuts.change_key(connection, *arguments)
    assert shortcuts.read_keys(connection) == before
    return str(caught.value)


def test_every_action_has_a_name_and_its_own_usual_key() -> None:
    """Check: also for actions that are added later."""
    actions = shortcuts.SHORTCUT_ACTIONS
    for texts in (
        [action.name for action in actions],
        [action.label for action in actions],
        [action.usual_key for action in actions],
    ):
        assert all(texts) and len(set(texts)) == len(actions)


def test_the_usual_keys_are_not_stored(connection) -> None:
    """Check: only changes are in the table, and going back removes the line."""
    assert shortcuts.read_keys(connection) == USUAL
    assert stored(connection) == {}
    shortcuts.change_key(connection, UNDO, "z")
    assert stored(connection) == {UNDO: "z"}
    shortcuts.change_key(connection, UNDO, "u")
    assert stored(connection) == {}


def test_a_changed_key_outlives_a_restart(connection) -> None:
    """Check: a changed key outlives a restart."""
    shortcuts.change_key(connection, ACCEPT, "a")
    file = connection.execute("PRAGMA database_list").fetchone()["file"]
    again = db.connect(Path(file))
    assert shortcuts.read_keys(again) == {**USUAL, ACCEPT: "a"}
    again.close()


@pytest.mark.parametrize(
    ("typed", "kept"),
    [("A", "a"), ("Ä", "ä"), ("ß", "ß"), ("?", "?"), (" ", " "), ("F2", "F2")],
)
def test_capitals_do_not_matter(connection, typed: str, kept: str) -> None:
    """Check: one character is kept small, and "ß" stays one letter."""
    shortcuts.change_key(connection, ACCEPT, typed)
    assert shortcuts.read_keys(connection)[ACCEPT] == kept


def test_every_refusal(connection) -> None:
    """Check: the table of messages."""
    moving = "Tab and Esc are needed for moving around. Choose another key."
    for key in ("Tab", "Escape"):
        assert refused(connection, ACCEPT, key) == moving
    assert refused(connection, ACCEPT, "k", True) == (
        "Choose a key without Cmd, Ctrl or Alt."
    )
    unusable = "This key cannot be used. Choose another one."
    for key in ("", "Shift", "Meta", "CapsLock", "Dead", "Unidentified", "x" * 21):
        assert refused(connection, ACCEPT, key) == unusable
    # A capital is the same key as the small letter.
    for key in ("u", "U"):
        assert refused(connection, ACCEPT, key) == (
            "U is already used for: Take back the last choice."
        )
    assert refused(connection, UNDO, "ArrowRight") == "→ is already used for: Delay."
    with pytest.raises(KeyError):
        shortcuts.change_key(connection, "no such action", "k")


def test_a_freed_key_can_be_taken_and_two_can_be_swapped(connection) -> None:
    """Check: by way of a third key, in both directions."""
    shortcuts.change_key(connection, UNDO, "x")
    shortcuts.change_key(connection, ACCEPT, "u")
    # The usual key of Undo belongs to another action now.
    assert "Accept the suggestion" in refused(connection, UNDO, "u")
    shortcuts.change_key(connection, UNDO, "Enter")
    assert shortcuts.read_keys(connection) == {
        ACCEPT: "u",
        DELAY: "ArrowRight",
        UNDO: "Enter",
    }


def test_reset_leaves_the_switch_alone(connection) -> None:
    """Check: both ways round."""
    shortcuts.change_key(connection, DELAY, "d")
    settings.set_shortcuts_on(connection, False)
    assert shortcuts.read_keys(connection)[DELAY] == "d"
    shortcuts.reset_keys(connection)
    assert shortcuts.read_keys(connection) == USUAL
    assert not settings.are_shortcuts_on(connection)


def test_a_line_of_an_action_that_is_gone_is_ignored(connection) -> None:
    """Check: a table from another version of the app does no harm."""
    connection.execute("INSERT INTO shortcut_keys VALUES ('old_action', 'q')")
    assert shortcuts.read_keys(connection) == USUAL


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("ArrowRight", "→"),
        ("ArrowUp", "↑"),
        (" ", "Space"),
        ("u", "U"),
        ("ß", "ß"),
        ("Enter", "Enter"),
        ("?", "?"),
    ],
)
def test_how_a_key_is_shown(key: str, name: str) -> None:
    """Check: what a person reads on the button and in the hover text."""
    assert shortcuts.key_name(key) == name
