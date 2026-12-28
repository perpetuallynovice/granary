"""Tests for the parts of the screenshot script that need no browser."""

import datetime
from pathlib import Path

import pytest
from household import start_people

from finance import db, real_database, records
from tools import screenshots


def test_page_names() -> None:
    """Check: file names from addresses."""
    assert screenshots.page_name("/") == "overview"
    assert screenshots.page_name("/review") == "review"


def test_an_address_may_say_what_to_open() -> None:
    """Check: a safe file name, and the page is still recognised."""
    assert screenshots.page_name("/data?open=accounts") == "data-open-accounts"
    assert screenshots.page_name("/categories?open=Eating%20Out/..") == (
        "categories-open-Eating-20Out"
    )
    asked = ["/data?open=accounts", "/nowhere?open=1"]
    assert screenshots.unknown_pages(asked, ["/data"]) == ["/nowhere?open=1"]


@pytest.mark.parametrize(
    ("address", "local"),
    [
        (("127.0.0.1", 8050), True),
        (("::1", 8050, 0, 0), True),
        ("/tmp/a-local-socket", True),
        (("192.0.2.1", 443), False),
        (("bank.invalid", 443), False),
    ],
)
def test_only_local_connections_are_allowed(address: object, local: bool) -> None:
    """Check: only local connections are allowed."""
    assert screenshots.is_local_address(address) is local


def test_the_built_sample_passes_the_check(tmp_path: Path) -> None:
    """Check: what the script builds is what it accepts."""
    path = screenshots.build_sample(tmp_path, datetime.date(2026, 12, 18))

    screenshots.check_database(path)


def test_refuses_an_account_that_is_not_invented(tmp_path: Path) -> None:
    """Check: refuses an account that is not invented."""
    path = tmp_path / "other.db"
    connection = db.connect(path)
    db.create_schema(connection)
    start_people(connection)
    records.add_account(connection, "Everyday", "Some Other Bank", "p1", "USD")
    connection.close()

    with pytest.raises(ValueError, match="not invented"):
        screenshots.check_database(path)


def test_refuses_the_real_database_under_any_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a link to the real file."""
    stand_in = tmp_path / "finance.db"
    stand_in.write_bytes(b"")
    link = tmp_path / "sample.db"
    link.symlink_to(stand_in)
    monkeypatch.setattr(real_database, "REAL_DATABASE_PATH", stand_in)

    with pytest.raises(ValueError, match="real database"):
        screenshots.check_database(link)


def test_there_is_no_way_to_name_a_database() -> None:
    """Check: the command line has no database option."""
    arguments = screenshots.parse_arguments(["specs/feature", "--page", "/review"])

    assert arguments.pages == ["/review"]
    with pytest.raises(SystemExit):
        screenshots.parse_arguments(["specs/feature", "--database", "data/finance.db"])


def test_the_open_side_bar_picture_has_its_own_name() -> None:
    """Check: it does not overwrite the ordinary picture of the page."""
    assert screenshots.picture_name("/review", 1440, False) == "review-1440"
    assert screenshots.picture_name("/review", 1440, True) == "review-sidebar-1440"
    assert screenshots.picture_name("/", 900, False) == "overview-900"


def test_widths_and_a_row_to_open_can_be_asked_for() -> None:
    """Check: without them the two usual widths and no opened row."""
    plain = screenshots.parse_arguments(["specs/feature"])
    asked = screenshots.parse_arguments(
        ["specs/feature", "--width", "900", "--width", "2560", "--open-row", "Shoes"]
    )

    assert (plain.widths, plain.open_row) == (None, None)
    assert screenshots.WINDOW_WIDTHS == (1440, 900)
    assert (asked.widths, asked.open_row) == ([900, 2560], "Shoes")


def test_an_opened_row_has_its_own_picture_name() -> None:
    """Check: it does not overwrite the closed picture."""
    name = screenshots.picture_name("/transactions", 900, False, "EXAMPLE SHOES")

    assert name == "transactions-open-example-shoes-900"
