"""Tests for `finance/sign_history.py`: which stars go away once a check has passed.

A savings account comes first. All balances are invented.
"""

import pytest

from finance.sign_history import LinkNow, SavedBalance, proven_balances

SIMPLEFIN = "simplefin"
ENABLE_BANKING = "enable_banking"
LINKED = LinkNow(SIMPLEFIN, "2026-12-01T06:00:00+00:00", is_refused=False)


def at(day: int) -> str:
    """Write a stored time on a day of December 2026."""
    return f"2026-12-{day:02d}T06:00:00+00:00"


def saved(
    day: int,
    cents: int,
    proven: bool = False,
    account_type: str | None = "savings",
    service: str = SIMPLEFIN,
    is_brokerage: bool = False,
) -> SavedBalance:
    """Build a balance saved on a day of December; its number is the day."""
    return SavedBalance(
        day, 1, account_type, is_brokerage, service, at(day), cents, proven
    )


def proven_days(
    balances: list[SavedBalance],
    link: LinkNow | None = LINKED,
    refused_on: tuple[int, ...] = (),
) -> set[int]:
    """Give the days whose balance has no star."""
    links = {} if link is None else {1: link}
    return proven_balances(balances, links, {1: [at(day) for day in refused_on]})


def test_p1_savings() -> None:
    """Dec 18 loses its star; Dec 20, below zero, keeps it."""
    balances = [saved(18, 100_000), saved(20, -2_000), saved(24, 120_000, proven=True)]

    assert proven_days(balances) == {18, 24}


def test_a_later_waiting_balance_keeps_its_star() -> None:
    """A sync that could not compare rows waits for the next one that can."""
    balances = [saved(18, 100, proven=True), saved(20, 100)]

    assert proven_days(balances) == {18}
    assert proven_days([*balances, saved(22, 100, proven=True)]) == {18, 20, 22}


def test_an_account_linked_anew_gets_no_benefit_from_the_earlier_check() -> None:
    """Only a check since the last linking speaks for it."""
    linked_anew = LinkNow(SIMPLEFIN, at(22), is_refused=False)
    balances = [saved(18, 100), saved(20, 100, proven=True)]

    assert proven_days(balances, linked_anew) == {20}
    assert proven_days([*balances, saved(24, 100, proven=True)], linked_anew) == {
        18,
        20,
        24,
    }


def test_an_account_that_is_not_linked_keeps_its_stars() -> None:
    """Without a link nobody can say since when the check holds."""
    balances = [saved(18, 100), saved(20, 100, proven=True)]

    assert proven_days(balances, None) == {20}


@pytest.mark.parametrize("refused_on", [18, 19, 22])
def test_a_refusal_since_keeps_the_star(refused_on: int) -> None:
    """Refused in between, or after the check that passed."""
    balances = [saved(18, 100), saved(20, 100, proven=True)]

    assert proven_days(balances, refused_on=(refused_on,)) == {20}


def test_a_refusal_before_the_balance_does_not_matter() -> None:
    """What was wrong before it was saved says nothing about it."""
    balances = [saved(18, 100), saved(20, 100, proven=True)]

    assert proven_days(balances, refused_on=(10,)) == {18, 20}


def test_a_link_that_is_refused_now_clears_nothing() -> None:
    """The link itself says that the signs are wrong."""
    refused = LinkNow(SIMPLEFIN, at(1), is_refused=True)

    assert proven_days([saved(18, 100), saved(20, 100, proven=True)], refused) == {20}


def test_another_service_says_nothing() -> None:
    """Each service reports in its own way."""
    balances = [
        saved(18, 100, service=ENABLE_BANKING),
        saved(20, 100, proven=True),
    ]

    assert proven_days(balances) == {20}


@pytest.mark.parametrize(
    ("waiting", "later"), [(0, 500), (0, -500), (500, 0), (-500, 0), (0, 0)]
)
def test_a_zero_fits_either_sign(waiting: int, later: int) -> None:
    """Zero has no sign that could be wrong."""
    assert proven_days([saved(18, waiting), saved(20, later, proven=True)]) == {18, 20}


@pytest.mark.parametrize("later", [500, 0])
def test_a_brokerage_balance_below_zero_never_loses_its_star(later: int) -> None:
    """Also not through a later zero."""
    balances = [
        saved(18, -500, account_type=None, is_brokerage=True),
        saved(20, later, proven=True, account_type=None, is_brokerage=True),
    ]

    assert proven_days(balances) == {20}


@pytest.mark.parametrize(
    ("service", "is_cleared"), [(ENABLE_BANKING, False), (SIMPLEFIN, True)]
)
def test_a_card_above_zero_from_enable_banking_never_loses_its_star(
    service: str, is_cleared: bool
) -> None:
    """A passed $0.00 on that card would clear it without this exception."""
    link = LinkNow(service, at(1), is_refused=False)
    card = {"account_type": "credit_card", "service": service}
    balances = [saved(18, 500, **card), saved(20, 0, proven=True, **card)]

    assert (18 in proven_days(balances, link)) is is_cleared
    # A card that owes money is cleared as usual.
    owed = [saved(18, -500, **card), saved(20, 0, proven=True, **card)]
    assert proven_days(owed, link) == {18, 20}


def test_two_syncs_at_one_moment_are_told_apart_by_their_number() -> None:
    """There is an order even when two balances have the same time."""
    first = SavedBalance(1, 1, "savings", False, SIMPLEFIN, at(18), 100, False)
    second = SavedBalance(2, 1, "savings", False, SIMPLEFIN, at(18), 100, True)

    assert proven_balances([second, first], {1: LINKED}, {}) == {1, 2}


def test_accounts_do_not_speak_for_each_other() -> None:
    """Another account's check is about another account."""
    other = SavedBalance(30, 2, "savings", False, SIMPLEFIN, at(20), 100, True)

    assert proven_balances([saved(18, 100), other], {1: LINKED, 2: LINKED}, {}) == {30}


def test_a_bank_account_without_a_type_is_no_brokerage_account() -> None:
    """Below zero it is an overdraft, so a later check speaks for it as usual."""
    overdrawn = saved(18, -500, account_type=None)
    later = saved(20, -100, proven=True, account_type=None)

    assert proven_days([overdrawn, later]) == {18, 20}
