"""Tests for matching arriving rows with deleted ones, without a database.

`match_arrivals` gets three plain lists and says which new row looks like which stored
one. Everything here is invented.
"""

import datetime

from finance import deleted_copies, duplicates

DAY = datetime.date(2026, 3, 10)


def days_later(days: int) -> datetime.date:
    """Helper: a day before or after 10 March."""
    return DAY + datetime.timedelta(days=days)


def arriving(
    position: int, days: int = 0, cents: int = -450, booked: int | None = None
) -> duplicates.NewRow:
    """Helper: a new row, with its booking day when `booked` is given."""
    booked_on = None if booked is None else days_later(booked)
    return duplicates.NewRow(position, days_later(days), cents, "USD", booked_on)


def live(number: int, days: int = 0, cents: int = -450) -> duplicates.Partner:
    """Helper: a stored row that counts."""
    return duplicates.Partner(number, days_later(days), cents, "USD")


def gone(number: int, days: int = 0, cents: int = -450) -> duplicates.Partner:
    """Helper: a row the user deleted."""
    return duplicates.Partner(number, days_later(days), cents, "USD", is_deleted=True)


def match(
    new_rows: list[duplicates.NewRow],
    live_rows: list[duplicates.Partner],
    deleted_rows: list[duplicates.Partner],
) -> tuple[dict[int, int], dict[int, int]]:
    """Helper: the two answers, possible duplicates first and copies second."""
    found = deleted_copies.match_arrivals(new_rows, live_rows, deleted_rows)
    return found.duplicates, found.copies


def test_a_row_like_a_deleted_one_is_a_copy() -> None:
    """Check: the plain case, and nothing without arrivals."""
    assert match([arriving(0, 2)], [], [gone(7)]) == ({}, {0: 7})
    assert match([], [live(1)], [gone(7)]) == ({}, {})


def test_five_days_fit_and_six_do_not() -> None:
    """Check: in both directions."""
    for days in (5, -5):
        assert match([arriving(0, days)], [], [gone(7)]) == ({}, {0: 7})
    for days in (6, -6):
        assert match([arriving(0, days)], [], [gone(7)]) == ({}, {})


def test_the_booking_day_fits_too() -> None:
    """Check: a purchase 8 days away that was booked 3 days away."""
    assert match([arriving(0, -8)], [], [gone(7)]) == ({}, {})
    assert match([arriving(0, -8, booked=-3)], [], [gone(7)]) == ({}, {0: 7})


def test_another_amount_is_no_copy() -> None:
    """Check: one cent more, and the other direction."""
    for cents in (-451, 450):
        assert match([arriving(0, 0, cents)], [], [gone(7)]) == ({}, {})


def test_the_nearest_date_wins_and_at_the_same_distance_the_row_that_counts() -> None:
    """Check: whichever row has the smaller number."""
    for live_id, gone_id in ((1, 2), (2, 1)):
        nearer_gone = match([arriving(0)], [live(live_id, 1)], [gone(gone_id)])
        assert nearer_gone == ({}, {0: gone_id})
        nearer_live = match([arriving(0)], [live(live_id)], [gone(gone_id, 1)])
        assert nearer_live == ({0: live_id}, {})
        same = match([arriving(0)], [live(live_id, 1)], [gone(gone_id, -1)])
        assert same == ({0: live_id}, {})


def test_each_deleted_row_holds_back_one_arrival() -> None:
    """Check: two and two, one and two, and one of each kind."""
    two = [arriving(0), arriving(1, 1)]
    assert match(two, [], [gone(7), gone(8, 1)]) == ({}, {0: 7, 1: 8})
    assert match(two, [], [gone(7)]) == ({}, {0: 7})
    assert match(two, [live(1)], [gone(7, 1)]) == ({0: 1}, {1: 7})


def test_without_deleted_rows_the_answer_is_the_one_of_before() -> None:
    """Check: for the matching, over many small lists in all orders."""
    for shift in range(-6, 7):
        new_rows = [arriving(0), arriving(1, shift, booked=2), arriving(2, 3)]
        partners = [live(1, shift), live(2, 1), live(3, -4)]
        before = duplicates.pair_new_rows(new_rows, partners)
        assert match(new_rows, partners, []) == (before, {})


def test_a_row_that_counts_on_the_booking_day_wins() -> None:
    """Check: it is nearer than the deleted one, though not by the day of purchase."""
    booked = arriving(0, 0, booked=2)
    assert match([booked], [live(1, 2)], [gone(7, 1)]) == ({0: 1}, {})
    assert match([booked], [live(1, 5)], [gone(7, 1)]) == ({}, {0: 7})
