"""Tests for finance/sync/links.py: linking app accounts to a service.

All data is invented.
"""

import datetime
import sqlite3

import pytest
from sync_stand_in import synced_row

from finance import records, uploads
from finance.sync import links
from finance.sync import records as sync_records


def test_a_new_link_has_automatic_sync_on(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: `link_account` stores the link and returns its id."""
    link_id = links.link_account(connection, account_id, "simplefin", " fake-1 ")

    [link] = links.list_links(connection)
    assert link.link_id == link_id
    assert link.account_id == account_id
    assert link.account_name == "Everyday"
    assert link.service == "simplefin"
    assert link.service_account_id == "fake-1"
    assert link.automatic_sync is True


@pytest.mark.parametrize("service", ["csv", "carrier_pigeon", ""])
def test_a_service_that_is_not_a_sync_service_is_refused(
    connection: sqlite3.Connection, account_id: int, service: str
) -> None:
    """Check: `csv` and unknown names raise ValueError; nothing is stored."""
    with pytest.raises(ValueError, match="bank-data service"):
        links.link_account(connection, account_id, service, "fake-1")
    assert links.list_links(connection) == []


@pytest.mark.parametrize("service_id", ["", "   "])
def test_an_empty_service_id_is_refused(
    connection: sqlite3.Connection, account_id: int, service_id: str
) -> None:
    """Check: an empty or whitespace-only service ID raises ValueError."""
    with pytest.raises(ValueError, match="must not be empty"):
        links.link_account(connection, account_id, "simplefin", service_id)


def test_a_brokerage_account_can_be_linked_to_simplefin_only(
    connection: sqlite3.Connection,
) -> None:
    """Check: only SimpleFIN's reader brings holdings."""
    brokerage = records.add_account(
        connection, "Invest", "Test Bank", "p1", "USD", "schwab_brokerage"
    )
    with pytest.raises(ValueError, match="brokerage"):
        links.link_account(connection, brokerage, "enable_banking", "fake-1")
    assert links.list_links(connection) == []

    links.link_account(connection, brokerage, "simplefin", "fake-1")
    (link,) = links.list_links(connection)
    assert link.is_brokerage


def test_an_account_or_a_service_id_can_be_linked_once(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a second link for one account, or for one service ID, is refused."""
    other = records.add_account(connection, "Other", "Test Bank", "p1", "NZD")
    links.link_account(connection, account_id, "simplefin", "fake-1")

    with pytest.raises(ValueError, match="already linked"):
        links.link_account(connection, account_id, "simplefin", "fake-2")
    with pytest.raises(ValueError, match="already linked"):
        links.link_account(connection, other, "simplefin", "fake-1")
    with pytest.raises(ValueError, match="no account"):
        links.link_account(connection, 9999, "simplefin", "fake-3")


def test_list_links_orders_like_the_accounts_list(
    connection: sqlite3.Connection,
) -> None:
    """Check: owner first, then account name."""
    second = records.add_account(connection, "B card", "Test Bank", "p2", "USD")
    first = records.add_account(connection, "Z card", "Test Bank", "p1", "USD")
    third = records.add_account(connection, "A card", "Test Bank", "p2", "USD")
    for number, account in enumerate((second, first, third)):
        links.link_account(connection, account, "simplefin", f"fake-{number}")

    names = [link.account_name for link in links.list_links(connection)]

    assert names == ["Z card", "A card", "B card"]


def test_the_automatic_sync_switch_flips_and_flips_back(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: off, then on again; an unknown link raises ValueError."""
    link_id = links.link_account(connection, account_id, "simplefin", "fake-1")

    links.set_automatic_sync(connection, link_id, False)
    assert links.list_links(connection)[0].automatic_sync is False
    links.set_automatic_sync(connection, link_id, True)
    assert links.list_links(connection)[0].automatic_sync is True
    with pytest.raises(ValueError, match="no link"):
        links.set_automatic_sync(connection, link_id + 100, False)


# --- sign check fields ----------------------------------------------------------

CHECKED_AT = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)


def test_a_new_link_starts_with_an_unchecked_sign(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: `sign_status` is unchecked and `sign_checked_at` empty at first."""
    links.link_account(connection, account_id, "simplefin", "fake-1")

    (link,) = links.list_links(connection)
    assert link.sign_status == "unchecked"
    assert link.sign_checked_at is None


def test_set_sign_status_stores_the_status_and_utc_time(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the status and the time as `records.sync_time` writes it."""
    link_id = links.link_account(connection, account_id, "simplefin", "fake-1")

    links.set_sign_status(connection, link_id, "confirmed", CHECKED_AT)

    (link,) = links.list_links(connection)
    assert link.sign_status == "confirmed"
    assert link.sign_checked_at == sync_records.sync_time(CHECKED_AT)


def test_set_sign_status_refuses_an_unknown_status_before_any_sql(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: an unknown word raises ValueError and nothing changes."""
    link_id = links.link_account(connection, account_id, "simplefin", "fake-1")

    with pytest.raises(ValueError):
        links.set_sign_status(connection, link_id, "maybe", CHECKED_AT)

    (link,) = links.list_links(connection)
    assert link.sign_status == "unchecked"
    assert set(links.SIGN_STATUSES) == {"unchecked", "confirmed", "refused"}


def test_set_sign_status_refuses_a_missing_link(
    connection: sqlite3.Connection,
) -> None:
    """Check: a link id that does not exist raises ValueError."""
    with pytest.raises(ValueError):
        links.set_sign_status(connection, 999, "confirmed", CHECKED_AT)


# --- linking and unlinking from Data Management ---------------------------------


def test_linking_an_account_in_another_currency_is_refused(
    connection: sqlite3.Connection,
) -> None:
    """Check: a USD account cannot take a EUR service account."""
    dollars = records.add_account(connection, "Card", "Test Bank", "p1", "USD")

    with pytest.raises(ValueError, match=r"currencies differ \(USD and EUR\)"):
        links.link_account(
            connection, dollars, "simplefin", "fake-1", service_currency="EUR"
        )
    assert links.list_links(connection) == []

    links.link_account(
        connection, dollars, "simplefin", "fake-1", service_currency="USD"
    )
    with pytest.raises(ValueError, match="already linked to a service"):
        links.link_account(
            connection, dollars, "simplefin", "fake-2", service_currency="USD"
        )


def test_unlink_deletes_only_the_link(connection: sqlite3.Connection) -> None:
    """Check: uploads, rows and run results stay."""
    account = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    link_id = links.link_account(connection, account, "simplefin", "fake-1")
    row = synced_row("keep-1", datetime.date(2026, 12, 10), -123, "Invented")
    loaded = uploads.load_sync(connection, account, "simplefin", [row])
    run_id = sync_records.start_run(connection, "button", CHECKED_AT)
    sync_records.record_result(
        connection, run_id, account, "simplefin", "done", None, loaded.upload_id
    )

    links.unlink_account(connection, link_id)

    assert links.list_links(connection) == []
    for count_sql in (
        "SELECT COUNT(*) FROM uploads",
        "SELECT COUNT(*) FROM transactions",
        "SELECT COUNT(*) FROM sync_run_accounts",
    ):
        assert connection.execute(count_sql).fetchone()[0] == 1


def test_unlink_refuses_a_missing_link(connection: sqlite3.Connection) -> None:
    """Check: a link id that does not exist raises ValueError."""
    with pytest.raises(ValueError, match="no link"):
        links.unlink_account(connection, 999)


def test_linking_again_starts_unchecked(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a confirmed sign does not survive unlink and relink."""
    link_id = links.link_account(connection, account_id, "simplefin", "fake-1")
    links.set_sign_status(connection, link_id, "confirmed", CHECKED_AT)
    links.unlink_account(connection, link_id)

    links.link_account(connection, account_id, "simplefin", "fake-1")

    (link,) = links.list_links(connection)
    assert link.sign_status == "unchecked"


def test_linkable_accounts_are_unlinked_accounts_by_owner_then_name(
    connection: sqlite3.Connection,
) -> None:
    """Check: no account without a format and no linked one; brokerage is marked."""

    def add(name: str, owner: str, export_format: str | None) -> int:
        return records.add_account(
            connection, name, "Test Bank", owner, "USD", export_format
        )

    add("B card", "p2", "capital_one_card")
    add("A card", "p2", "capital_one_card")
    add("Z checking", "p1", "schwab_checking")
    add("Invest", "p1", "schwab_brokerage")
    add("No format", "p1", None)
    taken = add("Taken", "p1", "capital_one_card")
    links.link_account(connection, taken, "simplefin", "fake-1")

    found = links.linkable_accounts(connection)

    assert [(item.owner, item.name, item.is_brokerage) for item in found] == [
        ("p1", "Invest", True),
        ("p1", "Z checking", False),
        ("p2", "A card", False),
        ("p2", "B card", False),
    ]
    assert {item.currency for item in found} == {"USD"}


@pytest.mark.usefixtures("linking_switched_off")
def test_enable_banking_cannot_be_linked_while_it_is_switched_off(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: refused here too, not only hidden on the page."""
    with pytest.raises(ValueError, match="switched off until a real reply"):
        links.link_account(connection, account_id, "enable_banking", "hash-1")
    assert links.list_links(connection) == []


def test_enable_banking_can_be_linked(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the switch is on, and nothing else stands in the way."""
    links.link_account(connection, account_id, "enable_banking", "hash-1")
    [link] = links.list_links(connection)
    assert link.service == "enable_banking"
