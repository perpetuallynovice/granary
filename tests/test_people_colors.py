"""Tests that the colors of people, joint money and groups can be told apart.

The distances are measured in *OKLab*: a way of writing colors in which equal distances
look about equally different to a person, which red, green and blue do not. The numbers
are times 100, so black and white are 100 apart, and about 2 is just visible side by
side. The limits below were chosen by looking at charts.
"""

import dataclasses
import itertools

import pytest
from household import THREE_IDS

from app import theme
from finance import people
from finance.account_totals import CashAccount

GROUPS = (*theme.GROUP_COLORS, theme.UNCATEGORIZED_COLOR, theme.NO_GROUP_COLOR)
CHOICES = {name: theme.COLOR_FAMILIES[name] for name in people.COLOR_FAMILIES}
JOINT = theme.COLOR_FAMILIES[people.SHARED_FAMILY]
KINDS = ("checking", "savings", "brokerage", "long_term")


def oklab(color: str) -> tuple[float, float, float]:
    """Helper: a "#rrggbb" color in OKLab, times 100.

    The steps and numbers are those of the published conversion: undo the screen's
    brightness curve, mix the channels as the eye's three receptors do, take the cube
    root, and mix again into lightness and two color axes.
    """
    channels = []
    for start in (1, 3, 5):
        value = int(color[start : start + 2], 16) / 255
        if value > 0.04045:
            channels.append(((value + 0.055) / 1.055) ** 2.4)
        else:
            channels.append(value / 12.92)
    red, green, blue = channels
    receptors = (
        0.4122214708 * red + 0.5363325363 * green + 0.0514459929 * blue,
        0.2119034982 * red + 0.6806995451 * green + 0.1073969566 * blue,
        0.0883024619 * red + 0.2817188376 * green + 0.6299787005 * blue,
    )
    long, middle, short = (one ** (1 / 3) for one in receptors)
    return (
        100 * (0.2104542553 * long + 0.7936177850 * middle - 0.0040720468 * short),
        100 * (1.9779984951 * long - 2.4285922050 * middle + 0.4505937099 * short),
        100 * (0.0259040371 * long + 0.7827717662 * middle - 0.8086757660 * short),
    )


def distance(first: str, second: str) -> float:
    """Helper: how different two colors look."""
    pairs = zip(oklab(first), oklab(second), strict=True)
    return sum((one - other) ** 2 for one, other in pairs) ** 0.5


def all_shades(family: theme.ColorFamily) -> list[str]:
    """Helper: every shade of a family, the main one first."""
    *shades, more = dataclasses.astuple(family)
    return [*shades, *more]


def test_the_scale_goes_from_black_to_white() -> None:
    """Check: the helper itself, with the two ends and a color compared to itself."""
    assert distance("#000000", "#ffffff") == pytest.approx(100, abs=0.01)
    assert distance("#4f69d7", "#4f69d7") == 0


@pytest.mark.parametrize("name", CHOICES)
def test_a_persons_main_color_is_far_from_every_group(name: str) -> None:
    """Check: first line."""
    for group in GROUPS:
        assert distance(CHOICES[name].main, group) >= 8.9, group


def test_the_main_colors_of_people_are_far_apart() -> None:
    """Check: second line, for every pair."""
    for one, other in itertools.combinations(CHOICES, 2):
        found = distance(CHOICES[one].main, CHOICES[other].main)
        assert found >= 10.0, (one, other)


def test_joint_money_is_far_from_groups_and_people() -> None:
    """Check: third and fourth line."""
    for group in GROUPS:
        assert distance(JOINT.main, group) >= 6.5, group
    for name, family in CHOICES.items():
        assert distance(JOINT.main, family.main) >= 12.5, name


@pytest.mark.parametrize("name", theme.COLOR_FAMILIES)
def test_every_other_shade_is_far_from_groups_and_white(name: str) -> None:
    """Check: the last two lines."""
    main, *others = all_shades(theme.COLOR_FAMILIES[name])
    for shade in others:
        for group in GROUPS:
            assert distance(shade, group) >= 4.5, (shade, group)
    for shade in (main, *others):
        assert distance(shade, theme.CARD_COLOR) >= 8.5, shade


def test_moved_out_looks_like_grey_and_is_not_offered() -> None:
    """Check: moved out looks like grey and is not offered."""
    grey = theme.COLOR_FAMILIES[people.GREY_FAMILY]
    assert theme.COLOR_FAMILIES[people.MOVED_OUT_FAMILY] == grey
    assert people.MOVED_OUT_FAMILY not in people.COLOR_FAMILIES


def test_every_color_to_choose_has_a_name_in_words() -> None:
    """Check: each name once, and none for what cannot be chosen."""
    assert tuple(theme.FAMILY_LABELS) == people.COLOR_FAMILIES
    assert len(set(theme.FAMILY_LABELS.values())) == len(people.COLOR_FAMILIES)
    assert len(set(theme.GROUP_COLOR_LABELS)) == len(theme.GROUP_COLORS) == 14


# --- Accounts with the same shades -------------------------------------------------


def household_of(*families: str) -> people.Household:
    """Helper: three people with these colors, and every set of them."""
    persons = tuple(
        people.Person(person_id, person_id, family)
        for person_id, family in zip(THREE_IDS, families, strict=True)
    )
    members = {
        "+".join(ids): ids
        for size in (1, 2, 3)
        for ids in itertools.combinations(THREE_IDS, size)
    }
    return people.Household(persons, members)


@pytest.mark.parametrize(
    ("families", "owners"),
    [
        (("green", "pink", "lime"), ("p1+p2", "p1+p3")),
        (("grey", "grey", "lime"), ("p1", "p2")),
        (("grey", "moved_out", "lime"), ("p1", "p2")),
        (("moved_out", "moved_out", "lime"), ("p1", "p2")),
    ],
)
def test_owners_with_the_same_shades_share_them_out(
    families: tuple[str, ...], owners: tuple[str, str]
) -> None:
    """Check: all seven shades are used before one comes again."""
    accounts = [
        CashAccount(number, f"Account {number}", owners[number % 2], kind)
        for number, kind in enumerate((*KINDS, *KINDS[:3]))
    ]
    colors = theme.account_colors(household_of(*families), accounts)
    assert len(set(colors.values())) == 7


def test_owners_with_other_shades_do_not_wait_for_each_other() -> None:
    """Check: each first checking account has its owner's main color."""
    household = household_of("green", "grey", "coral")
    accounts = [
        CashAccount(number, owner, owner, "checking")
        for number, owner in enumerate((*THREE_IDS, "p1+p2"))
    ]
    colors = theme.account_colors(household, accounts)
    families = [theme.COLOR_FAMILIES[name] for name in ("green", "grey", "coral")]
    assert list(colors.values()) == [*(one.main for one in families), JOINT.main]


# --- A color for each group of people ------------------------------------------------

GROUP_MAINS = [family.main for family in theme.JOINT_FAMILIES]


def with_groups(person_ids: tuple[str, ...], *groups: str) -> people.Household:
    """Helper: people in this order on screen, with these groups ("p1+p2") only."""
    persons = tuple(people.Person(one, one, "green") for one in person_ids)
    members = {one: (one,) for one in person_ids}
    members |= {group: tuple(group.split("+")) for group in groups}
    return people.Household(persons, members)


def group_colors(household: people.Household) -> dict[str, str]:
    """Helper: the main color of each group."""
    groups = [one for one, members in household.members.items() if len(members) > 1]
    return {one: theme.family_of(household, one).main for one in groups}


def test_the_first_pair_keeps_its_color() -> None:
    """Check: with every shade, also after a third person joined."""
    for household in (
        with_groups(("p1", "p2"), "p1+p2"),
        with_groups(THREE_IDS, "p1+p2", "+".join(THREE_IDS)),
    ):
        assert theme.family_of(household, "p1+p2") == JOINT


@pytest.mark.parametrize("order", itertools.permutations(THREE_IDS))
def test_the_order_on_screen_changes_no_group_color(order: tuple[str, ...]) -> None:
    """Check: for each order and each choice of groups."""
    first, second, third = THREE_IDS
    groups = (
        f"{first}+{second}",
        f"{first}+{third}",
        f"{second}+{third}",
        "+".join(THREE_IDS),
    )
    wanted = dict(zip(groups, GROUP_MAINS, strict=False))
    # A group that comes later moves none of the others.
    for size in range(1, 5):
        for some in itertools.combinations(groups, size):
            found = group_colors(with_groups(order, *some))
            assert found == {one: wanted[one] for one in some}


def test_six_groups_of_five_people_have_six_colors() -> None:
    """Check: the last three would each want a color that is taken."""
    five = ("p1", "p2", "p3", "p4", "p5")
    six = ("p1+p2", "p1+p3", "p2+p3", "p4+p5", "p2+p5", "+".join(five))
    assert len(set(group_colors(with_groups(five, *six)).values())) == 6
    # A seventh group has to use one of them again.
    seven = group_colors(with_groups(five, *six, "p3+p4"))
    assert len(seven) == 7
    assert set(seven.values()) == set(GROUP_MAINS)


def test_after_somebody_left_every_group_still_has_its_own_color() -> None:
    """Check: it may be another one than before."""
    left = with_groups(("p2", "p3", "p4"), "p2+p3", "p2+p4", "p3+p4", "p2+p3+p4")
    assert len(set(group_colors(left).values())) == 4


def test_the_group_colors_are_far_apart() -> None:
    """Check: with its limits: the first four, and all six."""
    for mains, limit in ((GROUP_MAINS[:4], 8.9), (GROUP_MAINS, 6.5)):
        for one, other in itertools.combinations(mains, 2):
            assert distance(one, other) >= limit, (one, other)
        for main in mains:
            for name, family in CHOICES.items():
                assert distance(main, family.main) >= limit, (main, name)


@pytest.mark.parametrize("family", theme.JOINT_FAMILIES)
def test_every_shade_of_a_group_is_far_from_the_category_groups(
    family: theme.ColorFamily,
) -> None:
    """Check: last sentence, and that each can be seen on a white card."""
    for shade in all_shades(family):
        assert distance(shade, theme.CARD_COLOR) >= 8.5, shade
        for group in GROUPS:
            assert distance(shade, group) >= 4.5, (shade, group)


def test_the_light_and_deep_shades_of_groups_differ() -> None:
    """Check: From income to spending draws with these two shades."""
    for field in ("light", "deep"):
        shades = [getattr(family, field) for family in theme.JOINT_FAMILIES]
        for one, other in itertools.combinations(shades, 2):
            assert distance(one, other) >= 5.5, (one, other)


def test_accounts_keep_the_one_shared_family() -> None:
    """Check: two groups share out the shades that joint money always had."""
    accounts = [
        CashAccount(1, "One", "p1+p2", "checking"),
        CashAccount(2, "Two", "p1+p3", "checking"),
    ]
    colors = theme.account_colors(household_of("green", "pink", "lime"), accounts)
    assert colors == {1: JOINT.main, 2: JOINT.more[0]}
