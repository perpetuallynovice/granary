"""Tests for saving a category or note from the grid (invented data only).

Covers `records.save_correction` and `queries.get_effective_row`: a correction
changes only the one field, never the raw bank row, survives a re-upload, and
clearing a piece cannot let the whole receipt's older text show through.
"""

import datetime
import sqlite3
from collections.abc import Callable

import pytest
from conftest import FIXED_UPLOAD_TIME, effective_row, schwab_checking_file
from stored_marks import store_mark

from finance import queries, records, uploads
from finance.splits import SplitPiece, split_transaction, undo_split

OVERRIDE_SQL = "SELECT * FROM overrides WHERE transaction_id = ?"
RAW_SQL = "SELECT * FROM transactions WHERE transaction_id = ?"


def _make_split(connection: sqlite3.Connection, transaction_id: int) -> list[int]:
    """Split an -8000 row into two pieces and return their split ids."""
    pieces = [SplitPiece(-5000, "groceries"), SplitPiece(-3000, "household")]
    return split_transaction(connection, transaction_id, pieces)


def test_setting_a_category_creates_an_override(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: setting a category creates an override."""
    transaction_id = add_txn(-8000)

    records.save_correction(connection, transaction_id, None, "category", "eating out")

    override = connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()
    assert override["category"] == "eating out"
    assert override["notes"] is None
    assert effective_row(connection, transaction_id)["category"] == "eating out"


def test_category_and_notes_do_not_disturb_each_other(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: category and notes do not disturb each other."""
    transaction_id = add_txn(-8000)

    records.save_correction(connection, transaction_id, None, "category", "dining")
    records.save_correction(connection, transaction_id, None, "notes", "with Sam")
    records.save_correction(connection, transaction_id, None, "category", "treats")

    row = effective_row(connection, transaction_id)
    assert row["category"] == "treats"
    assert row["notes"] == "with Sam"


def test_other_corrections_survive_an_edit(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: other corrections survive an edit."""
    transaction_id = add_txn(500)
    records.set_override(connection, transaction_id, paid_by="p2", for_whom="personal")
    records.set_money_in_kind(connection, transaction_id, "income")
    before = connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()

    records.save_correction(connection, transaction_id, None, "category", "gifts")
    records.save_correction(connection, transaction_id, None, "notes", "birthday")

    after = connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()
    for column in ("paid_by", "for_whom", "money_in_kind"):
        assert after[column] == before[column]


def test_text_is_trimmed(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: text is trimmed."""
    transaction_id = add_txn(-100)

    records.save_correction(connection, transaction_id, None, "category", "  dining  ")

    assert effective_row(connection, transaction_id)["category"] == "dining"


@pytest.mark.parametrize("empty_value", ["", "   ", None])
def test_clearing_a_row_sets_null(
    connection: sqlite3.Connection,
    add_txn: Callable[..., int],
    empty_value: str | None,
) -> None:
    """Check: clearing a row sets null."""
    transaction_id = add_txn(-100)
    records.save_correction(connection, transaction_id, None, "category", "dining")
    records.save_correction(connection, transaction_id, None, "notes", "note")

    records.save_correction(connection, transaction_id, None, "category", empty_value)
    records.save_correction(connection, transaction_id, None, "notes", empty_value)

    override = connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()
    assert override["category"] is None
    assert override["notes"] is None
    row = effective_row(connection, transaction_id)
    assert row["category"] == records.UNCATEGORIZED_CATEGORY
    assert row["notes"] is None


def test_clearing_without_an_override_creates_none(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: clearing without an override creates none."""
    transaction_id = add_txn(-100)

    records.save_correction(connection, transaction_id, None, "category", "")

    count = connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0]
    assert count == 0


def test_the_raw_row_never_changes(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: the raw row never changes."""
    transaction_id = add_txn(-8000)
    split_ids = _make_split(connection, add_txn(-8000))
    before = tuple(connection.execute(RAW_SQL, (transaction_id,)).fetchone())

    records.save_correction(connection, transaction_id, None, "category", "x")
    records.save_correction(connection, transaction_id, None, "notes", "y")
    records.save_correction(connection, transaction_id, None, "category", "")
    records.save_correction(connection, transaction_id + 1, split_ids[0], "notes", "z")

    assert tuple(connection.execute(RAW_SQL, (transaction_id,)).fetchone()) == before


def test_editing_a_piece_changes_only_that_piece(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: editing a piece changes only that piece."""
    transaction_id = add_txn(-8000)
    records.set_override(connection, transaction_id, category="whole receipt")
    first, second = _make_split(connection, transaction_id)

    records.save_correction(connection, transaction_id, first, "category", "snacks")

    assert effective_row(connection, transaction_id, first)["category"] == "snacks"
    assert effective_row(connection, transaction_id, second)["category"] == "household"
    override = connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()
    assert override["category"] == "whole receipt"


def test_clearing_a_piece_does_not_show_the_receipts_text(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: clearing a piece does not show the receipts text."""
    transaction_id = add_txn(-8000)
    records.set_override(connection, transaction_id, category="whole", notes="receipt")
    first, _ = _make_split(connection, transaction_id)
    records.save_correction(connection, transaction_id, first, "notes", "piece note")

    records.save_correction(connection, transaction_id, first, "category", "")
    records.save_correction(connection, transaction_id, first, "notes", None)

    row = effective_row(connection, transaction_id, first)
    assert row["category"] == records.UNCATEGORIZED_CATEGORY
    assert row["notes"] == ""


def test_a_piece_of_another_transaction_is_refused(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: a piece of another transaction is refused."""
    first_id = add_txn(-8000)
    second_id = add_txn(-8000)
    first_pieces = _make_split(connection, first_id)

    with pytest.raises(ValueError):
        records.save_correction(connection, second_id, first_pieces[0], "notes", "x")

    row = effective_row(connection, first_id, first_pieces[0])
    assert row["notes"] is None


@pytest.mark.parametrize("field", ["description", "amount_cents", "account_id"])
def test_other_fields_are_refused(
    connection: sqlite3.Connection, add_txn: Callable[..., int], field: str
) -> None:
    """Check: other fields are refused."""
    transaction_id = add_txn(-100)

    with pytest.raises(ValueError):
        records.save_correction(connection, transaction_id, None, field, "x")

    assert connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone() is None


def test_unknown_transaction_is_refused_by_the_database(
    connection: sqlite3.Connection,
) -> None:
    """Check: unknown transaction is refused by the database."""
    with pytest.raises(sqlite3.IntegrityError):
        records.save_correction(connection, 999, None, "category", "x")


def test_a_correction_survives_uploading_the_same_file_again(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: a correction survives uploading the same file again."""
    account = make_account("schwab_checking")
    file_bytes = schwab_checking_file(
        [
            ("10/08/2026", "Posted", "Test Cafe", "$12.00", ""),
            ("10/07/2026", "Posted", "Test Power", "$88.10", ""),
        ]
    )
    uploads.load_upload(
        connection, account, "a.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    transaction_id = connection.execute(
        "SELECT transaction_id FROM transactions WHERE description = 'Test Cafe'"
    ).fetchone()[0]
    records.save_correction(connection, transaction_id, None, "category", "eating out")
    records.save_correction(connection, transaction_id, None, "notes", "lunch")
    rows_before = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]

    again = uploads.load_upload(
        connection, account, "a.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    assert again.rows_added == 0
    rows_after = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert rows_after == rows_before
    row = effective_row(connection, transaction_id)
    assert (row["category"], row["notes"]) == ("eating out", "lunch")


def test_get_effective_row_matches_get_transactions_types(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: get effective row matches get transactions types."""
    whole_id = add_txn(-100)
    split_parent = add_txn(-8000)
    first, _ = _make_split(connection, split_parent)
    everything = queries.get_transactions(connection, queries.Filters.for_year(2026))

    whole = queries.get_effective_row(connection, whole_id, None)
    piece = queries.get_effective_row(connection, split_parent, first)

    for frame in (whole, piece):
        assert len(frame) == 1
        assert list(frame.columns) == queries.TRANSACTION_COLUMNS
        assert frame.dtypes.to_dict() == everything.dtypes.to_dict()


def test_get_effective_row_empty_cases(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: get effective row empty cases."""
    split_parent = add_txn(-8000)
    _make_split(connection, split_parent)

    unknown = queries.get_effective_row(connection, 999, None)
    now_split = queries.get_effective_row(connection, split_parent, None)

    for frame in (unknown, now_split):
        assert frame.empty
        assert list(frame.columns) == queries.TRANSACTION_COLUMNS


# --- The refund-or-income choice ------------------------------------------------


def _money_in_world(connection: sqlite3.Connection):
    """Helper: a checking account with +1200.00 and a card with +50.00 coming in."""
    checking = records.add_account(
        connection, "Check", "Test Bank", "p1", "USD", account_type="checking"
    )
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    when = datetime.date(2025, 3, 3)
    deposit = records.add_transaction(connection, checking, when, 120000, "USD", "DEP")
    refund = records.add_transaction(connection, card, when, 5000, "USD", "REF")
    records.set_override(connection, deposit, category="taxes")
    return deposit, refund


YEAR_2025 = queries.Filters.for_year(2025)


def _taxes_figures(connection: sqlite3.Connection) -> tuple[int, int]:
    """Helper: (income total, taxes spending) for 2025."""
    earned = queries.get_income_by_source(connection, YEAR_2025)["earned_cents"].sum()
    spent = queries.get_spending_by_category(connection, YEAR_2025)
    taxes = spent[spent["category"] == "taxes"]["spent_cents"].sum()
    return int(earned), int(taxes)


def test_a_deposit_changed_to_refund_moves_income_into_spending(
    connection: sqlite3.Connection,
) -> None:
    """Check: income falls and the category's spending falls."""
    deposit, refund = _money_in_world(connection)
    # The card's +50.00 is a refund by default, so it is not income.
    assert _taxes_figures(connection) == (120000, 0)

    records.save_correction(connection, deposit, None, "money_in_kind", "refund")

    assert _taxes_figures(connection) == (0, -120000)
    assert effective_row(connection, deposit)["money_in_kind"] == "refund"


def test_clearing_goes_back_to_the_account_default(
    connection: sqlite3.Connection,
) -> None:
    """Check: none and empty text clear it; other fields stay."""
    deposit, _ = _money_in_world(connection)
    records.save_correction(connection, deposit, None, "notes", "keep me")
    records.save_correction(connection, deposit, None, "money_in_kind", "refund")

    for cleared in (None, "", "   "):
        records.save_correction(connection, deposit, None, "money_in_kind", "refund")
        records.save_correction(connection, deposit, None, "money_in_kind", cleared)
        row = effective_row(connection, deposit)
        assert row["money_in_kind"] == "income"
        assert row["category"] == "taxes"
        assert row["notes"] == "keep me"


def test_a_card_refund_can_be_income(connection: sqlite3.Connection) -> None:
    """Check: income on a card row turns a refund into income."""
    _, refund = _money_in_world(connection)
    assert effective_row(connection, refund)["money_in_kind"] == "refund"
    records.save_correction(connection, refund, None, "money_in_kind", "income")
    assert effective_row(connection, refund)["money_in_kind"] == "income"


@pytest.mark.parametrize("bad_value", ["Refund", "transfer", "gift"])
def test_other_values_are_refused(
    connection: sqlite3.Connection, bad_value: str
) -> None:
    """Check: only refund and income are allowed; nothing is stored."""
    deposit, _ = _money_in_world(connection)
    before = connection.execute(OVERRIDE_SQL, (deposit,)).fetchone()
    with pytest.raises(ValueError):
        records.save_correction(connection, deposit, None, "money_in_kind", bad_value)
    assert tuple(connection.execute(OVERRIDE_SQL, (deposit,)).fetchone()) == tuple(
        before
    )


def test_money_out_rows_refuse_the_choice(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: a money-out row cannot be a refund or income."""
    spent = add_txn(-8000)
    with pytest.raises(ValueError, match="money coming in"):
        records.save_correction(connection, spent, None, "money_in_kind", "refund")
    assert connection.execute(OVERRIDE_SQL, (spent,)).fetchone() is None


def test_on_a_piece_the_whole_receipt_follows(connection: sqlite3.Connection) -> None:
    """Check: the choice for a piece is set on the receipt, for every piece."""
    deposit, _ = _money_in_world(connection)
    first, second = split_transaction(
        connection, deposit, [SplitPiece(100000, "taxes"), SplitPiece(20000, "gifts")]
    )

    records.save_correction(connection, deposit, first, "money_in_kind", "refund")

    assert effective_row(connection, deposit, first)["money_in_kind"] == "refund"
    assert effective_row(connection, deposit, second)["money_in_kind"] == "refund"
    raw = connection.execute(RAW_SQL, (deposit,)).fetchone()
    assert raw["amount_cents"] == 120000
    with pytest.raises(ValueError):
        records.save_correction(connection, deposit, 9999, "money_in_kind", "income")


# --- Paid by, funded by -------------------------------------------------------

PEOPLE_FIELDS = ("paid_by", "funded_by")


@pytest.mark.parametrize(
    ("field", "value"),
    [("paid_by", "p2"), ("funded_by", "p2")],
)
def test_new_fields_save_on_a_whole_row(
    connection: sqlite3.Connection,
    add_txn: Callable[..., int],
    field: str,
    value: str,
) -> None:
    """Check: each new field is stored on the row's override and shows in the view."""
    transaction_id = add_txn(-500)

    records.save_correction(connection, transaction_id, None, field, value)

    assert (
        connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()[field] == value
    )
    assert effective_row(connection, transaction_id)[field] == value


@pytest.mark.parametrize("field", PEOPLE_FIELDS)
def test_paid_by_and_funded_by_on_a_piece_reach_every_sibling(
    connection: sqlite3.Connection, add_txn: Callable[..., int], field: str
) -> None:
    """Check: the value is stored on the parent's override and all pieces follow."""
    transaction_id = add_txn(-8000)
    first, second = _make_split(connection, transaction_id)

    records.save_correction(connection, transaction_id, first, field, "p2")

    for piece in (first, second):
        assert effective_row(connection, transaction_id, piece)[field] == "p2"
    assert connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()[field] == "p2"


@pytest.mark.parametrize("field", PEOPLE_FIELDS)
@pytest.mark.parametrize("value", ["p1+p2", "nobody", "q"])
def test_bad_values_are_refused_and_nothing_is_stored(
    connection: sqlite3.Connection,
    add_txn: Callable[..., int],
    field: str,
    value: str,
) -> None:
    """Check: p1+p2 and unknown values raise ValueError before anything is written."""
    transaction_id = add_txn(-500)
    first, _ = _make_split(connection, add_txn(-8000))
    piece_parent = connection.execute(
        "SELECT parent_transaction_id FROM transaction_splits WHERE split_id = ?",
        (first,),
    ).fetchone()[0]

    with pytest.raises(ValueError):
        records.save_correction(connection, transaction_id, None, field, value)
    with pytest.raises(ValueError):
        records.save_correction(connection, piece_parent, first, field, value)

    assert connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone() is None
    assert connection.execute(OVERRIDE_SQL, (piece_parent,)).fetchone() is None
    assert effective_row(connection, piece_parent, first)["for_whom"] == "shared"


@pytest.mark.parametrize("field", PEOPLE_FIELDS)
def test_a_piece_of_another_transaction_is_refused_for_new_fields(
    connection: sqlite3.Connection, add_txn: Callable[..., int], field: str
) -> None:
    """Check: the piece must belong to the transaction, for every new field."""
    first_id = add_txn(-8000)
    second_id = add_txn(-8000)
    first_pieces = _make_split(connection, first_id)

    with pytest.raises(ValueError):
        records.save_correction(connection, second_id, first_pieces[0], field, "p2")

    assert connection.execute(OVERRIDE_SQL, (second_id,)).fetchone() is None
    assert connection.execute(OVERRIDE_SQL, (first_id,)).fetchone() is None
    assert effective_row(connection, first_id, first_pieces[0])["for_whom"] == "shared"


def test_clearing_a_whole_row_goes_back_to_the_defaults(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: blank paid_by is the owner, funded_by none."""
    transaction_id = add_txn(-500)
    store_mark(connection, transaction_id, None, "personal")
    for field, value in (("paid_by", "p2"), ("funded_by", "p2")):
        records.save_correction(connection, transaction_id, None, field, value)

    for field in ("paid_by", "funded_by"):
        records.save_correction(connection, transaction_id, None, field, "  ")

    row = effective_row(connection, transaction_id)
    assert row["for_whom"] == "personal"
    assert row["paid_by"] == "p1"
    assert row["funded_by"] is None


def test_clearing_paid_by_and_funded_by_on_a_piece_clears_the_parent(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: clearing from a piece clears the parent's override for all pieces."""
    transaction_id = add_txn(-8000)
    first, second = _make_split(connection, transaction_id)
    for field in PEOPLE_FIELDS:
        records.save_correction(connection, transaction_id, first, field, "p2")

    for field in PEOPLE_FIELDS:
        records.save_correction(connection, transaction_id, first, field, "")

    row = effective_row(connection, transaction_id, second)
    assert row["paid_by"] == "p1"
    assert row["funded_by"] is None


def test_set_override_leaves_funded_by_alone_and_remove_clears_it(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: set_override does not touch funded_by; remove_override deletes it."""
    transaction_id = add_txn(-500)
    records.save_correction(connection, transaction_id, None, "funded_by", "p2")

    records.set_override(connection, transaction_id, category="fun", paid_by="p1")
    stored = connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone()
    assert stored["funded_by"] == "p2"

    records.remove_override(connection, transaction_id)
    assert effective_row(connection, transaction_id)["funded_by"] is None


def test_new_edits_survive_uploading_the_same_file_again(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: for_whom, paid_by, and funded_by survive a re-upload."""
    account = make_account("schwab_checking")
    file_bytes = schwab_checking_file(
        [("10/08/2026", "Posted", "Test Cafe", "$12.00", "")]
    )
    uploads.load_upload(
        connection, account, "a.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )
    transaction_id = connection.execute(
        "SELECT transaction_id FROM transactions"
    ).fetchone()[0]
    raw_before = tuple(connection.execute(RAW_SQL, (transaction_id,)).fetchone())
    store_mark(connection, transaction_id, None, "personal")
    for field, value in (("paid_by", "p2"), ("funded_by", "p2")):
        records.save_correction(connection, transaction_id, None, field, value)

    uploads.load_upload(
        connection, account, "a.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    row = effective_row(connection, transaction_id)
    assert (row["for_whom"], row["paid_by"], row["funded_by"]) == (
        "personal",
        "p2",
        "p2",
    )
    assert (
        tuple(connection.execute(RAW_SQL, (transaction_id,)).fetchone()) == raw_before
    )


def test_paid_by_and_funded_by_survive_undo_split(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: the parent's override is untouched by undoing the split."""
    transaction_id = add_txn(-8000)
    first, _ = _make_split(connection, transaction_id)
    for field in PEOPLE_FIELDS:
        records.save_correction(connection, transaction_id, first, field, "p2")

    undo_split(connection, transaction_id)

    row = effective_row(connection, transaction_id)
    assert (row["paid_by"], row["funded_by"]) == ("p2", "p2")


# --- Only listed categories can be chosen --------------------------------------


def test_an_unlisted_category_is_refused_and_nothing_is_written(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: saving a category that is not in the list raises and writes nothing."""
    transaction_id = add_txn(-8000)
    with pytest.raises(ValueError, match="not in the category list"):
        records.save_correction(
            connection, transaction_id, None, "category", "NotListed"
        )
    assert connection.execute(OVERRIDE_SQL, (transaction_id,)).fetchone() is None


@pytest.mark.parametrize("value", ["groceries", "transfer", "uncategorized"])
def test_listed_and_special_categories_are_accepted(
    connection: sqlite3.Connection, add_txn: Callable[..., int], value: str
) -> None:
    """Check: a listed name, `transfer`, and `uncategorized` can be chosen."""
    transaction_id = add_txn(-8000)
    records.save_correction(connection, transaction_id, None, "category", value)
    assert effective_row(connection, transaction_id)["category"] == value


def test_clearing_a_category_is_always_accepted(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: clearing (empty text) is not a category choice, so it is allowed."""
    transaction_id = add_txn(-8000)
    records.save_correction(connection, transaction_id, None, "category", "groceries")
    records.save_correction(connection, transaction_id, None, "category", "  ")
    assert effective_row(connection, transaction_id)["category"] == "uncategorized"


def test_an_unlisted_category_on_a_piece_is_refused(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: the list is enforced for a piece's category too."""
    transaction_id = add_txn(-8000)
    piece_ids = _make_split(connection, transaction_id)
    with pytest.raises(ValueError, match="not in the category list"):
        records.save_correction(
            connection, transaction_id, piece_ids[0], "category", "NotListed"
        )
