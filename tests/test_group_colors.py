"""Tests that a category group gets a color and keeps it.

All data is invented.
"""

import sqlite3
from itertools import combinations
from pathlib import Path

import pytest
from household import IDS, TWO

from app import theme
from finance import categories, category_changes, category_load, db, group_colors

# How different two colors must be at least: the length of the line between them when
# red, green and blue are three directions (0 is the same color, 441 black to white).
CLOSEST_ALLOWED = 30


@pytest.fixture
def groups(connection: sqlite3.Connection) -> dict[str, int]:
    """The numbers after three groups were added to the test's own."""
    for name, group in (("a", "Garden"), ("b", "Garden"), ("c", "Music")):
        categories.add_category(connection, name, group)
    return group_colors.read_numbers(connection)


def without(numbers: dict[str, int], *names: str) -> dict[str, int]:
    """Helper: the same numbers without some groups."""
    return {name: number for name, number in numbers.items() if name not in names}


def test_a_new_group_gets_a_number_and_no_other_changes(connection, groups) -> None:
    """Check: a new group gets a number and no other changes."""
    categories.add_category(connection, "d", "Boats")
    numbers = group_colors.read_numbers(connection)

    assert without(numbers, "Boats") == groups
    assert numbers["Boats"] not in groups.values()


def test_every_number_is_used_once(groups) -> None:
    """Check: two groups never share a number, and they start at 1."""
    assert sorted(groups.values()) == list(range(1, len(groups) + 1))


def test_a_category_added_to_a_group_changes_nothing(connection, groups) -> None:
    """Check: only a new group needs a number."""
    categories.add_category(connection, "d", "Garden")

    assert group_colors.read_numbers(connection) == groups


def test_moving_a_category_to_a_new_group_gives_it_a_color(connection, groups) -> None:
    """Check: the group that still has a category keeps its color."""
    categories.set_group(connection, "a", "Boats")
    numbers = group_colors.read_numbers(connection)

    assert without(numbers, "Boats") == groups
    assert "Boats" in numbers


def test_a_renamed_group_keeps_its_color(connection, groups) -> None:
    """Check: also when only the capitals change."""
    category_changes.rename_group(connection, "Garden", "Plants")
    category_changes.rename_group(connection, "Plants", "PLANTS")
    numbers = group_colors.read_numbers(connection)

    assert numbers["PLANTS"] == groups["Garden"]
    assert without(numbers, "PLANTS") == without(groups, "Garden")


def test_a_joined_group_takes_the_others_color(connection, groups) -> None:
    """Check: the edge case; the existing group's color stays."""
    category_changes.rename_group(connection, "Garden", "Music", join=True)

    assert group_colors.read_numbers(connection) == without(groups, "Garden")


def test_a_deleted_groups_color_is_free_again(connection, groups) -> None:
    """Check: the next new group gets it."""
    categories.delete_category(connection, "c")
    assert group_colors.read_numbers(connection) == without(groups, "Music")

    categories.add_category(connection, "d", "Boats")
    assert group_colors.read_numbers(connection)["Boats"] == groups["Music"]


def test_merging_away_the_last_category_frees_its_color(connection, groups) -> None:
    """Check: a merge can empty a group too."""
    category_changes.merge_categories(connection, "c", "a")

    assert group_colors.read_numbers(connection) == without(groups, "Music")


def test_a_refused_change_stores_no_number(connection, groups) -> None:
    """Check: the number and the group are stored together or not at all."""
    with pytest.raises(categories.CategoryError):
        categories.add_category(connection, "a", "Boats")
    with pytest.raises(categories.CategoryError):
        category_changes.rename_group(connection, "Garden", "Music")

    assert group_colors.read_numbers(connection) == groups


def test_the_first_loader_gives_colors_too(connection, tmp_path: Path) -> None:
    """Check: groups that come from the category file have numbers."""
    file = tmp_path / "categories.csv"
    file.write_text("parent,category,meaning\nBoats,sails,\nTrains,tickets,\n")
    rules_file = tmp_path / "rules.csv"
    rules_file.write_text("pattern,category,review,note\n")

    category_load.load_starting_data(connection, file, rules_file)

    assert {"Boats", "Trains"} <= group_colors.read_numbers(connection).keys()


def test_food_is_teal_in_the_sample(sample_template) -> None:
    """Check: food is teal in the sample."""
    numbers = group_colors.read_numbers(sample_template)

    assert theme.group_color("Food", numbers) == "#4fa8ad"


def test_the_built_in_headings_have_fixed_greys(connection, groups) -> None:
    """Check: they are never in the table and never look like a group."""
    assert not set(categories.RESERVED_GROUPS) & groups.keys()
    uncategorized = theme.group_color(categories.UNCATEGORIZED_GROUP, groups)
    no_group = theme.group_color(categories.NO_GROUP, groups)

    assert (uncategorized, no_group) == ("#b9b4a6", "#7b8883")


def distance(first: str, second: str) -> float:
    """Helper: how far apart two "#rrggbb" colors are."""
    pairs = [
        (int(first[place : place + 2], 16), int(second[place : place + 2], 16))
        for place in (1, 3, 5)
    ]
    return sum((one - other) ** 2 for one, other in pairs) ** 0.5


def test_no_group_color_is_close_to_a_persons(groups) -> None:
    """Check: for all colors a group can have, the greys too."""
    persons = [theme.family_of(TWO, person).main for person in IDS]
    persons.append(theme.SHARED_COLOR)
    assert len(persons) == len(IDS) + 1
    greys = (theme.UNCATEGORIZED_COLOR, theme.NO_GROUP_COLOR)

    for color in (*theme.GROUP_COLORS, *greys):
        for person in persons:
            assert distance(color, person) >= CLOSEST_ALLOWED, (color, person)


def test_many_groups_never_look_the_same() -> None:
    """Check: the edge case; up to 28 groups all have different colors."""
    count = 2 * len(theme.GROUP_COLORS)
    numbers = {f"group {number}": number for number in range(1, count + 1)}
    colors = [theme.group_color(name, numbers) for name in numbers]

    assert count == 28
    assert all(first != second for first, second in combinations(colors, 2))


# --- Choosing a color -------------------------------------------------------------


@pytest.fixture
def many(connection: sqlite3.Connection) -> dict[str, int]:
    """Sixteen groups or more: past the 14 colors, so some have a lighter one."""
    for number in range(16):
        categories.add_category(connection, f"c{number}", f"Group {number:02}")
    return group_colors.read_numbers(connection)


def choose(connection: sqlite3.Connection, group: str, number: int) -> str | None:
    """Helper: choose in a transaction of its own."""
    with db.write_transaction(connection):
        return group_colors.choose(connection, group, number)


def test_the_theme_has_as_many_colors_as_can_be_chosen() -> None:
    """Check: a name in words for each."""
    assert len(theme.GROUP_COLORS) == group_colors.COLOR_COUNT
    assert len(set(theme.GROUP_COLOR_LABELS)) == group_colors.COLOR_COUNT
    assert theme.group_color_name(2) == "teal"
    assert theme.group_color_name(16) == "a lighter teal"


def test_a_free_color_changes_no_other_group(connection, groups) -> None:
    """Check: a free color changes no other group."""
    assert choose(connection, "Garden", 14) is None
    assert group_colors.read_numbers(connection) == groups | {"Garden": 14}


def test_a_used_color_is_swapped(connection, groups) -> None:
    """Check: a used color is swapped."""
    assert choose(connection, "Garden", groups["Music"]) == "Music"
    expected = {"Garden": groups["Music"], "Music": groups["Garden"]}
    assert group_colors.read_numbers(connection) == groups | expected


def test_its_own_color_changes_nothing(connection, groups) -> None:
    """Check: saving the form without a new color."""
    assert choose(connection, "Garden", groups["Garden"]) is None
    assert group_colors.read_numbers(connection) == groups


def test_a_group_past_the_colors_can_take_one(connection, many) -> None:
    """Check: with more than 14 groups the other one gets the lighter color."""
    [late, *_rest] = [name for name, number in many.items() if number > 14]
    [first] = [name for name, number in many.items() if number == 3]
    assert choose(connection, late, 3) == first
    expected = {late: 3, first: many[late]}
    assert group_colors.read_numbers(connection) == many | expected


@pytest.mark.parametrize(
    ("group", "number"),
    [("Nothing", 1), ("Garden", 0), ("Garden", 15), ("Garden", "2"), ("Garden", None)],
)
def test_a_wrong_group_or_color_is_refused(connection, groups, group, number) -> None:
    """Check: nothing is stored."""
    with pytest.raises(group_colors.GroupColorError):
        choose(connection, group, number)
    assert group_colors.read_numbers(connection) == groups


def test_a_chosen_color_follows_its_group(connection, groups) -> None:
    """Check: renaming keeps it, joining and deleting set it free."""
    choose(connection, "Garden", 14)
    category_changes.rename_group(connection, "Garden", "Plants")
    assert group_colors.read_numbers(connection)["Plants"] == 14
    category_changes.rename_group(connection, "Plants", "Music", join=True)
    numbers = group_colors.read_numbers(connection)
    assert numbers == without(groups, "Garden")
    assert choose(connection, "Music", 14) is None
    for name in ("a", "b", "c"):
        categories.delete_category(connection, name)
    assert 14 not in group_colors.read_numbers(connection).values()


def test_a_name_and_a_color_are_saved_together_or_not_at_all(connection, groups):
    """Check: the form of a group. A refused color keeps the old name."""
    with pytest.raises(categories.CategoryError):
        category_changes.rename_group(connection, "Garden", "Plants", color_number=99)
    assert group_colors.read_numbers(connection) == groups
    category_changes.rename_group(connection, "Garden", "Plants", color_number=14)
    numbers = group_colors.read_numbers(connection)
    assert numbers == without(groups, "Garden") | {"Plants": 14}
