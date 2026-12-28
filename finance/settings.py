"""The settings: two about categories, and the on/off switches of the Settings page.

How it fits the app: two questions about categories have an answer the user can
choose on the Settings page, instead of a name written in the code:

- **Refund categories**: money coming into these categories is a refund, never
  income. There can be none, one or several.
- **Monthly default**: the category a monthly charge gets when no hand choice,
  rule, shop memory or Claude suggestion names one. It starts as the built-in
  `uncategorized` ("no category yet"). Such a charge still waits on the Review page.

They are stored in two small tables (`schema.sql` sets the starting value of
the monthly default). The view `v_effective_transactions` (`finance/views.sql`)
looks them up every time it is read, so a change counts for past months at once,
nothing is written onto any transaction, and changing a setting back restores every
figure exactly.

Because past figures can move, the page first asks for a *preview*: what would
change, and by how much. `finance/change_preview.py` works it out.

The *switches* (`schema.sql`) turn a convenience on or off: the offer to file a
shop's other rows the same way, and the keyboard shortcuts. They change no figure, so
they are saved at once, without a preview.

The *starting day* (`schema.sql`) is the day from which Overview adds up who carried
what. Without one, that chart does not show.
"""

import datetime
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from finance import categories, change_preview, db
from finance.change_preview import ChangeSummary

NO_DEFAULT_MESSAGE = "Choose a category for monthly charges."
BUILT_IN_DEFAULT_MESSAGE = (
    "'{name}' is built in and cannot be the category for monthly charges."
)


LATER_THAN_TODAY_MESSAGE = "The starting day cannot be later than today."

# The switches, by their names in the table `app_switches`.
OFFER_SAME_SHOP = "offer_same_shop"
KEYBOARD_SHORTCUTS = "keyboard_shortcuts"


class SettingsError(ValueError):
    """A setting was refused and nothing was stored.

    The message is written for the screen.
    """


@dataclass(frozen=True)
class Settings:
    """Both settings as they are stored now.

    Attributes:
        refund_categories: The categories whose money in is a refund, sorted.
        monthly_default: The category of a monthly charge nothing else decides.
    """

    refund_categories: tuple[str, ...]
    monthly_default: str


def read_settings(connection: sqlite3.Connection) -> Settings:
    """Read both settings.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The stored settings. A name in them may be missing from the category
        list (in a new database whose list is not loaded yet).
    """
    names = connection.execute(
        "SELECT name FROM refund_categories ORDER BY lower(name)"
    ).fetchall()
    default = connection.execute(
        "SELECT value FROM app_settings WHERE key = 'monthly_default_category'"
    ).fetchone()
    return Settings(tuple(row["name"] for row in names), default["value"])


# --- Checking and storing a choice (always inside a database transaction) --------


def _store_refund_categories(
    connection: sqlite3.Connection, names: Sequence[str]
) -> None:
    """Check a new list of refund categories and put it in place of the old one.

    Args:
        connection: A connection with an open transaction.
        names: The chosen categories; an empty list is allowed.

    Raises:
        SettingsError: If a name is neither in the category list nor in the
            stored setting already. The caller's transaction then undoes all.
    """
    stored = read_settings(connection).refund_categories
    for name in names:
        # A stored name may be kept although it is not listed (yet).
        if name not in stored and not categories.is_listed(connection, name):
            raise SettingsError(categories.unlisted_message(name))

    connection.execute("DELETE FROM refund_categories")
    # `set` drops a name that was given twice.
    for name in sorted(set(names)):
        connection.execute("INSERT INTO refund_categories (name) VALUES (?)", (name,))


def _store_monthly_default(connection: sqlite3.Connection, name: str | None) -> None:
    """Check a new monthly default and put it in place of the old one.

    Args:
        connection: A connection with an open transaction.
        name: The chosen category.

    Raises:
        SettingsError: If it is empty or `transfer`, or neither `uncategorized`,
            nor in the category list, nor the stored value already.
    """
    if not name:
        raise SettingsError(NO_DEFAULT_MESSAGE)
    # `uncategorized` is built in, so it is never in the category list, but it is a
    # good default: "nobody has decided yet". `transfer` is not: it would take the
    # charge out of spending.
    if name != categories.UNCATEGORIZED_NAME:
        if name.lower() in categories.SPECIAL_CATEGORIES:
            raise SettingsError(BUILT_IN_DEFAULT_MESSAGE.format(name=name))
        stored = read_settings(connection).monthly_default
        if name != stored and not categories.is_listed(connection, name):
            raise SettingsError(categories.unlisted_message(name))

    connection.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'monthly_default_category'",
        (name,),
    )


def set_refund_categories(connection: sqlite3.Connection, names: Sequence[str]) -> None:
    """Save which categories turn money coming in into a refund.

    Args:
        connection: An open connection from `db.connect()`.
        names: The chosen categories; an empty list means "none".

    Raises:
        SettingsError: If a name may not be used. Nothing is stored.
    """
    with db.write_transaction(connection):
        _store_refund_categories(connection, names)


def set_monthly_default(connection: sqlite3.Connection, name: str | None) -> None:
    """Save the category of a monthly charge that nothing else decides.

    Args:
        connection: An open connection from `db.connect()`.
        name: The chosen category.

    Raises:
        SettingsError: If the name may not be used. Nothing is stored.
    """
    with db.write_transaction(connection):
        _store_monthly_default(connection, name)


def unlisted_names_given_up(
    connection: sqlite3.Connection, old_names: Sequence[str], new_names: Sequence[str]
) -> list[str]:
    """Find names a change takes off that could not simply be chosen again.

    A stored name may be missing from the category list. Once it is taken off, it is
    refused until it is added on the Categories page, so the warning says so.
    `uncategorized` is built in and can always be chosen again, so it never counts.

    Args:
        connection: An open connection from `db.connect()`.
        old_names: The names stored now.
        new_names: The names that would be stored.

    Returns:
        The names taken off that are not in the category list.
    """
    return [
        name
        for name in old_names
        if name not in new_names
        and name != categories.UNCATEGORIZED_NAME
        and not categories.is_listed(connection, name)
    ]


# --- Previewing a change ----------------------------------------------------------


def preview_refunds(
    connection: sqlite3.Connection, names: Sequence[str]
) -> ChangeSummary:
    """Work out what a new list of refund categories would change.

    Args:
        connection: An open connection from `db.connect()`.
        names: The categories that would be chosen.

    Returns:
        What would change. Nothing is stored.

    Raises:
        SettingsError: If a name may not be used.
    """
    return change_preview.preview(
        connection, lambda: _store_refund_categories(connection, names)
    )


def preview_monthly_default(
    connection: sqlite3.Connection, name: str | None
) -> ChangeSummary:
    """Work out what another monthly default would change.

    Args:
        connection: An open connection from `db.connect()`.
        name: The category that would be chosen.

    Returns:
        What would change. Nothing is stored.

    Raises:
        SettingsError: If the name may not be used.
    """
    return change_preview.preview(
        connection, lambda: _store_monthly_default(connection, name)
    )


# --- the on/off switches --------------------------------------------------------------


def _is_switch_on(connection: sqlite3.Connection, name: str) -> bool:
    """Read one switch.

    Args:
        connection: An open connection from `db.connect()`.
        name: One of the switch names above.

    Returns:
        Whether it is on. One that was never stored is on.
    """
    row = connection.execute(
        "SELECT is_on FROM app_switches WHERE name = ?", (name,)
    ).fetchone()
    return row is None or bool(row["is_on"])


def _set_switch(connection: sqlite3.Connection, name: str, is_on: bool) -> None:
    """Store one switch.

    Args:
        connection: An open connection from `db.connect()`.
        name: One of the switch names above.
        is_on: The new position.
    """
    with db.write_transaction(connection):
        connection.execute(
            "INSERT INTO app_switches (name, is_on) VALUES (?, ?)"
            " ON CONFLICT (name) DO UPDATE SET is_on = excluded.is_on",
            (name, int(is_on)),
        )


def is_offering_same_shop(connection: sqlite3.Connection) -> bool:
    """Say whether Review Mode may offer to file a shop's other rows the same way."""
    return _is_switch_on(connection, OFFER_SAME_SHOP)


def set_offering_same_shop(connection: sqlite3.Connection, is_on: bool) -> None:
    """Turn that offer on or off."""
    _set_switch(connection, OFFER_SAME_SHOP, is_on)


def are_shortcuts_on(connection: sqlite3.Connection) -> bool:
    """Say whether the keyboard shortcuts work."""
    return _is_switch_on(connection, KEYBOARD_SHORTCUTS)


def set_shortcuts_on(connection: sqlite3.Connection, is_on: bool) -> None:
    """Turn the keyboard shortcuts on or off. The chosen keys are kept."""
    _set_switch(connection, KEYBOARD_SHORTCUTS, is_on)


# --- The starting day of "Who carried what" -----------------------------------------


def read_starting_day(connection: sqlite3.Connection) -> datetime.date | None:
    """Read the day from which Overview adds up who carried what.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The day, or None while none is chosen.
    """
    row = connection.execute("SELECT first_day FROM carried_since").fetchone()
    return None if row is None else datetime.date.fromisoformat(row["first_day"])


def set_starting_day(
    connection: sqlite3.Connection, day: datetime.date | None, today: datetime.date
) -> None:
    """Store the starting day, or take it away.

    Taking it away hides the chart and changes nothing else. Whom each
    cost is for stays.

    Args:
        connection: An open connection from `db.connect()`, not in a transaction.
        day: The day, or None for no day.
        today: Today's date.

    Raises:
        SettingsError: If the day is later than today. The stored day stays.
    """
    if day is not None and day > today:
        raise SettingsError(LATER_THAN_TODAY_MESSAGE)
    with db.write_transaction(connection):
        connection.execute("DELETE FROM carried_since")
        if day is not None:
            connection.execute(
                "INSERT INTO carried_since (only_row, first_day) VALUES (1, ?)",
                (day.isoformat(),),
            )
