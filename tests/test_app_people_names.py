"""Tests for the words the screens use for people. All names are invented."""

import pytest
from household import THREE, TWO, of

from app.components import people_names
from finance import people

# Two people whose names start alike, and one whose name is part of another.
ALIKE = of("Ana", "Andy", "An")


@pytest.mark.parametrize(
    ("names", "phrase"),
    [
        (["Ana"], "Ana"),
        (["Ana", "Ben"], "Ana and Ben"),
        (["Ana", "Ben", "Cem"], "Ana, Ben and Cem"),
    ],
)
def test_names_become_one_phrase(names: list[str], phrase: str) -> None:
    """Check: a comma only from three names on."""
    assert people.join_names(names) == phrase


@pytest.mark.parametrize("household", [of("Kira"), TWO, THREE, ALIKE])
def test_each_label_of_a_flight_leads_back_to_its_people(household: object) -> None:
    """Check: every offered label is different and means one set of people."""
    options = people_names.traveler_options(household)
    labels = [option["label"] for option in options]

    assert len(set(labels)) == len(labels)
    for option in options:
        found = people_names.traveler_from_label(household, option["label"])
        assert found == option["value"]


def test_a_joint_account_says_whose_it_is() -> None:
    """Check: two groups of accounts never have the same heading."""
    assert people_names.owner_name(TWO, "p1+p2") == "Joint: Kira and Lennox"
    assert people_names.owner_name(THREE, "p1+p2+p3") == "Joint: Kira, Lennox and Tarek"
    assert people_names.owner_name(THREE, "p1+p2") == "Joint: Kira and Lennox"
    assert people_names.owner_name(THREE, "p1") == "Kira"
    assert people_names.owner_name(THREE, "nobody") == "nobody"


@pytest.mark.parametrize("label", [None, "", "Just Nobody", "An"])
def test_an_unknown_label_is_nobody(label: str | None) -> None:
    """Check: a label is looked up as a whole, never by its first letters."""
    assert people_names.traveler_from_label(ALIKE, label) is None


def test_the_browser_gets_every_name_and_single_people_in_order() -> None:
    """Check: the drop-downs offer single people; a cell may hold a set of several."""
    context = people_names.grid_context(THREE)

    assert [person_id for person_id, _name in context["people"]] == ["p1", "p2", "p3"]
    assert set(context["names"]) == set(THREE.members)
