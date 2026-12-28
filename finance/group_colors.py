"""Which color number each category group has, and how it keeps it.

A group gets a number when it first appears and keeps it: adding, moving or deleting
other groups changes nothing, and renaming a group takes its number along. The numbers
are in the table `group_colors` (`schema.sql`); `app/theme.py` turns a number into a
color. On Categories a person can choose another one with `choose`.

The functions that change something run inside the caller's database transaction. So a
new group and its number are stored together or not at all.
"""

import sqlite3
from collections.abc import Mapping

# The app has this many different colors for groups (`GROUP_COLORS` in `app/theme.py`).
# From the next number on the same colors come again, lighter; those cannot be chosen.
COLOR_COUNT = 14
UNKNOWN_GROUP_MESSAGE = "This group no longer exists."
UNKNOWN_COLOR_MESSAGE = "This is not one of the colors for groups."

_NUMBERS_SQL = "SELECT group_name, color_number FROM group_colors"
_GROUPS_SQL = (
    "SELECT DISTINCT group_name FROM categories ORDER BY lower(group_name), group_name"
)


class GroupColorError(ValueError):
    """A choice of color was refused. The text is written for the screen."""


def read_numbers(connection: sqlite3.Connection) -> dict[str, int]:
    """Read every group's color number.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        `{group: number}`, the numbers from 1 up.
    """
    rows = connection.execute(_NUMBERS_SQL).fetchall()
    return {row["group_name"]: row["color_number"] for row in rows}


def give_missing_numbers(connection: sqlite3.Connection) -> None:
    """Give a number to each group without one, and drop those of vanished groups.

    Call this after any change to the category list, in the same transaction. A new
    group gets the smallest number no existing group has.

    Args:
        connection: A connection with an open transaction.
    """
    groups = [row["group_name"] for row in connection.execute(_GROUPS_SQL).fetchall()]
    numbers = read_numbers(connection)

    # A group exists only while a category is in it.
    for name in numbers.keys() - set(groups):
        connection.execute("DELETE FROM group_colors WHERE group_name = ?", (name,))
        del numbers[name]

    for name in groups:
        if name in numbers:
            continue
        taken = set(numbers.values())
        number = 1
        while number in taken:
            number += 1
        connection.execute(
            "INSERT INTO group_colors (group_name, color_number) VALUES (?, ?)",
            (name, number),
        )
        numbers[name] = number


def rename(connection: sqlite3.Connection, old: str, new: str) -> None:
    """Take a group's number along to its new name.

    When a group is joined to one that already exists, that one keeps its own number.

    Args:
        connection: A connection with an open transaction, in which the categories
            already have the new group name.
        old: The name the group had.
        new: The name it has now.
    """
    numbers = read_numbers(connection)
    if old in numbers and new not in numbers:
        connection.execute(
            "UPDATE group_colors SET group_name = ? WHERE group_name = ?", (new, old)
        )
    # The old line of a joined group is left over; this removes it.
    give_missing_numbers(connection)


def group_after(numbers: Mapping[str, int], group: str, number: int) -> str | None:
    """Say which other group would get this group's color. Nothing is stored.

    Args:
        numbers: Every group's number, from `read_numbers`.
        group: The group that takes a color.
        number: The color it takes.

    Returns:
        The group that has the color now, or None when it is free or its own.
    """
    for name, taken in numbers.items():
        if taken == number and name != group:
            return name
    return None


def choose(connection: sqlite3.Connection, group: str, number: int) -> str | None:
    """Give a group the color a person chose. A used color is swapped.

    Args:
        connection: A connection with an open transaction.
        group: The group.
        number: The chosen color, from 1 to `COLOR_COUNT`.

    Returns:
        The other group that got this group's old color, or None.

    Raises:
        GroupColorError: For a group that does not exist, or any other number.
    """
    numbers = read_numbers(connection)
    if group not in numbers:
        raise GroupColorError(UNKNOWN_GROUP_MESSAGE)
    if type(number) is not int or not 1 <= number <= COLOR_COUNT:
        raise GroupColorError(UNKNOWN_COLOR_MESSAGE)
    other = group_after(numbers, group, number)
    # A number can be there only once, so the group first steps aside.
    connection.execute("DELETE FROM group_colors WHERE group_name = ?", (group,))
    if other is not None:
        connection.execute(
            "UPDATE group_colors SET color_number = ? WHERE group_name = ?",
            (numbers[group], other),
        )
    connection.execute(
        "INSERT INTO group_colors (group_name, color_number) VALUES (?, ?)",
        (group, number),
    )
    return other
