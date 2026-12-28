"""Tests for cash entries and manual-row edits (invented data only)."""

import datetime
import sqlite3

import pytest
from conftest import (
    capital_one_card_file,
    raw_refund_link,
)

from finance import categories, items, manual_entries, queries, records, splits, uploads
from finance.manual_entries import ManualEditError
from finance.queries import Filters

YEAR_2026 = Filters.for_year(2026)
FIXED_NOW = datetime.datetime(2026, 11, 1, 12, 0, 0)


@pytest.fixture
def account(connection) -> int:
    """An invented NZD checking account."""
    return records.add_account(
        connection, "Cash box", "Test Bank", "p1", "NZD", account_type="checking"
    )


def add_entry(connection, account, **overrides) -> list[str]:
    """Helper: save a cash entry with sensible defaults."""
    values = {
        "date_text": "2026-02-10",
        "account_id": account,
        "direction": "out",
        "amount_text": "300.00",
        "description": "Cash couch",
    }
    values.update(overrides)
    return manual_entries.add_manual_entry_from_form(connection, **values)


def only_row(connection) -> dict:
    """Helper: the one stored transaction."""
    return dict(connection.execute("SELECT * FROM transactions").fetchone())


def test_entry_accounts(connection, account) -> None:
    """Check: brokerage is excluded; manual-only accounts are included."""
    records.add_account(
        connection,
        "Shares",
        "Test Bank",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )
    frame = manual_entries.list_entry_accounts(connection)
    assert list(frame["name"]) == ["Cash box"]
    assert list(frame.columns) == ["account_id", "name", "currency", "owner"]


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"amount_text": ""}, "Amount"),
        ({"amount_text": "0"}, "Amount"),
        ({"amount_text": "12.345"}, "Amount"),
        ({"amount_text": "-5"}, "minus sign"),
        ({"date_text": "2026-02-30"}, "Date"),
        ({"date_text": "10/02/2026"}, "Date"),
        ({"account_id": 999}, "Account"),
        ({"direction": None}, "Money in or out"),
        ({"description": "  "}, "Description"),
        ({"direction": "out", "item_id": 1, "role": "sale"}, "Role"),
        ({"item_id": 999, "role": "cost"}, "Item"),
    ],
)
def test_form_problems_one_message_per_box(
    connection, account, changes: dict, words: str
) -> None:
    """Check: each bad box gets its own plain message and nothing is stored."""
    items.add_item(connection, "Couch")

    problems = add_entry(connection, account, **changes)

    assert len(problems) == 1
    assert words in problems[0]
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_brokerage_account_is_refused(connection) -> None:
    """Check: a brokerage account is not a valid entry account."""
    shares = records.add_account(
        connection, "Shares", "Test Bank", "p1", "USD", export_format="schwab_brokerage"
    )
    assert any("Account" in p for p in add_entry(connection, shares))


def test_entry_is_stored_in_the_accounts_currency_with_the_right_sign(
    connection, account
) -> None:
    """Check: money out is negative, money in positive, currency from the account."""
    assert add_entry(connection, account) == []
    assert add_entry(connection, account, direction="in", amount_text="450.50") == []

    rows = connection.execute(
        "SELECT amount_cents, currency, source, upload_id FROM transactions"
        " ORDER BY transaction_id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (-30000, "NZD", "manual", None),
        (45050, "NZD", "manual", None),
    ]


def test_entry_saves_category_note_and_link_together(connection, account) -> None:
    """Check: the override and the item link are stored with the row."""
    couch = items.add_item(connection, "Couch")
    categories.add_category(connection, "furniture", "Home")

    problems = add_entry(
        connection,
        account,
        category="furniture",
        notes="from a neighbour",
        item_id=couch,
        role="purchase",
    )

    assert problems == []
    row = queries.get_effective_transactions(connection)[0]
    assert (row["category"], row["notes"]) == ("furniture", "from a neighbour")
    assert (row["item_id"], row["item_role"]) == (couch, "purchase")


def test_cash_sale_is_resale_proceeds(connection, account) -> None:
    """Check: a linked cash sale counts as Resale proceeds income."""
    couch = items.add_item(connection, "Couch")
    add_entry(
        connection,
        account,
        direction="in",
        amount_text="420.00",
        item_id=couch,
        role="sale",
    )
    store_nzd_rates(connection)

    frame = queries.get_income_by_source(connection, YEAR_2026)

    assert queries.RESALE_PROCEEDS_SOURCE in set(frame["source"])


def store_nzd_rates(connection) -> None:
    """Helper: a rate for the entry's date so conversion works."""
    connection.execute(
        "INSERT INTO fx_rates VALUES ('2026-02-10', 'USD', 1080000, 't', 'now')"
    )
    connection.execute(
        "INSERT INTO fx_rates VALUES ('2026-02-10', 'NZD', 1800000, 't', 'now')"
    )


def test_manual_entry_duplicate_reupload(connection) -> None:
    """Check: re-uploading bank files never removes or merges a manual entry."""
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", export_format="capital_one_card"
    )
    manual = records.add_transaction(
        connection, card, datetime.date(2026, 10, 1), -1000, "USD", "TEST GROCER"
    )
    content = capital_one_card_file([("2026-10-01", "TEST GROCER", "10.00", "")])

    uploads.load_upload(connection, card, "card.csv", content)
    uploads.load_upload(connection, card, "card.csv", content)

    sources = connection.execute(
        "SELECT source FROM transactions ORDER BY transaction_id"
    ).fetchall()
    assert [row[0] for row in sources] == ["manual", "bank"]
    assert manual == 1


def test_account_freshness_ignores_manual_rows(connection) -> None:
    """Check: a manual row never moves an account's last date."""
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", export_format="capital_one_card"
    )
    add_entry(connection, card, date_text="2026-10-20")

    status = queries.get_account_status(connection, card)

    assert status.current_through is None


# --- Editing manual rows -------------------------------------------------------


def make_manual(connection, account, cents=-3000, day="2026-02-10") -> int:
    """Helper: one manual row."""
    return records.add_transaction(
        connection,
        account,
        datetime.date.fromisoformat(day),
        cents,
        "NZD",
        "Cash couch",
    )


def test_edit_date_amount_and_description(connection, account) -> None:
    """Check: 30.00 becomes 300.00 and the item's net moves at once."""
    row = make_manual(connection, account)
    couch = items.add_item(connection, "Couch")
    items.link_transaction(connection, row, couch, "purchase")

    manual_entries.edit_manual_row(connection, row, "amount", "-300.00 NZD")
    manual_entries.edit_manual_row(connection, row, "txn_date", "2026-02-11")
    manual_entries.edit_manual_row(connection, row, "description", "  Couch  ")

    stored = only_row(connection)
    assert (stored["amount_cents"], stored["txn_date"], stored["description"]) == (
        -30000,
        "2026-02-11",
        "Couch",
    )
    store_nzd_rates_for(connection, "2026-02-11")
    summary = queries.get_item_summary(connection, today=datetime.date(2026, 11, 1))
    assert summary.iloc[0]["cost_cents"] == 30000 * 1080 // 1800


def store_nzd_rates_for(connection, day: str) -> None:
    """Helper: USD and NZD rates for one date."""
    connection.execute(
        "INSERT INTO fx_rates VALUES (?, 'USD', 1080000, 't', 'now')", (day,)
    )
    connection.execute(
        "INSERT INTO fx_rates VALUES (?, 'NZD', 1800000, 't', 'now')", (day,)
    )


@pytest.mark.parametrize(
    ("field", "value", "words"),
    [
        ("amount", "-300.00 USD", "NZD"),
        ("amount", "abc", "Amount"),
        ("amount", "0", "Amount"),
        ("amount", "-1.001", "Amount"),
        ("txn_date", "2026-13-01", "Date"),
        ("description", " ", "Description"),
    ],
)
def test_bad_edits_are_refused(connection, account, field, value, words) -> None:
    """Check: each bad edit raises ManualEditError and changes nothing."""
    row = make_manual(connection, account)
    before = only_row(connection)

    with pytest.raises(ManualEditError, match=words):
        manual_entries.edit_manual_row(connection, row, field, value)

    assert only_row(connection) == before


def test_bank_rows_cannot_be_edited(connection, account) -> None:
    """Check: a bank row is refused with a plain message."""
    connection.execute(
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source, fingerprint, occurrence)"
        " VALUES (?, '2026-02-10', -500, 'NZD', 'BANK', 'bank', ?, 1)",
        (account, "f" * 64),
    )
    with pytest.raises(ManualEditError, match="bank"):
        manual_entries.edit_manual_row(connection, 1, "description", "x")


def test_edit_refusals_while_split_paired_or_linked(connection, account) -> None:
    """Check: split, transfer, and direction change while linked."""
    split_row = make_manual(connection, account, -1000)
    splits.split_transaction(
        connection, split_row, [splits.SplitPiece(-600), splits.SplitPiece(-400)]
    )
    with pytest.raises(ManualEditError, match="broken up"):
        manual_entries.edit_manual_row(connection, split_row, "amount", "-20.00")
    # The description is still free to change on a split row.
    manual_entries.edit_manual_row(connection, split_row, "description", "Renamed")

    linked = make_manual(connection, account, -500)
    couch = items.add_item(connection, "Couch")
    items.link_transaction(connection, linked, couch, "cost")
    with pytest.raises(ManualEditError, match="Unlink"):
        manual_entries.edit_manual_row(connection, linked, "amount", "5.00")
    manual_entries.edit_manual_row(connection, linked, "amount", "-9.00")

    other = records.add_account(
        connection, "Other", "Test Bank", "p1", "NZD", account_type="savings"
    )
    out_row = make_manual(connection, account, -700)
    in_row = records.add_transaction(
        connection, other, datetime.date(2026, 2, 10), 700, "NZD", "IN"
    )
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (out_row, in_row),
    )
    for field, value in (("amount", "-8.00"), ("txn_date", "2026-02-11")):
        with pytest.raises(ManualEditError, match="transfer"):
            manual_entries.edit_manual_row(connection, out_row, field, value)
    manual_entries.edit_manual_row(connection, out_row, "description", "Moved")


def test_detection_runs_after_an_edit(connection, account) -> None:
    """Check: fixing an amount lets a matching transfer be found."""
    other = records.add_account(
        connection, "Other", "Test Bank", "p1", "NZD", account_type="savings"
    )
    out_row = make_manual(connection, account, -9999)
    records.add_transaction(
        connection, other, datetime.date(2026, 2, 10), 5000, "NZD", "IN"
    )
    pairs = "SELECT COUNT(*) FROM transfer_pairs WHERE status = 'confirmed'"
    assert connection.execute(pairs).fetchone()[0] == 0

    manual_entries.edit_manual_row(connection, out_row, "amount", "-50.00")

    assert connection.execute(pairs).fetchone()[0] == 1


def test_adding_a_manual_row_that_completes_a_series_refreshes_the_findings(
    connection, account
) -> None:
    """Check: two stored charges plus a new third one are found as a series."""
    for day in ("2026-01-05", "2026-02-04"):
        add_entry(
            connection,
            account,
            date_text=day,
            amount_text="9.99",
            description="Streamco Plus",
        )
    assert connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0] == 0

    add_entry(
        connection,
        account,
        date_text="2026-03-06",
        amount_text="9.99",
        description="Streamco Plus",
    )

    assert connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0] == 3


def test_editing_a_manual_row_refreshes_the_findings(connection, account) -> None:
    """Check: correcting a date so it fits the pattern makes the series appear."""
    for day in ("2026-01-05", "2026-02-04", "2026-03-20"):
        add_entry(
            connection,
            account,
            date_text=day,
            amount_text="9.99",
            description="Streamco Plus",
        )
    assert connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0] == 0
    last_id = connection.execute(
        "SELECT MAX(transaction_id) FROM transactions"
    ).fetchone()[0]

    manual_entries.edit_manual_row(connection, last_id, "txn_date", "2026-03-06")

    assert connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0] == 3


def test_adding_and_editing_an_entry_run_shop_memory(connection, account) -> None:
    """A new or edited manual row is looked up in shop memory at once."""
    first = connection.execute(
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source) VALUES (?, '2026-01-05', -500, 'NZD', 'Corner Cafe 1',"
        " 'manual')",
        (account,),
    ).lastrowid
    records.save_correction(connection, first, None, "category", "dining")

    # Adding a row from the same merchant: remembered, and not waiting.
    assert add_entry(connection, account, description="Corner Cafe 2") == []
    added = connection.execute(
        "SELECT transaction_id FROM transactions ORDER BY transaction_id DESC"
    ).fetchone()[0]
    row = queries.get_effective_row(connection, added, None).iloc[0]
    assert (row["category"], row["category_source"]) == ("dining", "remembered")

    # Editing a row's description to a remembered merchant runs it again.
    other = add_entry(connection, account, description="Unrelated Place 9")
    assert other == []
    other_id = connection.execute(
        "SELECT transaction_id FROM transactions ORDER BY transaction_id DESC"
    ).fetchone()[0]
    manual_entries.edit_manual_row(connection, other_id, "description", "Corner Cafe 3")
    edited = queries.get_effective_row(connection, other_id, None).iloc[0]
    assert (edited["category"], edited["category_source"]) == ("dining", "remembered")


def test_the_add_another_command_is_no_category(connection, account) -> None:
    """Check: the drop-downs' last choice typed into the form."""
    problems = add_entry(connection, account, category="+ add another")
    assert problems == [
        "Category: '+ add another' is a choice in the drop-downs, not a name."
    ]
    count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert count == 0


def test_a_linked_row_cannot_change_direction(connection, add_txn) -> None:
    """Check: the edge case of 039; another amount or date is fine."""
    purchase, refund = add_txn(-9000), add_txn(4000)
    raw_refund_link(connection, (refund, None), (purchase, None))
    for row, flipped in ((purchase, "90.00"), (refund, "-40.00")):
        with pytest.raises(ManualEditError, match="Unlink it before changing"):
            manual_entries.edit_manual_row(connection, row, "amount", flipped)
        with pytest.raises(sqlite3.IntegrityError, match="money in and money out"):
            connection.execute(
                "UPDATE transactions SET amount_cents = -amount_cents"
                " WHERE transaction_id = ?",
                (row,),
            )
    manual_entries.edit_manual_row(connection, refund, "amount", "35.00")


def test_an_unlisted_category_is_refused(connection, account) -> None:
    """Check: nothing is stored and the message names it."""
    problems = add_entry(connection, account, category="no such thing")

    assert problems == [categories.unlisted_message("no such thing")]
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


@pytest.mark.parametrize("name", ["", None, "transfer", "uncategorized"])
def test_empty_and_built_in_categories_are_allowed(connection, account, name) -> None:
    """Check: the same choices a row can be given."""
    assert add_entry(connection, account, category=name) == []
