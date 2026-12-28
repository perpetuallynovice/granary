"""Tests for the list of the Investments page and for what its visuals select.

All data is invented. That hiding, moving and repeating a visual works is tested for
every visual in `test_visuals.py`; here it is about this page's own list.
"""

import datetime
import json
import sqlite3
from pathlib import Path

import pytest
from drawn_visual import draw, parts_of

from app import database
from app.components.investment_visuals import INVESTMENT_VISUALS
from app.visuals import catalog, holdings_dividends, selection
from finance import db, people, records
from finance.account_totals import BalancePart
from finance.queries import ChartTarget
from tools import screenshots

DAYS = (datetime.date(1990, 1, 1), datetime.date.today())
VIEWS = [
    ("money-purpose", {}),
    ("value-over-time", {}),
    ("added-or-grown", {}),
    *[
        ("holdings-dividends", {"view": view})
        for view, _words in holdings_dividends.VIEW.options
    ],
]


@pytest.fixture(scope="module")
def household(dash_app: object, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The invented household, only read here."""
    folder = tmp_path_factory.mktemp("investments")
    return screenshots.build_sample(folder, datetime.date.today())


def points_in(drawn: object) -> list[dict]:
    """Collect every note by which the browser selects or fades something."""
    points = []
    for part in parts_of(drawn):
        props = part.to_plotly_json()["props"]
        if "data-part" in props:
            points.append(json.loads(props["data-part"]))
        points += json.loads(props.get("data-holds", "[]"))
        if "figure" in props:
            points += [trace.meta for trace in props["figure"].data]
    return points


@pytest.mark.parametrize(("key", "controls"), VIEWS)
def test_every_part_is_an_account_and_opens_no_transactions(
    household: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    controls: dict,
) -> None:
    """A part lights up elsewhere, but a balance has no list of its own."""
    monkeypatch.setattr(database, "_database_path", household)
    connection = db.connect(household)
    points = points_in(draw(catalog.find(key), connection, DAYS, controls))
    names = {
        row["account_id"]: row["name"]
        for row in connection.execute("SELECT account_id, name FROM accounts")
    }
    sample_people = people.read_household(connection)
    connection.close()

    assert points
    for point in points:
        part = BalancePart.from_point(point, sample_people)
        assert part is not None and part.account_id in names
        assert ChartTarget.from_point(point) is None
        name = names[part.account_id]
        assert selection.words(part, sample_people, name) == name


def test_the_page_shows_the_four_with_the_first_on_a_row_of_its_own() -> None:
    """The order, and who has the whole width."""
    keys = [placed.visual for placed in INVESTMENT_VISUALS]
    assert keys == [
        "money-purpose",
        "value-over-time",
        "added-or-grown",
        "holdings-dividends",
    ]
    assert [placed.own_row for placed in INVESTMENT_VISUALS] == [True] + [False] * 3


def test_a_bank_account_alone_shows_no_visual(connection: sqlite3.Connection) -> None:
    """Without a brokerage account none of the four can be shown."""
    records.add_account(
        connection, "K Checking", "Invented Bank", "p1", "USD", account_type="checking"
    )
    for placed in INVESTMENT_VISUALS:
        assert catalog.find(placed.visual).can_show(connection) is False
