"""Tests for finance/map_math.py (invented dates and amounts only)."""

import datetime
import itertools

import household
import pytest
from household import THREE, TWO

from finance import map_math, people
from finance.map_math import (
    EVERYONE,
    StayPeriod,
    days_at_place,
    person_share_cents,
    weekly_average_cents,
)

TODAY = datetime.date(2026, 10, 30)
RANGE_START = datetime.date(2025, 1, 1)
RANGE_END = datetime.date(2025, 12, 31)


def day(month: int, number: int, year: int = 2025) -> datetime.date:
    """Build a date to keep the test lines short."""
    return datetime.date(year, month, number)


def count_days(stays: list[StayPeriod], person: str = EVERYONE) -> int:
    """Count days over the whole of 2025."""
    return len(days_at_place(stays, RANGE_START, RANGE_END, person, TODAY, TWO))


def test_first_and_last_days_count() -> None:
    """Check: a stay from the 1st to the 14th is 14 days."""
    assert count_days([StayPeriod("p1", day(3, 1), day(3, 14))]) == 14


def test_clips_to_selected_dates() -> None:
    """Check: only days inside the range count."""
    stay = StayPeriod("p1", day(12, 25), datetime.date(2026, 1, 10))
    assert count_days([stay]) == 7
    early = StayPeriod("p1", datetime.date(2024, 12, 30), day(1, 2))
    assert count_days([early]) == 2


def test_open_stay_runs_to_range_end_when_earlier_than_today() -> None:
    """Check: an open stay stops at the range's end if that is before today."""
    assert count_days([StayPeriod("p1", day(12, 1))]) == 31


def test_open_stay_runs_to_today_when_earlier_than_range_end() -> None:
    """Check: an open stay stops at today if that is before the range's end."""
    stays = [StayPeriod("p1", datetime.date(2026, 10, 20))]
    result = days_at_place(
        stays, RANGE_START, datetime.date(2026, 12, 31), "p1", TODAY, TWO
    )
    assert len(result) == 11


def test_open_stay_starting_after_today_gives_nothing() -> None:
    """Check: a future open stay counts no days."""
    stays = [StayPeriod("p1", datetime.date(2026, 11, 5))]
    result = days_at_place(
        stays, RANGE_START, datetime.date(2026, 12, 31), "p1", TODAY, TWO
    )
    assert result == set()


def test_person_counts_own_and_shared_stays_only() -> None:
    """Check: p1 counts p1 and p1+p2 stays, not p2 stays."""
    stays = [
        StayPeriod("p1", day(1, 1), day(1, 2)),
        StayPeriod("p2", day(2, 1), day(2, 4)),
        StayPeriod("p1+p2", day(3, 1), day(3, 8)),
    ]
    assert count_days(stays, "p1") == 2 + 8
    assert count_days(stays, "p2") == 4 + 8
    assert count_days(stays, EVERYONE) == 2 + 4 + 8


def test_everyone_counts_each_date_once() -> None:
    """Check: days 1 to 10 plus days 5 to 15 gives 15."""
    stays = [
        StayPeriod("p1", day(6, 1), day(6, 10)),
        StayPeriod("p2", day(6, 5), day(6, 15)),
    ]
    assert count_days(stays) == 15


def test_two_stays_in_one_group_count_a_shared_date_once() -> None:
    """Check: stays that touch on one date do not count it twice."""
    stays = [
        StayPeriod("p1", day(6, 1), day(6, 5)),
        StayPeriod("p1", day(6, 5), day(6, 8)),
    ]
    assert count_days(stays, "p1") == 8


def test_weekly_average_examples() -> None:
    """Check: simple averages, no days, and rounding."""
    assert weekly_average_cents(100000, 14) == 50000
    assert weekly_average_cents(100000, 0) is None


def test_weekly_average_rounds_half_away_from_zero() -> None:
    """Check: 5 cents over 14 days is 2.5 per week, which becomes 3 (and -3)."""
    assert weekly_average_cents(5, 14) == 3
    assert weekly_average_cents(-5, 14) == -3


def test_weekly_average_negative_spend_stays_negative() -> None:
    """Check: a net refund gives a negative average."""
    assert weekly_average_cents(-70000, 7) == -70000


def test_shared_flight_whole_cost_under_everyone() -> None:
    """Check: everyone sees the whole cost of a p1+p2 flight."""
    assert person_share_cents(84001, "p1+p2", EVERYONE, TWO) == 84001


@pytest.mark.parametrize("whole_cost", [84001, -84001, 0, 1, -1])
def test_halves_add_up_exactly(whole_cost: int) -> None:
    """Check: p1 plus p2 equals the whole cost, with the extra cent to p1."""
    p1_share = person_share_cents(whole_cost, "p1+p2", "p1", TWO)
    p2_share = person_share_cents(whole_cost, "p1+p2", "p2", TWO)
    assert p1_share is not None
    assert p2_share is not None
    assert p1_share + p2_share == whole_cost
    # p1's share is never smaller in size than p2's, and differs by at most 1.
    assert abs(p1_share) - abs(p2_share) in (0, 1)


def test_odd_cent_goes_to_p1() -> None:
    """Check: p1 gets the extra cent, for positive and negative costs."""
    assert person_share_cents(84001, "p1+p2", "p1", TWO) == 42001
    assert person_share_cents(84001, "p1+p2", "p2", TWO) == 42000
    assert person_share_cents(-84001, "p1+p2", "p1", TWO) == -42001
    assert person_share_cents(-84001, "p1+p2", "p2", TWO) == -42000


def test_single_traveler_flight() -> None:
    """Check: a p2 flight shows whole under everyone and p2, hidden under p1."""
    assert person_share_cents(50000, "p2", EVERYONE, TWO) == 50000
    assert person_share_cents(50000, "p2", "p2", TWO) == 50000
    assert person_share_cents(50000, "p2", "p1", TWO) is None


@pytest.mark.parametrize("person", [EVERYONE, "p1", "p2"])
def test_missing_cost_stays_none(person: str) -> None:
    """Check: no known cost gives no share."""
    assert person_share_cents(None, "p1+p2", person, TWO) is None


def test_constants_and_no_queries_import() -> None:
    """Check: level names exist and the module does not import queries."""
    assert map_math.LEVEL_CITY != map_math.LEVEL_COUNTRY
    assert not hasattr(map_math, "queries")


def test_a_flight_of_three_is_split_in_their_order() -> None:
    """Check: 100.00 for three is 33.34, 33.33 and 33.33."""
    shares = [
        person_share_cents(10000, "p1+p2+p3", one, THREE) for one in ("p1", "p2", "p3")
    ]
    assert shares == [3334, 3333, 3333]
    two_over = [
        person_share_cents(200, "p1+p2+p3", one, THREE) for one in ("p1", "p2", "p3")
    ]
    assert two_over == [67, 67, 66]


def test_a_flight_of_two_among_three() -> None:
    """Check: the third person has no part in it."""
    shares = [
        person_share_cents(101, "p2+p3", one, THREE) for one in ("p1", "p2", "p3")
    ]
    assert shares == [None, 51, 50]
    assert person_share_cents(101, "p2+p3", EVERYONE, THREE) == 101


@pytest.mark.parametrize(
    "shown_order", list(itertools.permutations(("p1", "p2", "p3")))
)
def test_the_shown_order_moves_no_cent(shown_order: tuple[str, ...]) -> None:
    """Check: whoever stands first on screen, the shares are the same."""
    names = {"p1": "Kira", "p2": "Lennox", "p3": "Tarek"}
    three = household.of(*[names[one] for one in shown_order], ids=shown_order)
    everybody = "+".join(shown_order)
    shares = {
        cents: [person_share_cents(cents, everybody, one, three) for one in names]
        for cents in (10000, 200, -10000)
    }
    assert shares == {
        10000: [3334, 3333, 3333],
        200: [67, 67, 66],
        -10000: [-3334, -3333, -3333],
    }


def test_odd_cents_of_eleven_people() -> None:
    """Check: p10 and p11 come after p9, not after p1."""
    ids = tuple(f"p{number}" for number in range(1, 12))
    shown = ids[::-1]
    persons = tuple(people.Person(one, one, "grey") for one in shown)
    eleven = people.Household(persons, {"all": shown})
    shares = [person_share_cents(1103, "all", one, eleven) for one in ids]
    assert shares == [101, 101, 101] + [100] * 8


def test_days_of_three_people() -> None:
    """Check: a stay counts for whoever is in it, and a date counts once."""
    stays = [
        StayPeriod("p1+p2", day(1, 1), day(1, 5)),
        StayPeriod("p1+p2+p3", day(1, 4), day(1, 8)),
        StayPeriod("p3", day(1, 20), day(1, 20)),
    ]
    days = {
        person: len(days_at_place(stays, RANGE_START, RANGE_END, person, TODAY, THREE))
        for person in ("p1", "p2", "p3", EVERYONE)
    }
    assert days == {"p1": 8, "p2": 8, "p3": 6, EVERYONE: 9}
