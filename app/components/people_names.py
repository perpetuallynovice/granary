"""The words the screens use for people.

How it fits the app: who is in the household is stored in the database and read by
`finance/people.py`, as a `Household`. A name comes from there directly
(`household.name_of`). This file adds the few words that are made around a name, so that
every page uses the same ones.

A word a beginner needs: a *set of people* is one person, or several together. Accounts,
stays and flights belong to a set, and its id is what the database stores.
"""

from collections.abc import Collection, Mapping

from finance.people import Household, can_compare_people, can_tick_people

JOINT_WORD = "Joint"
BOTH_WORD = "Both"
EVERYONE_WORD = "Everyone"
EVERYBODY_WORD = "Everybody"
# Between the people of a "For" while it travels to the browser and back: "p1,p2".
_FOR_SEPARATOR = ","
# What the browser sends for "Gift: Yes" of somebody who lives alone. It names nobody:
# `gift_for.set_own_gift` finds out who it is.
OWN_GIFT = "yes"


def owners_text(household: Household, person_ids: Collection[str]) -> str:
    """Name the owners of an account, also when they own nothing together yet.

    Args:
        household: The people.
        person_ids: At least one person of the household.

    Returns:
        "Ana", or "Joint: Ana and Ben" for more than one.
    """
    names = household.names_of(person_ids)
    return names if len(person_ids) == 1 else f"{JOINT_WORD}: {names}"


def owner_name(household: Household, set_id: str) -> str:
    """Name an owner in a heading, a menu, or a chart's key.

    Sentences use `household.name_of` instead, which gives the names alone.

    Args:
        household: The people.
        set_id: The owner.

    Returns:
        "Ana", or "Joint: Ana and Ben" when it belongs to several people. An id that is
        no set of this household comes back unchanged.
    """
    if not household.knows(set_id):
        return set_id
    return owners_text(household, household.members[set_id])


def account_owner_options(household: Household) -> list[dict]:
    """List who an account can belong to, for the menu of two people."""
    return [
        {"label": owner_name(household, owner), "value": owner}
        for owner in household.owner_ids
    ]


def account_label(household: Household, account: Mapping, type_label: str) -> str:
    """Name an account in a menu, with what tells it from the others.

    Args:
        household: The people.
        account: The account's `name` and `owner`.
        type_label: Its type in words.

    Returns:
        "Everyday (Ana, Checking)"; without the owner when there is only one person.
    """
    details = [type_label]
    if can_compare_people(household):
        details.insert(0, owner_name(household, account["owner"]))
    return f"{account['name']} ({', '.join(details)})"


def owner_options(household: Household) -> list[dict]:
    """List who a stay can belong to, for a drop-down.

    Args:
        household: The people.

    Returns:
        Options with full names: each person, then everybody together.
    """
    return [
        {"label": household.name_of(owner), "value": owner}
        for owner in household.owner_ids
    ]


def traveler_label(household: Household, set_id: str) -> str:
    """Say who flew.

    Args:
        household: The people.
        set_id: Who it was.

    Returns:
        "Just Ana" for one person, "Both" or "Everyone" for the whole household, and
        the names for some of them.
    """
    if household.is_person(set_id):
        return f"Just {household.name_of(set_id)}"
    if set_id != household.everyone_id:
        return household.name_of(set_id)
    return BOTH_WORD if len(household.people) == 2 else EVERYONE_WORD


def traveler_options(household: Household) -> list[dict]:
    """List who can have flown, for a drop-down.

    Args:
        household: The people.

    Returns:
        Everybody together first, because that is the usual choice, then each person.
    """
    choices = dict.fromkeys((household.everyone_id, *household.person_ids))
    return [
        {"label": traveler_label(household, set_id), "value": set_id}
        for set_id in choices
    ]


def traveler_from_label(household: Household, label: object) -> str | None:
    """Turn a label of `traveler_label` back into the id it stands for.

    Args:
        household: The people.
        label: What a table cell holds.

    Returns:
        The id, or None when nobody has this label.
    """
    for set_id in household.members:
        if traveler_label(household, set_id) == label:
            return set_id
    return None


def for_value(person_ids: Collection[str]) -> str:
    """Write whom a cost is for as one short text that a menu or a cell can hold.

    A set of people has an id too, but some of these people may have no set together
    yet, so the single people are written down.

    Args:
        person_ids: The people, in their order.

    Returns:
        Such as "p1,p2"; "" for nobody.
    """
    return _FOR_SEPARATOR.join(person_ids)


def for_people(value: str | None) -> tuple[str, ...]:
    """Read back what `for_value` wrote.

    Args:
        value: The text, or None or "" for no choice.

    Returns:
        The ids of the people.
    """
    return tuple(value.split(_FOR_SEPARATOR)) if value else ()


def for_text(household: Household, person_ids: Collection[str]) -> str:
    """Say whom a cost is for.

    Args:
        household: The people.
        person_ids: Whom it is for.

    Returns:
        "Everybody (Ana and Ben)" for a household of two, "Everybody" for a larger one,
        and the names when it is not for all of them.
    """
    is_everybody = set(person_ids) == set(household.person_ids)
    if not is_everybody or not can_compare_people(household):
        return household.names_of(person_ids)
    if can_tick_people(household):
        return EVERYBODY_WORD
    return f"{EVERYBODY_WORD} ({household.names_of(person_ids)})"


def for_options(household: Household) -> list[tuple[str, str]]:
    """List whom a cost can be for, for a menu.

    Args:
        household: The people.

    Returns:
        `(value, words)`: everybody first, then each person. Empty for a household of
        one, because every cost is for that person.
    """
    if not can_compare_people(household):
        return []
    choices = [household.person_ids, *[(one,) for one in household.person_ids]]
    return [(for_value(one), for_text(household, one)) for one in choices]


def grid_context(household: Household) -> dict:
    """Give the browser the names a table needs, for the grid's `context` option.

    AG Grid hands that option to every function that draws, filters or edits a cell
    (`params.context`). The cells themselves keep the ids, so those are what gets saved.

    Args:
        household: The people.

    Returns:
        `people`: the single people in order, as (id, name). `names`: the name of every
        set, by its id. `for_choices`: what `for_options` gives. `ticks`: whether "For"
        has a tick box for each person instead of a menu.
    """
    return {
        "people": [[person.person_id, person.name] for person in household.people],
        "names": {set_id: household.name_of(set_id) for set_id in household.members},
        "for_choices": [list(choice) for choice in for_options(household)],
        "ticks": can_tick_people(household),
    }
