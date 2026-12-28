"""Tests that a person coming from outside the app is checked against the household.

An address, a click and what the browser stored can hold anything: somebody may change
them by hand, or they may be from before the people changed. All names are invented.
"""

import datetime
import sys

import dash
import pytest
from household import THREE, TWO, of

from app.components import drill_down
from app.components.filter_bar import filters_from_settings
from app.visuals import catalog
from app.visuals.selection import Selection
from app.visuals.visual import PlaceSettings
from finance import people
from finance.account_totals import BalancePart

ONE = of("Kira")
# Who is not in a household of Kira and Lennox, in every shape a browser can send.
UNKNOWN = ["p3", "p1+p3", "q", "", " ", ["p1"], {"p1": 1}, 7, True, "p1" * 100_000]


def short(value: object) -> str:
    """Name a test after its value, without a name of 100,000 letters."""
    return repr(value)[:12]


SETTINGS = {"start_date": "2026-01-01", "end_date": "2026-12-31", "currency": "USD"}


def paid_point(person: object) -> dict:
    """The part of a chart behind a dot of Who paid."""
    return {"kind": "spending", "month": "2026-03", "counted_person": person}


def income_point(person: object) -> dict:
    """The part of a chart behind somebody's income."""
    return {"kind": "income", "person": person}


@pytest.mark.parametrize("point", [paid_point, income_point])
@pytest.mark.parametrize("person", ["p1", "p2", "p1+p2"])
def test_somebody_known_is_accepted(point: object, person: str) -> None:
    """Check: single people and everybody together, by a click or a kept choice."""
    assert drill_down.known_target(point(person), TWO) is not None
    kept = {"place": "one", "part": point(person)}
    assert Selection.from_store(kept, TWO) is not None


@pytest.mark.parametrize("point", [paid_point, income_point])
@pytest.mark.parametrize("person", UNKNOWN, ids=short)
def test_somebody_unknown_is_nothing(point: object, person: object) -> None:
    """Check: no error, and never the figures of somebody else."""
    assert drill_down.known_target(point(person), TWO) is None
    assert Selection.from_store({"place": "one", "part": point(person)}, TWO) is None
    dates = {"start": "2026-01-01", "end": "2026-12-31"}
    assert drill_down.narrowing_from_address({**point(person), **dates}, TWO) is None


@pytest.mark.parametrize("person", UNKNOWN, ids=short)
def test_a_balance_of_somebody_unknown_is_nothing(person: object) -> None:
    """Check: the parts of Account Totals and of Investments."""
    assert BalancePart.from_point({"kind": "balance", "person": person}, TWO) is None


@pytest.mark.parametrize("person", [*UNKNOWN, "p1+p2"], ids=short)
def test_a_person_filter_holds_one_known_person(person: object) -> None:
    """Check: a chart falls back to everyone; the bar and an address refuse."""
    visual = catalog.find("income-by-month")
    kept = PlaceSettings.from_store(visual, {"person": person}, TWO)
    assert kept.person == "everyone"

    with pytest.raises(ValueError):
        filters_from_settings({**SETTINGS, "person": person}, TWO)

    address = {
        "kind": "spending",
        "start": "2026-01-01",
        "end": "2026-12-31",
        "who": person,
    }
    assert drill_down.narrowing_from_address(address, TWO) is None


def test_who_is_known_depends_on_the_household() -> None:
    """Check: the same address works for three people and not for two."""
    point = paid_point("p3")
    assert drill_down.known_target(point, THREE) is not None
    assert drill_down.known_target(point, TWO) is None
    # A household of one has no "together".
    assert drill_down.known_target(paid_point("p1+p2"), ONE) is None


def test_a_known_person_reaches_the_figures() -> None:
    """Check: the bar's own choice is passed on as it is."""
    filters = filters_from_settings({**SETTINGS, "person": "p2"}, TWO)
    assert filters.person == "p2"
    assert filters.start_date == datetime.date(2026, 1, 1)
    assert isinstance(TWO, people.Household)


@pytest.mark.parametrize("person", ["nobody", "p1+p2", "", None])
def test_savings_refuses_somebody_unknown(dash_app: object, person: object) -> None:
    """Check: an unknown person is an error, never an empty history that looks true."""
    page = sys.modules[dash.page_registry["pages.savings"]["module"]]
    settings = {**SETTINGS, "person": person}
    with pytest.raises(ValueError, match="nobody has the id"):
        page.show_projection(settings, 12, 0, 0, "", False, [], None)
    with pytest.raises(ValueError, match="nobody has the id"):
        page.show_slider_limits(settings, 0, 0)
    with pytest.raises(ValueError, match="nobody has the id"):
        page.fill_resale_grid(settings)
