"""Tests that saving balances moves no spending or income total.

`BEFORE` was written down from the code as it was BEFORE daily balances were saved,
by running `queries.get_monthly_figures` on the invented household. If one of
these numbers changes, some change moved a total it had no business moving. Totals
move in one way only: by a change to or from "Credit card" that the person confirmed.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
import simplefin_replies as replies
from household import IDS

from finance import db, queries, records, sample_data, sample_redesign
from finance.sync import links, runner, simplefin

AS_OF = datetime.date(2026, 12, 18)
NOW = datetime.datetime(2026, 12, 18, 9, 0, 0, tzinfo=datetime.UTC)

# person -> (cents spent, cents earned) for each month, January 2025 onwards.
BEFORE = {
    "everyone": [
        (361_000, 900_000),
        (361_000, 900_000),
        (1_261_000, 900_000),
        (473_000, 900_000),
        (361_000, 900_000),
        (361_000, 900_000),
        (426_000, 900_000),
        (379_961, 900_000),
        (361_000, 907_500),
        (406_000, 900_000),
        (391_000, 900_000),
        (381_000, 900_000),
        (353_000, 900_000),
        (361_000, 942_000),
        (361_000, 900_000),
        (381_000, 1_650_000),
        (361_000, 900_000),
        (361_000, 900_000),
        (493_094, 1_182_256),
        (505_642, 1_182_438),
        (505_937, 1_182_620),
        (507_546, 1_182_620),
        (488_032, 1_182_802),
        (529_474, 1_182_802),
    ],
    "p1": [
        (282_000, 480_000),
        (282_000, 480_000),
        (1_182_000, 480_000),
        (382_000, 480_000),
        (282_000, 480_000),
        (282_000, 480_000),
        (347_000, 480_000),
        (282_000, 480_000),
        (282_000, 480_000),
        (327_000, 480_000),
        (282_000, 480_000),
        (302_000, 480_000),
        (274_000, 480_000),
        (282_000, 480_000),
        (282_000, 480_000),
        (302_000, 1_230_000),
        (282_000, 480_000),
        (282_000, 480_000),
        (289_920, 480_000),
        (294_925, 480_000),
        (292_025, 480_000),
        (288_350, 480_000),
        (287_775, 480_000),
        (310_254, 480_000),
    ],
    "p2": [
        (79_000, 420_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (91_000, 420_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (97_961, 420_000),
        (79_000, 427_500),
        (79_000, 420_000),
        (109_000, 420_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (79_000, 462_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (79_000, 420_000),
        (203_174, 702_256),
        (210_717, 702_438),
        (213_912, 702_620),
        (219_196, 702_620),
        (200_257, 702_802),
        (219_220, 702_802),
    ],
}


@pytest.fixture
def household(tmp_path: Path) -> sqlite3.Connection:
    """The whole invented household, both layers."""
    connection = db.connect(tmp_path / "household.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    yield connection
    connection.close()


def monthly_totals(
    connection: sqlite3.Connection, person: str
) -> list[tuple[int, int]]:
    """Helper: what one person (or everyone) spent and earned each month."""
    filters = queries.Filters(datetime.date(2025, 1, 1), AS_OF, person=person)
    frame = queries.get_monthly_figures(connection, filters)
    assert (frame["rows_left_out"] == 0).all()
    return list(zip(frame["spent_cents"], frame["earned_cents"], strict=True))


@pytest.mark.parametrize("person", ["everyone", "p1", "p2"])
def test_every_months_totals_are_what_they_were_before(
    household: sqlite3.Connection, person: str
) -> None:
    """Check: with saved balances and holdings in the database."""
    assert household.execute("SELECT COUNT(*) FROM balance_snapshots").fetchone()[0]
    assert monthly_totals(household, person) == BEFORE[person]


def test_a_sync_that_saves_balances_moves_no_total(
    household: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: with a real sync of a card and a brokerage account."""
    replies.save_invented_access_address(monkeypatch, tmp_path)
    parts = []
    for name in ("K Card", "K Brokerage"):
        account_id = household.execute(
            "SELECT account_id FROM accounts WHERE name = ?", (name,)
        ).fetchone()[0]
        links.link_account(household, account_id, "simplefin", name)
        part = replies.account(name, name, "con-1", "USD", [])
        part.update(
            {
                "balance": "99999.99",
                "balance-date": simplefin.start_seconds(AS_OF),
                "holdings": [replies.holding()],
            }
        )
        parts.append(part)
    reply = replies.FakeTransport(replies.reply(parts, []))
    replies.use_transport(monkeypatch, reply)
    count_sql = "SELECT COUNT(*) FROM balance_snapshots"
    saved_before = household.execute(count_sql).fetchone()[0]

    runner.run_sync(household, "button", now=NOW)

    assert household.execute(count_sql).fetchone()[0] == saved_before + 2
    for person, totals in BEFORE.items():
        assert monthly_totals(household, person) == totals


def test_a_new_owner_moves_figures_per_person_but_no_household_total(
    household: sqlite3.Connection,
) -> None:
    """Check: the two people's figures move, and their sum does not."""
    account_id = household.execute(
        "SELECT account_id FROM accounts WHERE name = 'K Card'"
    ).fetchone()[0]

    records.set_account_settings(household, account_id, "p2", False)

    assert monthly_totals(household, "everyone") == BEFORE["everyone"]
    assert monthly_totals(household, "p1") != BEFORE["p1"]
    joined = zip(
        monthly_totals(household, "p1"), monthly_totals(household, "p2"), strict=True
    )
    assert [(p1[0] + p2[0], p1[1] + p2[1]) for p1, p2 in joined] == BEFORE["everyone"]


def account_named(connection: sqlite3.Connection, name: str) -> int:
    """Helper: an account's ID."""
    sql = "SELECT account_id FROM accounts WHERE name = ?"
    return connection.execute(sql, (name,)).fetchone()[0]


def money_in(connection: sqlite3.Connection) -> dict[tuple, tuple]:
    """Helper: every row of money in -> account, kind, kind by hand, item role."""
    rows = connection.execute(
        "SELECT v.transaction_id, v.split_id, v.account_name, v.money_in_kind,"
        " o.money_in_kind AS by_hand, v.item_role FROM v_effective_transactions AS v"
        " LEFT JOIN overrides AS o USING (transaction_id)"
        " WHERE v.money_in_kind IS NOT NULL"
    )
    return {(row[0], row[1]): tuple(row)[2:] for row in rows}


def test_checking_to_savings_moves_no_total(household: sqlite3.Connection) -> None:
    """Check: checking to savings moves no total."""
    for name in ("K Checking", "L Checking", "L Town Giro"):
        account_id = account_named(household, name)
        assert records.type_change_warning(household, account_id, "savings") is None
        owner = {"K": "p1", "L": "p2"}[name[0]]
        records.set_account_settings(household, account_id, owner, False, "savings")
    for person, totals in BEFORE.items():
        assert monthly_totals(household, person) == totals


def test_a_confirmed_card_change_moves_only_what_the_warning_names(
    household: sqlite3.Connection,
) -> None:
    """Check: income becomes refunds, and back again."""
    account_id = account_named(household, "K Checking")
    by_hand = records.add_transaction(
        household, account_id, datetime.date(2026, 11, 5), 10_001, "USD", "BY HAND"
    )
    records.set_money_in_kind(household, by_hand, "income")
    before = money_in(household)
    totals_before = monthly_totals(household, "everyone")

    records.set_account_settings(household, account_id, "p1", False, "credit_card")

    after = money_in(household)
    moved = {key for key in before if before[key] != after[key]}
    named = {
        key
        for key, (account, kind, hand, role) in before.items()
        if account == "K Checking"
        and kind == "income"
        # The warning says these two stay: set by hand, and resale money.
        and hand is None
        and role != "sale"
    }
    assert moved == named
    assert moved
    assert (by_hand, None) not in moved
    assert {after[key][1] for key in moved} == {"refund"}
    assert monthly_totals(household, "everyone") != totals_before
    assert monthly_totals(household, "p2") == BEFORE["p2"]

    records.set_account_settings(household, account_id, "p1", False, "checking")
    assert monthly_totals(household, "everyone") == totals_before
