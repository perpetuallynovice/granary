"""Tests for account types: suggestion, choice, change, and the account list."""

import datetime
import sqlite3

import pandas as pd
import pytest

from finance import (
    items,
    parsers,
    queries,
    records,
    splits,
)

DAY = datetime.date(2025, 6, 15)
YEAR_2025 = queries.Filters.for_year(2025)


def stored_type(connection: sqlite3.Connection, account_id: int) -> str | None:
    """Helper: read an account's type straight from the table."""
    row = connection.execute(
        "SELECT account_type FROM accounts WHERE account_id = ?", (account_id,)
    ).fetchone()
    return row["account_type"]


@pytest.mark.parametrize(
    ("export_format", "expected"),
    [
        ("capital_one_card", "credit_card"),
        ("capital_one_360_checking", "checking"),
        ("schwab_checking", "checking"),
    ],
)
def test_type_is_suggested_from_the_format(
    connection: sqlite3.Connection, export_format: str, expected: str
) -> None:
    """Check: a format with no explicit type suggests one."""
    account = records.add_account(
        connection, "Acc", "Test Bank", "p1", "USD", export_format=export_format
    )
    assert stored_type(connection, account) == expected


def test_explicit_type_wins(connection: sqlite3.Connection) -> None:
    """Check: a 360 checking format can be stored as savings."""
    account = records.add_account(
        connection,
        "Acc",
        "Test Bank",
        "p1",
        "USD",
        export_format="capital_one_360_checking",
        account_type="savings",
    )
    assert stored_type(connection, account) == "savings"


def test_unknown_type_is_refused_and_nothing_stored(
    connection: sqlite3.Connection,
) -> None:
    """Check: a loan is refused with the allowed types listed."""
    with pytest.raises(ValueError, match="credit_card.*checking.*savings"):
        records.add_account(
            connection, "Acc", "Test Bank", "p1", "USD", account_type="loan"
        )
    assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_manual_account_defaults_to_checking(connection: sqlite3.Connection) -> None:
    """Check: a manual-only account is checking."""
    account = records.add_account(connection, "Cash", "Test Bank", "p1", "USD")
    assert stored_type(connection, account) == "checking"


def test_brokerage_has_no_type(connection: sqlite3.Connection) -> None:
    """Check: a brokerage account is NULL, and any type on it is refused."""
    account = records.add_account(
        connection, "Broker", "Test Bank", "p1", "USD", export_format="schwab_brokerage"
    )
    assert stored_type(connection, account) is None
    with pytest.raises(ValueError, match="brokerage"):
        records.add_account(
            connection,
            "Broker 2",
            "Test Bank",
            "p1",
            "USD",
            export_format="schwab_brokerage",
            account_type="savings",
        )
    with pytest.raises(ValueError, match="brokerage"):
        records.set_account_type(connection, account, "checking")


def test_set_account_type(connection: sqlite3.Connection) -> None:
    """Check: set_account_type changes only that column and refuses bad input."""
    account = records.add_account(connection, "Acc", "Test Bank", "p1", "USD")
    before = dict(
        connection.execute(
            "SELECT * FROM accounts WHERE account_id = ?", (account,)
        ).fetchone()
    )
    records.set_account_type(connection, account, "savings")
    after = dict(
        connection.execute(
            "SELECT * FROM accounts WHERE account_id = ?", (account,)
        ).fetchone()
    )
    assert after == {**before, "account_type": "savings"}
    with pytest.raises(ValueError, match="credit_card"):
        records.set_account_type(connection, account, "loan")
    with pytest.raises(ValueError, match="no account"):
        records.set_account_type(connection, 999, "savings")


def money_in_kind_of(connection: sqlite3.Connection, transaction_id: int) -> str:
    """Helper: the view's money_in_kind for one unsplit transaction."""
    frame = queries.get_transactions(connection, YEAR_2025)
    row = frame[frame["transaction_id"] == transaction_id]
    return row["money_in_kind"].iloc[0]


def test_changing_to_savings_keeps_income(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """Check: a checking deposit stays income when the type is savings."""
    account = make_typed_account("Acc", "p1", "checking")
    deposit = records.add_transaction(connection, account, DAY, 1000, "USD", "DEP")
    records.set_account_type(connection, account, "savings")
    assert money_in_kind_of(connection, deposit) == "income"


def test_changing_to_credit_card_turns_money_in_into_refund(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """Check: un-changed rows follow the type; a per-row change stays."""
    account = make_typed_account("Acc", "p1", "checking")
    follows = records.add_transaction(connection, account, DAY, 1000, "USD", "DEP A")
    pinned = records.add_transaction(connection, account, DAY, 2000, "USD", "DEP B")
    records.set_money_in_kind(connection, pinned, "income")

    records.set_account_type(connection, account, "credit_card")

    assert money_in_kind_of(connection, follows) == "refund"
    assert money_in_kind_of(connection, pinned) == "income"


def test_list_accounts(connection: sqlite3.Connection) -> None:
    """Check: list_accounts gives types and labels, ordered by owner then name."""
    records.add_account(
        connection, "L Card", "Test Bank", "p2", "USD", export_format="capital_one_card"
    )
    records.add_account(
        connection, "K Savings", "Test Bank", "p1", "USD", None, "savings"
    )
    records.add_account(connection, "K Cash", "Test Bank", "p1", "USD")
    records.add_account(
        connection,
        "K Broker",
        "Test Bank",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )

    frame = queries.list_accounts(connection)

    assert list(frame.columns) == [
        "account_id",
        "name",
        "bank",
        "owner",
        "currency",
        "export_format",
        "account_type",
        "account_type_label",
        "is_long_term",
    ]
    assert list(frame["name"]) == ["K Broker", "K Cash", "K Savings", "L Card"]
    assert list(frame["account_type_label"]) == [
        "Brokerage",
        "Checking",
        "Savings",
        "Credit card",
    ]


def test_every_real_format_has_its_suggested_type() -> None:
    """Check: each real format suggests the expected type."""
    expected = {
        "capital_one_card": "credit_card",
        "capital_one_360_checking": "checking",
        "schwab_checking": "checking",
        "schwab_brokerage": None,
        "easybank_card": "credit_card",
        "sparkasse_checking": "checking",
    }
    for key, suggestion in expected.items():
        assert parsers.FORMATS[key].suggested_account_type == suggestion
    assert set(parsers.FORMATS) == set(expected)


# --- Refunds & Rewards money in is never income --------------------------------

REFUND_CATEGORY = "Refunds & Rewards"


def deposit_with_category(
    connection: sqlite3.Connection, account: int, category: str, cents: int = 1000
) -> int:
    """Helper: a money-in row on an account, categorized by hand."""
    transaction_id = records.add_transaction(
        connection, account, DAY, cents, "USD", "DEPOSIT"
    )
    records.set_override(connection, transaction_id, category=category)
    return transaction_id


@pytest.mark.parametrize("account_type", ["checking", "savings"])
def test_refunds_and_rewards_money_in_is_a_refund(
    connection: sqlite3.Connection, make_typed_account, account_type: str
) -> None:
    """A refund on every account type, with nothing to approve first."""
    account = make_typed_account("Acc", "p1", account_type)
    row = deposit_with_category(connection, account, REFUND_CATEGORY)
    assert money_in_kind_of(connection, row) == "refund"


def test_a_hand_set_income_kind_wins_over_refunds_and_rewards(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """A money-in kind chosen by hand on the row is never overridden."""
    account = make_typed_account("Acc", "p1", "checking")
    row = deposit_with_category(connection, account, REFUND_CATEGORY)
    records.set_money_in_kind(connection, row, "income")
    assert money_in_kind_of(connection, row) == "income"


def test_a_linked_resale_stays_income(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """A resale linked to an item is income whatever its category."""
    account = make_typed_account("Acc", "p1", "checking")
    row = deposit_with_category(connection, account, REFUND_CATEGORY, 50000)
    item_id = items.add_item(connection, "Old bike")
    items.link_transaction(connection, row, item_id, items.SALE)
    assert money_in_kind_of(connection, row) == "income"


def test_a_credit_card_refund_is_unchanged(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """A credit-card Refunds & Rewards row was already a refund."""
    card = make_typed_account("Card", "p1", "credit_card")
    row = deposit_with_category(connection, card, REFUND_CATEGORY)
    assert money_in_kind_of(connection, row) == "refund"


def test_only_the_refund_piece_of_a_split_receipt_is_a_refund(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """Each piece uses its own category for the refund line."""
    account = make_typed_account("Acc", "p1", "checking")
    receipt = records.add_transaction(connection, account, DAY, 3000, "USD", "RECEIPT")
    splits.split_transaction(
        connection,
        receipt,
        [
            splits.SplitPiece(1000, REFUND_CATEGORY),
            splits.SplitPiece(2000, "groceries"),
        ],
    )
    frame = queries.get_transactions(connection, YEAR_2025)
    kinds = {
        row.category: row.money_in_kind
        for row in frame.itertuples()
        if row.transaction_id == receipt
    }
    assert kinds == {REFUND_CATEGORY: "refund", "groceries": "income"}


def test_money_out_is_unaffected_by_the_refund_category(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """Money out never gets a money-in kind."""
    account = make_typed_account("Acc", "p1", "checking")
    row = deposit_with_category(connection, account, REFUND_CATEGORY, -1000)
    frame = queries.get_transactions(connection, YEAR_2025)
    kind = frame[frame["transaction_id"] == row]["money_in_kind"].iloc[0]
    assert pd.isna(kind) or kind is None


def test_the_type_warning_speaks_of_the_setting_not_a_category(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """The refund categories are chosen on the Settings page."""
    account = make_typed_account("Acc", "p1", "checking")
    warning = records.type_change_warning(connection, account, "credit_card")
    assert "a category that counts as a refund (see the Settings page)" in warning
    assert REFUND_CATEGORY not in warning
