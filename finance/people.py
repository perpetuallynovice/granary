"""Who the household is: its people, and the sets they form.

Everything the app knows about people is read here, from the database. No other code
writes down a person's name or id, or assumes how many people there are.

The people can be changed on the Settings page. Each change is one
function below. It writes only to the three tables of people and to the list of who
everybody was, and it checks everything again at the moment of storing, because another
window may have changed something.

Four ideas for a beginner:

- A *person* has an id, a name and a color. The id is a short text that never changes
  and means nothing. The name is what the screen shows, and it can change.
- A *set of people* is what a row points to: an account's owners, who paid, who flew.
  Every person has a set of their own, with the same id as the person. What is
  "joint" simply belongs to a set with more than one person in it.
- A `Household` is everything about the people at one moment. It cannot be changed, so
  it can be handed to any function. Callers read a new one for each callback, which is
  why a new name shows at once.
- Somebody can have *moved out*. That mark is stored in place of the color, so choosing
  a color takes it away again. Only three rules look at it: who may leave
  (`Household.may_leave`), which color somebody gets (`color_after`), and who a new
  stay or flight starts with (`Household.starting_ids`). The same people are "everybody"
  for the costs that are stored from then on (`finance/everybody.py`). Everything else
  treats such a person like any other, so none of their money can get lost.

The id of a larger set is made of its members' ids, but no code takes it apart again:
who is in a set stands in the table `person_set_members`.
"""

import dataclasses
import re
import sqlite3
from collections.abc import Collection, Iterable, Mapping, Sequence
from types import MappingProxyType

from finance import db, everybody

# Dark grey. The only color that several people can have.
GREY_FAMILY = "grey"
# The color families a person can choose, in the order the screen shows them.
# `app/theme.py` holds the colors themselves.
COLOR_FAMILIES = (
    "green",
    "pink",
    "indigo",
    "lilac",
    "lime",
    "coral",
    "aqua",
    GREY_FAMILY,
)
# The order in which a free color is suggested. When none is free, it is grey.
SUGGESTED_COLORS = ("indigo", "lilac", "lime", "coral", "aqua", "green", "pink")
# Stands in place of a color for somebody who has moved out. It is no color to choose.
MOVED_OUT_FAMILY = "moved_out"
# The family of a set with more than one person. No person can have it.
SHARED_FAMILY = "shared"

LONGEST_NAME = 60
# The id of somebody new: `p1`, `p2` and so on.
NUMBERED_ID = re.compile(r"p([0-9]+)")

# Joins the ids of the members into the id of their set.
ID_JOINER = "+"

NO_PEOPLE_MESSAGE = "A household needs at least one person."
EMPTY_NAME_MESSAGE = "A name cannot be empty."
LONG_NAME_MESSAGE = f"A name can have at most {LONGEST_NAME} letters."
USED_NAME_MESSAGE = "Somebody else already has this name."
UNKNOWN_PERSON_MESSAGE = "This person is not in the household."
UNKNOWN_COLOR_MESSAGE = "This is not one of the colors for people."
WRONG_ID_MESSAGE = "Every person needs an id of their own, without a plus sign."
IN_USE_MESSAGE = (
    "The people cannot be replaced once there is an account, a stay or a flight."
)
# From this many people on, there is somebody to compare.
FEWEST_TO_COMPARE = 2
# What `schema.sql` calls the one person of a new database, who has no name yet.
STARTING_NAME = "Me"
# From this many people on, there is a tick box for each instead of a menu.
FEWEST_FOR_BOXES = 3
NOBODY_CHOSEN_MESSAGE = "Choose at least one person."
TICK_SOMEBODY_MESSAGE = "Tick at least one person."
STILL_NEEDED_MESSAGE = (
    "Something belongs to this person, alone or with others, so they cannot be removed."
)
LAST_ONE_MESSAGE = "Somebody who has not moved out has to be in the household."
ALREADY_MOVED_OUT_MESSAGE = "This person has already moved out."


class PeopleError(ValueError):
    """A change to the people was refused. The text says why, and names nobody."""


@dataclasses.dataclass(frozen=True)
class Person:
    """One person of the household.

    Attributes:
        person_id: The id, which never changes.
        name: The name shown on screen.
        color_family: One of `COLOR_FAMILIES`, or `MOVED_OUT_FAMILY`.
    """

    person_id: str
    name: str
    color_family: str


@dataclasses.dataclass(frozen=True)
class ColorMove:
    """Somebody who gets another color, because their own was taken.

    Attributes:
        person_id: Who it is.
        color_family: The color they get.
    """

    person_id: str
    color_family: str


@dataclasses.dataclass(frozen=True)
class Added:
    """What adding a person did.

    Attributes:
        person_id: The new person's id.
        color_move: Who got another color for it, or None.
    """

    person_id: str
    color_move: ColorMove | None


@dataclasses.dataclass(frozen=True)
class Belongings:
    """How many things belong to somebody. It counts as False when there are none.

    Attributes:
        accounts: Accounts they own.
        stays: Stays they were on.
        flights: Flights they took.
        corrections: Transactions with their name in "Paid by", "Funded by", "Gift for"
            or a "For" that somebody chose, also of a piece.
        marks: Deposits and wires of a brokerage account that were a gift for them, or
            sent to them.
        estimates: Typed estimates of what they spent, or that were for them.
    """

    accounts: int
    stays: int
    flights: int
    corrections: int
    marks: int = 0
    estimates: int = 0

    def __bool__(self) -> bool:
        """Say whether there is anything at all."""
        return any(dataclasses.astuple(self))


@dataclasses.dataclass(frozen=True)
class Newcomer:
    """Somebody a new household starts with.

    Attributes:
        name: Their name.
        color_family: One of `COLOR_FAMILIES`.
        person_id: Their id, or None to get the next free one (`p1`, `p2`, ...).
    """

    name: str
    color_family: str
    person_id: str | None = None


def join_names(names: Sequence[str]) -> str:
    """Write names one after the other: "Ana", "Ana and Ben" or "Ana, Ben and Cem".

    Args:
        names: At least one name.

    Returns:
        The names as one phrase.
    """
    *first_names, last_name = names
    if not first_names:
        return last_name
    return f"{', '.join(first_names)} and {last_name}"


def in_fixed_order(person_ids: Iterable[str]) -> tuple[str, ...]:
    """Put people in the order that never changes: shorter ids first, then by letters.

    So `p2` comes before `p10`. The order on screen can be changed, and then nobody's
    odd cent may move to somebody else. An id never changes, so this order is safe.

    Args:
        person_ids: The ids of single people.

    Returns:
        The same ids, in the fixed order.
    """
    return tuple(sorted(person_ids, key=lambda one: (len(one), one)))


@dataclasses.dataclass(frozen=True)
class Household:
    """The people and their sets, as they are at this moment.

    Attributes:
        people: The people, in their order.
        members: Set id -> the ids of its people, in their order.
    """

    people: tuple[Person, ...]
    members: Mapping[str, tuple[str, ...]]

    def __post_init__(self) -> None:
        """Make the sets read-only, like the rest."""
        # A frozen dataclass refuses `self.members = ...`, also in here. This is the
        # usual way around it, and only before anybody else has the object.
        object.__setattr__(self, "members", MappingProxyType(dict(self.members)))

    def __deepcopy__(self, _already_copied: dict) -> Household:
        """Give the household itself as its own copy.

        Nothing in it can be changed, so sharing it is safe. The app keeps it in memory
        and hands out copies (`finance/kept_results.py`), which ask for this.
        """
        return self

    @property
    def person_ids(self) -> tuple[str, ...]:
        """The ids of the people, in their order."""
        return tuple(person.person_id for person in self.people)

    @property
    def everyone_id(self) -> str:
        """The set of everybody. With one person it is that person's own set."""
        for set_id, members in self.members.items():
            if members == self.person_ids:
                return set_id
        raise PeopleError("The set of everybody is missing in this database.")

    @property
    def shared_id(self) -> str | None:
        """The set of everybody when there are several people, else None."""
        return self.everyone_id if len(self.people) > 1 else None

    @property
    def owner_ids(self) -> tuple[str, ...]:
        """Who an account can belong to: each person, then everybody together."""
        if self.shared_id is None:
            return self.person_ids
        return (*self.person_ids, self.shared_id)

    @property
    def starting_ids(self) -> tuple[str, ...]:
        """Who a new stay or flight starts with: everybody who has not moved out."""
        return tuple(one for one in self.person_ids if not self.has_moved_out(one))

    def has_moved_out(self, person_id: str) -> bool:
        """Say whether somebody is marked as moved out."""
        return self.color_family_of(person_id) == MOVED_OUT_FAMILY

    def may_leave(self, person_id: str) -> bool:
        """Say whether somebody may be removed or marked as moved out.

        Args:
            person_id: Whom it is about.

        Returns:
            True when somebody else is there who has not moved out.
        """
        return any(one != person_id for one in self.starting_ids)

    def knows(self, set_id: object) -> bool:
        """Say whether a set has this id.

        Args:
            set_id: Anything at all, for example what a browser sent.

        Returns:
            True only for the id of a stored set (a person's own set included).
        """
        return isinstance(set_id, str) and set_id in self.members

    def is_person(self, set_id: object) -> bool:
        """Say whether an id stands for one single person."""
        return self.knows(set_id) and len(self.members[set_id]) == 1

    def members_of(self, set_id: str) -> tuple[str, ...]:
        """Give the people of a set, in their order.

        Raises:
            KeyError: If there is no such set.
        """
        return self.members[set_id]

    def members_in_fixed_order(self, set_id: str) -> tuple[str, ...]:
        """Give the people of a set in the order that never changes, for odd cents.

        Raises:
            KeyError: If there is no such set.
        """
        return in_fixed_order(self.members[set_id])

    def set_of(self, person_ids: Collection[str]) -> str | None:
        """Find the set with exactly these people.

        Args:
            person_ids: The ids of single people, in any order.

        Returns:
            The id of the set, or None when they have none together yet.
        """
        for set_id, members in self.members.items():
            if set(members) == set(person_ids):
                return set_id
        return None

    def have_someone_in_common(self, first_id: str, second_id: str) -> bool:
        """Say whether at least one person is in both sets."""
        return not set(self.members[first_id]).isdisjoint(self.members[second_id])

    def place_of(self, set_id: str) -> tuple[int, ...]:
        """Give a sort key: the people in order, then larger sets, then anything else.

        Args:
            set_id: The id of a set.

        Returns:
            Numbers that Python compares from left to right, for
            `sorted(ids, key=household.place_of)`.
        """
        if not self.knows(set_id):
            return (2,)
        positions = [self.person_ids.index(one) for one in self.members[set_id]]
        return (0 if len(positions) == 1 else 1, *positions)

    def name_of(self, set_id: str) -> str:
        """Write who a set is, such as "Ana", "Ana and Ben" or "Ana, Ben and Cem".

        Args:
            set_id: The id of a set.

        Returns:
            The names, or the text unchanged when it is no set of this household.
        """
        if not self.knows(set_id):
            return set_id
        return self.names_of(self.members[set_id])

    def names_of(self, person_ids: Collection[str]) -> str:
        """Write who some people are, also when they have no set together yet.

        Args:
            person_ids: At least one id of a person in the household.

        Returns:
            The names as one phrase, in the order of the people.
        """
        return join_names(
            [person.name for person in self.people if person.person_id in person_ids]
        )

    def color_family_of(self, set_id: str) -> str:
        """Give the color family of a person, or the shared one for a larger set."""
        for person in self.people:
            if person.person_id == set_id:
                return person.color_family
        return SHARED_FAMILY


def _same_letters(name: str) -> str:
    """Write a name so that capitals make no difference when names are compared."""
    return name.casefold()


# --- Reading ---------------------------------------------------------------------


def read_household(connection: sqlite3.Connection) -> Household:
    """Read the people and their sets.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The household as it is now.
    """
    person_rows = connection.execute(
        "SELECT person_id, name, color_family FROM people ORDER BY position"
    ).fetchall()
    member_rows = connection.execute(
        "SELECT member.set_id, member.person_id FROM person_set_members AS member"
        " JOIN people ON people.person_id = member.person_id"
        " ORDER BY member.set_id, people.position"
    ).fetchall()

    members: dict[str, tuple[str, ...]] = {}
    for set_id, person_id in member_rows:
        members[set_id] = (*members.get(set_id, ()), person_id)
    return Household(tuple(Person(*row) for row in person_rows), members)


def _count_belongings(
    connection: sqlite3.Connection, set_ids: Collection[str]
) -> Belongings:
    """Count what belongs to any of these sets of people."""
    accounts = connection.execute("SELECT owner FROM accounts").fetchall()
    stays = connection.execute("SELECT person FROM stays").fetchall()
    flights = connection.execute("SELECT travelers FROM flights").fetchall()
    marks = connection.execute("SELECT gift_for, sent_to FROM brokerage_marks")
    estimates = connection.execute(
        "SELECT person_id, for_people FROM outside_estimates"
    )
    return Belongings(
        *(
            sum(1 for row in rows if not set(row).isdisjoint(set_ids))
            for rows in (accounts, stays, flights)
        ),
        corrections=_count_corrections(connection, set_ids),
        marks=sum(1 for row in marks if not set(row).isdisjoint(set_ids)),
        estimates=sum(1 for row in estimates if not set(row).isdisjoint(set_ids)),
    )


def _count_corrections(connection: sqlite3.Connection, set_ids: Collection[str]) -> int:
    """Count the transactions in which somebody chose one of these sets by hand."""
    rows = connection.execute(
        "SELECT transaction_id, paid_by, funded_by, for_people, gift_for FROM overrides"
        " UNION ALL"
        " SELECT parent_transaction_id, NULL, NULL, for_people, NULL"
        " FROM transaction_splits"
    )
    # A transaction counts once, also when several fields or pieces name such a set.
    found = {
        transaction_id
        for transaction_id, *chosen in rows
        if not set(chosen).isdisjoint(set_ids)
    }
    return len(found)


def read_belongings(connection: sqlite3.Connection, person_id: str) -> Belongings:
    """Count what belongs to somebody, alone or together with others.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Whom it is about.

    Returns:
        The counts. Somebody can only be removed when all are zero.
    """
    members = read_household(connection).members
    return _count_belongings(
        connection, [set_id for set_id in members if person_id in members[set_id]]
    )


def read_shared_by(
    connection: sqlite3.Connection, person_ids: Collection[str]
) -> Belongings:
    """Count what belongs to exactly these people together.

    Args:
        connection: An open connection from `db.connect()`.
        person_ids: The ids of the people.

    Returns:
        The counts, all zero when they have no set together.
    """
    set_id = read_household(connection).set_of(person_ids)
    return _count_belongings(connection, [] if set_id is None else [set_id])


# --- Colors ----------------------------------------------------------------------


def free_color(household: Household) -> str:
    """Suggest a color for somebody new.

    Args:
        household: The people who are there already.

    Returns:
        The first of `SUGGESTED_COLORS` that nobody has, else grey.
    """
    used = {person.color_family for person in household.people}
    for family in SUGGESTED_COLORS:
        if family not in used:
            return family
    return GREY_FAMILY


def color_after(
    household: Household, person_id: str | None, color_family: str
) -> ColorMove | None:
    """Work out who gets another color when somebody takes one.

    The sentence shown before saving and the saving itself both ask here, so they
    cannot disagree.

    Args:
        household: The people as they are now.
        person_id: Who takes the color, or None for somebody new.
        color_family: The color they take.

    Returns:
        The person who had it, with the color they get: the taker's old one. Somebody
        new has no old one, and "moved out" is none, so then it is the first free one.
        None when nobody else changes, which is always so for grey.
    """
    if color_family == GREY_FAMILY:
        return None
    for person in household.people:
        if person.color_family != color_family or person.person_id == person_id:
            continue
        if person_id is None or household.has_moved_out(person_id):
            return ColorMove(person.person_id, free_color(household))
        return ColorMove(person.person_id, household.color_family_of(person_id))
    return None


def _store_color(
    connection: sqlite3.Connection, person_id: str, color_family: str
) -> None:
    """Write one person's color, inside the caller's transaction."""
    connection.execute(
        "UPDATE people SET color_family = ? WHERE person_id = ?",
        (color_family, person_id),
    )


# --- Changing --------------------------------------------------------------------


def checked_name(name: str, other_names: Sequence[str]) -> str:
    """Tidy the spaces of a name, and refuse one that cannot be used.

    Args:
        name: The name as typed.
        other_names: The names of the other people.

    Returns:
        The name as it is stored.

    Raises:
        PeopleError: If it is empty, too long, or somebody else has it.
    """
    tidy_name = " ".join(name.split())
    if not tidy_name:
        raise PeopleError(EMPTY_NAME_MESSAGE)
    if len(tidy_name) > LONGEST_NAME:
        raise PeopleError(LONG_NAME_MESSAGE)
    if _same_letters(tidy_name) in [_same_letters(other) for other in other_names]:
        raise PeopleError(USED_NAME_MESSAGE)
    return tidy_name


def _checked_newcomers(newcomers: Sequence[Newcomer]) -> list[Person]:
    """Check a new household as a whole, and give ids to those without one."""
    if not newcomers:
        raise PeopleError(NO_PEOPLE_MESSAGE)
    found: list[Person] = []
    for number, newcomer in enumerate(newcomers, start=1):
        name = checked_name(newcomer.name, [person.name for person in found])
        if newcomer.color_family not in COLOR_FAMILIES:
            raise PeopleError(UNKNOWN_COLOR_MESSAGE)
        person_id = newcomer.person_id
        if person_id is None:
            person_id = f"p{number}"
        is_used = person_id in [person.person_id for person in found]
        if not person_id or ID_JOINER in person_id or is_used:
            raise PeopleError(WRONG_ID_MESSAGE)
        found.append(Person(person_id, name, newcomer.color_family))
    return found


def can_start_household(connection: sqlite3.Connection) -> bool:
    """Say whether the people may still be replaced.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        True while there is no account, no stay and no flight.
    """
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM accounts)"
        " OR EXISTS (SELECT 1 FROM stays) OR EXISTS (SELECT 1 FROM flights)"
    ).fetchone()
    return not row[0]


def start_household(
    connection: sqlite3.Connection, newcomers: Sequence[Newcomer]
) -> Household:
    """Replace the people of a database that holds nothing of theirs yet.

    Args:
        connection: An open connection from `db.connect()`.
        newcomers: The people, in their order.

    Returns:
        The new household, with a set for each person and one of everybody.

    Raises:
        PeopleError: If somebody cannot be added as given, or there is an account, a
            stay or a flight. Nothing is stored then.
    """
    persons = _checked_newcomers(newcomers)
    with db.write_transaction(connection):
        # Asked inside the transaction, so that nothing can be added in between.
        if not can_start_household(connection):
            raise PeopleError(IN_USE_MESSAGE)
        # The list of who everybody was points to a set, so it goes first.
        everybody.store(connection, [])
        connection.execute("DELETE FROM person_set_members")
        connection.execute("DELETE FROM person_sets")
        connection.execute("DELETE FROM people")
        # The database itself gives each person a set of their own (a trigger).
        connection.executemany(
            "INSERT INTO people (person_id, name, color_family, position)"
            " VALUES (?, ?, ?, ?)",
            [
                (person.person_id, person.name, person.color_family, position)
                for position, person in enumerate(persons, start=1)
            ],
        )
        if len(persons) > 1:
            _add_set(connection, [person.person_id for person in persons])
        _start_new_everybody(connection)
    return read_household(connection)


def _start_new_everybody(connection: sqlite3.Connection) -> None:
    """Let the costs stored from now on be for everybody who has not moved out.

    Every change of who is there ends with this, inside its own transaction.
    """
    those_here = read_household(connection).starting_ids
    everybody.start_new_everybody(connection, ensure_set(connection, those_here))


def _add_set(connection: sqlite3.Connection, person_ids: Sequence[str]) -> None:
    """Store a set of several people, inside the caller's transaction."""
    set_id = ID_JOINER.join(person_ids)
    connection.execute("INSERT INTO person_sets (set_id) VALUES (?)", (set_id,))
    connection.executemany(
        "INSERT INTO person_set_members (set_id, person_id) VALUES (?, ?)",
        [(set_id, person_id) for person_id in person_ids],
    )


def can_compare_people(household: Household) -> bool:
    """Say whether there is anybody to compare: two or more people in the household.

    This is the one place that decides it. Everything about whose money it is (charts,
    switches, columns, fields of forms) asks here, and one person sees none of it.

    Args:
        household: The people.

    Returns:
        True from two people on. Somebody who has moved out counts too: their money is
        still in every total, so the app goes on saying whose it is.
    """
    return len(household.people) >= FEWEST_TO_COMPARE


def has_starting_name(household: Household) -> bool:
    """Say whether the first person was never given a name.

    Args:
        household: The people.

    Returns:
        True while they are called what a new database calls them. The app then shows an
        empty box instead of that word.
    """
    return household.people[0].name == STARTING_NAME


def people_or_only_one(
    household: Household, chosen: Collection[str]
) -> tuple[str, ...]:
    """Give the chosen people, or the only person when nobody was chosen.

    With one person no form asks whose an account or a stay is. What saves it asks here,
    so that the answer does not depend on a hidden box in the browser.

    Args:
        household: The people.
        chosen: The ids of the people somebody chose; it may be empty.

    Returns:
        The chosen people. With two or more people nobody is filled in: an empty choice
        stays empty, and the caller refuses it.
    """
    if chosen or can_compare_people(household):
        return tuple(chosen)
    return household.person_ids


def can_tick_people(household: Household) -> bool:
    """Say whether several people are chosen with a tick box each instead of a menu.

    Args:
        household: The people.

    Returns:
        True from three people on. A menu with every possible group would be too long.
    """
    return len(household.people) >= FEWEST_FOR_BOXES


def choose_somebody_text(
    household: Household, menu_text: str, boxes_text: str = TICK_SOMEBODY_MESSAGE
) -> str:
    """Say that somebody has to be chosen for an account, a stay or a flight.

    Args:
        household: The people.
        menu_text: What to say when there is a menu, so with two people.
        boxes_text: What to say when there is a tick box per person.

    Returns:
        The sentence that fits.
    """
    return boxes_text if can_tick_people(household) else menu_text


def ensure_set(connection: sqlite3.Connection, person_ids: Collection[str]) -> str:
    """Give the set with exactly these people, and make it if it is missing.

    Call this inside the transaction that stores what the set is for. Then a change
    that is refused leaves no set behind.

    Args:
        connection: A connection with an open transaction.
        person_ids: One or more people, in any order.

    Returns:
        The id of the set.

    Raises:
        PeopleError: If nobody is named, or somebody who is not in the household.
    """
    if not person_ids:
        raise PeopleError(NOBODY_CHOSEN_MESSAGE)
    household = read_household(connection)
    for person_id in person_ids:
        _require_person(household, person_id)
    found = household.set_of(person_ids)
    if found is not None:
        return found
    in_order = in_fixed_order(set(person_ids))
    _add_set(connection, in_order)
    return ID_JOINER.join(in_order)


def _require_person(household: Household, person_id: object) -> None:
    """Refuse an id that is no single person's."""
    if person_id not in household.person_ids:
        raise PeopleError(UNKNOWN_PERSON_MESSAGE)


def _next_position(connection: sqlite3.Connection) -> int:
    """Give a place in the order after everybody."""
    row = connection.execute("SELECT coalesce(max(position), 0) + 1 FROM people")
    return row.fetchone()[0]


def _next_person_id(household: Household) -> str:
    """Make an id for somebody new, above all others.

    The number is also at least the number of people there will be. So a household
    whose first two people have other ids goes on with `p3`.
    """
    numbers = [len(household.people)]
    for person_id in household.person_ids:
        numbered = NUMBERED_ID.fullmatch(person_id)
        if numbered:
            numbers.append(int(numbered[1]))
    return f"p{max(numbers) + 1}"


def add_person(connection: sqlite3.Connection, name: str, color_family: str) -> Added:
    """Add somebody to the household, last in the order.

    Nothing that exists changes hands: what everybody shared until now still belongs to
    the same people, and old costs stay for those who were there. Only the new set of
    everybody holds the new person, for the costs that are stored from now on.

    Args:
        connection: An open connection from `db.connect()`.
        name: The name as typed.
        color_family: One of `COLOR_FAMILIES`, also one that somebody has.

    Returns:
        The new id, and who got another color for it.

    Raises:
        PeopleError: If the name or the color cannot be used. Nothing is stored then.
    """
    with db.write_transaction(connection):
        household = read_household(connection)
        tidy_name = checked_name(name, [person.name for person in household.people])
        if color_family not in COLOR_FAMILIES:
            raise PeopleError(UNKNOWN_COLOR_MESSAGE)
        move = color_after(household, None, color_family)
        if move is not None:
            _store_color(connection, move.person_id, move.color_family)
        person_id = _next_person_id(household)
        connection.execute(
            "INSERT INTO people (person_id, name, color_family, position)"
            " VALUES (?, ?, ?, ?)",
            (person_id, tidy_name, color_family, _next_position(connection)),
        )
        ensure_set(connection, (*household.person_ids, person_id))
        _start_new_everybody(connection)
    return Added(person_id, move)


def remove_person(connection: sqlite3.Connection, person_id: str) -> int:
    """Take somebody out of the household to whom nothing belongs.

    This is for somebody who was added by mistake. Costs that were stored meanwhile were
    for everybody, so for them too. Those costs are for the others afterwards.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Whom to remove.

    Returns:
        How many costs were for them too, and are now for the others.

    Raises:
        PeopleError: If something belongs to them, alone or with others, or nobody would
            be left who has not moved out. Nothing is stored then.
    """
    with db.write_transaction(connection):
        household = read_household(connection)
        _require_person(household, person_id)
        if not household.may_leave(person_id):
            raise PeopleError(LAST_ONE_MESSAGE)
        if read_belongings(connection, person_id):
            raise PeopleError(STILL_NEEDED_MESSAGE)
        costs_changed = everybody.count_costs_for(connection, person_id)
        _take_out_of_everybody(connection, household, person_id)
        _delete_person(connection, household, person_id)
        # "Everybody" are now those who are left. They may share nothing yet.
        those_left = [one for one in household.person_ids if one != person_id]
        ensure_set(connection, those_left)
    return costs_changed


def _take_out_of_everybody(
    connection: sqlite3.Connection, household: Household, person_id: str
) -> None:
    """Take somebody out of every line of who everybody was."""
    lines = []
    for number, set_id in everybody.read_everybodies(connection):
        others = [one for one in household.members[set_id] if one != person_id]
        # Somebody who was there alone leaves nobody. Then the line before goes on.
        if others:
            lines.append((number, ensure_set(connection, others)))
    if not lines:
        others = [one for one in household.starting_ids if one != person_id]
        lines.append((everybody.FIRST_NUMBER, ensure_set(connection, others)))
    everybody.store(connection, lines)


def _delete_person(
    connection: sqlite3.Connection, household: Household, person_id: str
) -> None:
    """Delete a person, their own set and every larger one with them in it."""
    for set_id, members in household.members.items():
        if person_id not in members:
            continue
        connection.execute("DELETE FROM person_set_members WHERE set_id = ?", (set_id,))
        connection.execute("DELETE FROM person_sets WHERE set_id = ?", (set_id,))
    connection.execute("DELETE FROM people WHERE person_id = ?", (person_id,))


def choose_color(
    connection: sqlite3.Connection, person_id: str, color_family: str
) -> ColorMove | None:
    """Give somebody a color. For somebody who has moved out, this undoes the mark.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Who gets the color.
        color_family: One of `COLOR_FAMILIES`, also one that somebody has.

    Returns:
        Who got another color for it, or None.

    Raises:
        PeopleError: If there is no such person or color. Nothing is stored then.
    """
    with db.write_transaction(connection):
        return _take_color(connection, person_id, color_family)


def _take_color(
    connection: sqlite3.Connection, person_id: str, color_family: str
) -> ColorMove | None:
    """Do what `choose_color` says, inside the caller's transaction."""
    household = read_household(connection)
    _require_person(household, person_id)
    if color_family not in COLOR_FAMILIES:
        raise PeopleError(UNKNOWN_COLOR_MESSAGE)
    move = color_after(household, person_id, color_family)
    if move is not None:
        _store_color(connection, move.person_id, move.color_family)
    _store_color(connection, person_id, color_family)
    if household.has_moved_out(person_id):
        # The color takes the mark away, so they are part of everybody again.
        _start_new_everybody(connection)
    return move


def move_person(connection: sqlite3.Connection, person_id: str, step: int) -> None:
    """Move somebody one place up or down in the order.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Whom to move.
        step: -1 for up, 1 for down. At the end of the list nothing happens.

    Raises:
        ValueError: If the step is another number.
        PeopleError: If there is no such person.
    """
    if step not in (-1, 1):
        raise ValueError("a person moves one place up (-1) or down (1)")
    with db.write_transaction(connection):
        in_order = read_household(connection).person_ids
        if person_id not in in_order:
            raise PeopleError(UNKNOWN_PERSON_MESSAGE)
        new_place = in_order.index(person_id) + step
        if 0 <= new_place < len(in_order):
            _swap_positions(connection, person_id, in_order[new_place])


def _swap_positions(
    connection: sqlite3.Connection, first_id: str, second_id: str
) -> None:
    """Exchange two people's places, inside the caller's transaction."""
    positions = dict(
        connection.execute("SELECT person_id, position FROM people").fetchall()
    )
    # No two people may have the same place, not even for a moment. So the first one
    # waits after everybody while the second one moves.
    for person_id, position in (
        (first_id, _next_position(connection)),
        (second_id, positions[first_id]),
        (first_id, positions[second_id]),
    ):
        connection.execute(
            "UPDATE people SET position = ? WHERE person_id = ?", (position, person_id)
        )


def mark_moved_out(connection: sqlite3.Connection, person_id: str) -> None:
    """Mark somebody as moved out: dark grey, and last in the order.

    Everything of theirs stays, and old costs stay for them too. Costs that are stored
    from now on are for the others. Their color is free for somebody else, and choosing
    one for them again (`choose_color`) takes the mark away.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Who has moved out.

    Raises:
        PeopleError: If they are marked already, or nobody would be left who has not
            moved out. Nothing is stored then.
    """
    with db.write_transaction(connection):
        household = read_household(connection)
        _require_person(household, person_id)
        if household.has_moved_out(person_id):
            raise PeopleError(ALREADY_MOVED_OUT_MESSAGE)
        if not household.may_leave(person_id):
            raise PeopleError(LAST_ONE_MESSAGE)
        connection.execute(
            "UPDATE people SET color_family = ?, position = ? WHERE person_id = ?",
            (MOVED_OUT_FAMILY, _next_position(connection), person_id),
        )
        _start_new_everybody(connection)


def rename_people(connection: sqlite3.Connection, names: Mapping[str, str]) -> None:
    """Give one or more people another name, all at once or not at all.

    Two people can also swap their names, which would not work one after the other: for
    a moment both would have the same one.

    Args:
        connection: An open connection from `db.connect()`.
        names: Person id -> the new name. Whoever is not in it keeps theirs.

    Raises:
        PeopleError: If a name is empty or too long, two people would have the same, or
            nobody has an id. Nothing is stored then.
    """
    with db.write_transaction(connection):
        _store_names(connection, names)


def _store_names(connection: sqlite3.Connection, names: Mapping[str, str]) -> None:
    """Do what `rename_people` says, inside the caller's transaction."""
    household = read_household(connection)
    if set(names) - set(household.person_ids):
        raise PeopleError(UNKNOWN_PERSON_MESSAGE)
    final_names: dict[str, str] = {}
    for person in household.people:
        name = names.get(person.person_id, person.name)
        final_names[person.person_id] = checked_name(name, [*final_names.values()])
    # First a name that nobody can type (it begins with a new line), so that no two
    # are the same while they change one by one.
    connection.execute("UPDATE people SET name = char(10) || person_id")
    connection.executemany(
        "UPDATE people SET name = ? WHERE person_id = ?",
        [(name, person_id) for person_id, name in final_names.items()],
    )


def rename_person(connection: sqlite3.Connection, person_id: str, name: str) -> None:
    """Give one person another name.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Whose name it is.
        name: The new name.

    Raises:
        PeopleError: If the name is empty, too long or somebody else's, or nobody has
            this id. Nothing is stored then.
    """
    rename_people(connection, {person_id: name})


def save_person(
    connection: sqlite3.Connection, person_id: str, name: str, color_family: str | None
) -> ColorMove | None:
    """Store a person's name and color together, or neither of them.

    Args:
        connection: An open connection from `db.connect()`.
        person_id: Whom it is about.
        name: The name as typed.
        color_family: The new color, or None to leave it as it is. Then somebody who has
            moved out stays marked.

    Returns:
        Who got another color for it, or None.

    Raises:
        PeopleError: If the name or the color cannot be used, or there is no such
            person. Nothing is stored then.
    """
    with db.write_transaction(connection):
        _store_names(connection, {person_id: name})
        if color_family is None:
            return None
        return _take_color(connection, person_id, color_family)
