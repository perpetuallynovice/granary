"""The people the tests work with, put into a test's database.

A new database starts with one person called "Me". Most tests need two, with the
ids `p1` and `p2`. `start_people` puts them in. The names are invented, and tests read
them from the database instead of writing them again.
"""

import sqlite3

from finance import people, sample_data

NAMES = ("Kira", "Lennox", "Tarek")
IDS = ("p1", "p2")
THREE_IDS = (*IDS, "p3")
# The first letter of each name, which the names of their accounts start with.
LETTERS = {"p1": "K", "p2": "L", "p3": "T"}
# What the person filter can be set to.
PERSON_CHOICES = ("everyone", *IDS)
# The third person shares the first one's color, to try that too.
FAMILIES = ("green", "pink", "green")


def start_people(
    connection: sqlite3.Connection,
    ids: tuple[str, ...] = IDS,
    names: tuple[str, ...] = NAMES,
) -> people.Household:
    """Make these people the household of a database that has no accounts yet.

    Args:
        connection: The test's database.
        ids: One id for each person, in their order.
        names: Their names; only as many are used as there are ids.

    Returns:
        The household.
    """
    newcomers = [
        people.Newcomer(name, family, person_id)
        for person_id, name, family in zip(ids, names, FAMILIES, strict=False)
    ]
    return people.start_household(connection, newcomers)


def of(*names: str, ids: tuple[str, ...] = THREE_IDS) -> people.Household:
    """Make a household for a test that has no database.

    Args:
        names: The names, in their order.
        ids: The ids they get; only as many are used as there are names.

    Returns:
        The household, with everybody's own set and every larger one.
    """
    persons = tuple(
        people.Person(person_id, name, family)
        for person_id, name, family in zip(ids, names, FAMILIES, strict=False)
    )
    used = tuple(person.person_id for person in persons)
    members = {person_id: (person_id,) for person_id in used}
    for first in range(len(used)):
        for second in range(first + 1, len(used)):
            pair = (used[first], used[second])
            members["+".join(pair)] = pair
    members["+".join(used)] = used
    return people.Household(persons, members)


TWO = of(*NAMES[:2])
THREE = of(*NAMES)
# The people of the sample household (`finance/sample_data.py`).
SAMPLE = of(*NAMES[:2], ids=sample_data.SAMPLE_PERSON_IDS)


def add_set(connection: sqlite3.Connection, *person_ids: str) -> str:
    """Store a set of some of the people, as `people.ensure_set` does.

    Args:
        connection: The test's database.
        person_ids: Who is in it, in their order.

    Returns:
        The id of the set.
    """
    set_id = "+".join(person_ids)
    connection.execute("INSERT INTO person_sets (set_id) VALUES (?)", (set_id,))
    connection.executemany(
        "INSERT INTO person_set_members (set_id, person_id) VALUES (?, ?)",
        [(set_id, person_id) for person_id in person_ids],
    )
    return set_id
