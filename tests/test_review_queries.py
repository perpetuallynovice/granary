"""Tests for the view's group and review columns, and the Review list.

Invented data only. `monthly_charges` rows are inserted with plain SQL, so
these tests do not depend on the monthly-detection code in `finance/recurring.py`.
Which rows wait, and why, is written down at the top of `finance/views.sql`.
"""

import datetime
import sqlite3
from pathlib import Path

import pandas as pd
import pytest
from conftest import effective_row, insert_claude_suggestion, insert_remembered

from finance import (
    categories,
    category_jobs,
    claude_suggestions,
    db,
    queries,
    records,
    rules,
    settings,
    splits,
    transfers,
)
from finance.queries import Filters
from finance.splits import SplitPiece

DAY = datetime.date(2025, 6, 15)
YEAR = Filters.for_year(2025)
VIEWS_FILE = Path(db.__file__).parent / "views.sql"


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "K Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


def add_row(
    connection: sqlite3.Connection, account_id: int, description: str, cents: int = -999
) -> int:
    """Helper: add one manual USD row on a fixed day."""
    return records.add_transaction(
        connection, account_id, DAY, cents, "USD", description
    )


def mark_monthly(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Helper: store a monthly finding for a row, as `recurring` would."""
    connection.execute(
        "INSERT INTO monthly_charges VALUES (?, 'TEST MERCHANT', 999, 'USD', 3)",
        (transaction_id,),
    )


def check_row(connection: sqlite3.Connection, transaction_id: int, expected: tuple):
    """Helper: compare category, source, review flag, reason and is_monthly."""
    row = effective_row(connection, transaction_id)
    # A missing reason may come back as None or as a pandas "not a value".
    reason = None if pd.isna(row["review_reason"]) else row["review_reason"]
    found = (
        row["category"],
        row["category_source"],
        int(row["needs_review"]),
        reason,
        int(row["is_monthly"]),
    )
    assert found == expected


# --- The decision table, one test per row (whole rows) -------------------------


def test_row_hand_choice_wins_and_never_waits(connection, card) -> None:
    """Table row 1: a hand category beats rule and monthly; no review."""
    rules.add_rule(connection, "SHOP", "groceries", needs_review=True)
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    records.save_correction(connection, row_id, None, "category", "gifts")
    check_row(connection, row_id, ("gifts", "hand", 0, None, 1))


def test_row_hand_choice_uncategorized_never_waits(connection, card) -> None:
    """Table row 1: a stored `uncategorized` is a hand choice too; no review."""
    row_id = add_row(connection, card, "SHOP ONE")
    records.save_correction(connection, row_id, None, "category", "uncategorized")
    check_row(connection, row_id, ("uncategorized", "hand", 0, None, 0))


def test_row_confirmed_transfer_never_waits(connection, card) -> None:
    """Table row 2: a confirmed pair gives `transfer`; no review, even if monthly."""
    other = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    out_id = add_row(connection, other, "CARD PAYMENT", -5000)
    in_id = add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    mark_monthly(connection, out_id)
    check_row(connection, out_id, ("transfer", "transfer", 0, None, 1))
    check_row(connection, in_id, ("transfer", "transfer", 0, None, 0))


def test_row_rule_review_off(connection, card) -> None:
    """Table row 3: a rule, review off: its category, source rule, no review."""
    rules.add_rule(connection, "SHOP", "groceries")
    row_id = add_row(connection, card, "SHOP ONE")
    check_row(connection, row_id, ("groceries", "rule", 0, None, 0))


def test_row_rule_review_on(connection, card) -> None:
    """Table row 4: a rule, review on: waits with reason `rule`."""
    rules.add_rule(connection, "SHOP", "groceries", needs_review=True)
    row_id = add_row(connection, card, "SHOP ONE")
    check_row(connection, row_id, ("groceries", "rule", 1, "rule", 0))


def test_row_rule_and_monthly_review_off(connection, card) -> None:
    """Table row 5: rule + monthly, review off: rule's category, source monthly."""
    rules.add_rule(connection, "SHOP", "groceries")
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    check_row(connection, row_id, ("groceries", "monthly", 0, None, 1))


def test_row_rule_and_monthly_review_on(connection, card) -> None:
    """Table row 6: rule + monthly, review on: waits with reason `rule`."""
    rules.add_rule(connection, "SHOP", "groceries", needs_review=True)
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    check_row(connection, row_id, ("groceries", "monthly", 1, "rule", 1))


def test_row_monthly_without_a_rule_is_uncategorized(connection, card) -> None:
    """Table row 7: monthly, no rule: the default, waits with reason `monthly`."""
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    check_row(connection, row_id, ("uncategorized", "monthly", 1, "monthly", 1))


def test_row_with_nothing_is_uncategorized_and_waits(connection, card) -> None:
    """Table row 8: nothing decides: `uncategorized`, waits with reason `none`."""
    row_id = add_row(connection, card, "SHOP ONE")
    check_row(connection, row_id, ("uncategorized", "none", 1, "none", 0))


# --- Pieces of a split receipt -------------------------------------------------


def make_split(connection: sqlite3.Connection, card: int, pieces: list[SplitPiece]):
    """Helper: add a -10000 receipt and split it; return (receipt id, piece ids)."""
    receipt = add_row(connection, card, "BIG SHOP 77", -10000)
    return receipt, splits.split_transaction(connection, receipt, pieces)


def piece_row(connection: sqlite3.Connection, receipt: int, split_id: int) -> dict:
    """Helper: one piece's effective row as a dict."""
    return effective_row(connection, receipt, split_id)


def test_piece_with_its_own_category_is_hand(connection, card) -> None:
    """Pieces: a piece's own category is a hand choice; it does not wait."""
    pieces = [SplitPiece(-6000, "groceries"), SplitPiece(-4000, None)]
    receipt, ids = make_split(connection, card, pieces)
    row = piece_row(connection, receipt, ids[0])
    assert (row["category_source"], int(row["needs_review"])) == ("hand", 0)
    assert int(row["is_monthly"]) == 0


def test_piece_follows_the_receipts_hand_choice(connection, card) -> None:
    """Pieces: the receipt's hand category covers a piece with none; no review."""
    receipt, ids = make_split(connection, card, [SplitPiece(-6000), SplitPiece(-4000)])
    records.save_correction(connection, receipt, None, "category", "gifts")
    row = piece_row(connection, receipt, ids[1])
    assert (row["category"], row["category_source"]) == ("gifts", "hand")
    assert int(row["needs_review"]) == 0


def test_piece_decided_by_a_rule_uses_the_rules_flag(connection, card) -> None:
    """Pieces: a rule decides; the review flag is the rule's, reason `rule`."""
    rules.add_rule(connection, "BIG SHOP", "groceries", needs_review=True)
    receipt, ids = make_split(connection, card, [SplitPiece(-6000), SplitPiece(-4000)])
    row = piece_row(connection, receipt, ids[0])
    assert (row["category"], int(row["needs_review"]), row["review_reason"]) == (
        "groceries",
        1,
        "rule",
    )


def test_piece_with_nothing_waits_with_reason_none(connection, card) -> None:
    """Pieces: no hand choice and no rule: `uncategorized`, waits, reason `none`."""
    receipt, ids = make_split(connection, card, [SplitPiece(-6000), SplitPiece(-4000)])
    row = piece_row(connection, receipt, ids[0])
    assert (row["category"], int(row["needs_review"]), row["review_reason"]) == (
        "uncategorized",
        1,
        "none",
    )


# --- category_group ------------------------------------------------------------


def test_category_group_comes_from_the_list(connection, card) -> None:
    """Group: a listed name gives its group; the two built-in names are fixed."""
    row_id = add_row(connection, card, "SHOP ONE")
    records.save_correction(connection, row_id, None, "category", "groceries")
    assert effective_row(connection, row_id)["category_group"] == "Test food"
    records.save_correction(connection, row_id, None, "category", "transfer")
    assert effective_row(connection, row_id)["category_group"] == "Transfer"
    records.save_correction(connection, row_id, None, "category", "uncategorized")
    assert effective_row(connection, row_id)["category_group"] == "Uncategorized"


def test_a_moved_category_moves_its_rows(connection, card) -> None:
    """Group: changing the category's group changes its rows' group at once."""
    row_id = add_row(connection, card, "SHOP ONE")
    records.save_correction(connection, row_id, None, "category", "groceries")
    connection.execute(
        "UPDATE categories SET group_name = 'Elsewhere' WHERE name = 'groceries'"
    )
    assert effective_row(connection, row_id)["category_group"] == "Elsewhere"


def test_an_old_unlisted_name_is_no_group_and_still_counts(connection, card) -> None:
    """Group: an unlisted old name shows as `No group` and is still spent money."""
    row_id = add_row(connection, card, "SHOP ONE", -4000)
    # `set_override` does not check the list, like data from before the list.
    records.set_override(connection, row_id, category="long-gone")
    assert effective_row(connection, row_id)["category_group"] == categories.NO_GROUP
    spending = queries.get_spending_by_category(connection, YEAR)
    assert dict(zip(spending["category"], spending["spent_cents"], strict=True)) == {
        "long-gone": 4000
    }


# --- The Python names and the SQL literals must agree --------------------------


def test_the_view_literals_match_the_python_constants() -> None:
    """Check: the special names and groups in views.sql match categories.py."""
    text = VIEWS_FILE.read_text(encoding="utf-8")
    assert f"'{categories.NO_GROUP}'" in text
    assert f"'{categories.TRANSFER_GROUP}'" in text
    assert f"'{categories.UNCATEGORIZED_GROUP}'" in text
    assert f"'{categories.TRANSFER_NAME}'" in text
    assert f"'{categories.UNCATEGORIZED_NAME}'" in text


def test_the_monthly_default_is_what_the_view_gives(connection, card) -> None:
    """Check: a monthly row gets the category stored in the settings."""
    # A real category: "uncategorized" is also what a row gets when nothing decides.
    settings.set_monthly_default(connection, "misc")
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    row = effective_row(connection, row_id)
    assert row["category"] == "misc"


def test_the_new_columns_are_in_get_transactions(connection, card) -> None:
    """Check: get_transactions carries the four new columns with whole-number flags."""
    add_row(connection, card, "SHOP ONE")
    frame = queries.get_transactions(connection, YEAR)
    for column in ["category_group", "is_monthly", "needs_review", "review_reason"]:
        assert column in frame.columns
    assert str(frame["needs_review"].dtype) == "int64"
    assert str(frame["is_monthly"].dtype) == "int64"


# --- The Review list (get_review_rows) -----------------------------------------


def review_ids(connection: sqlite3.Connection) -> list[tuple[int, int | None]]:
    """Helper: the (transaction, piece) of every waiting row, as listed."""
    frame = queries.get_review_rows(connection)
    return [
        (int(row.transaction_id), None if pd.isna(row.split_id) else int(row.split_id))
        for row in frame.itertuples()
    ]


def test_the_review_list_has_its_columns(connection, card) -> None:
    """Check: the list has exactly the documented columns, even when empty."""
    assert list(queries.get_review_rows(connection).columns) == queries.REVIEW_COLUMNS


def test_a_review_rule_row_is_listed_with_its_suggestion(connection, card) -> None:
    """Check: a rule-flagged row lists with reason `rule` and still counts."""
    rules.add_rule(connection, "SHOP", "groceries", needs_review=True)
    row_id = add_row(connection, card, "SHOP ONE", -4000)

    frame = queries.get_review_rows(connection)

    assert len(frame) == 1
    row = frame.iloc[0]
    assert row["transaction_id"] == row_id
    assert row["suggested_category"] == "groceries"
    assert row["suggested_group"] == "Test food"
    assert row["review_reason"] == "rule"
    assert row["rule_pattern"] == "SHOP"
    assert row["account_name"] == "K Card"
    spending = queries.get_spending_by_category(connection, YEAR)
    assert dict(zip(spending["category"], spending["spent_cents"], strict=True)) == {
        "groceries": 4000
    }


def test_a_row_with_no_category_is_listed_without_a_suggestion(
    connection, card
) -> None:
    """Check: a row nothing decided lists with reason `none`, suggestion blank."""
    add_row(connection, card, "SHOP ONE")
    row = queries.get_review_rows(connection).iloc[0]
    assert row["review_reason"] == "none"
    assert pd.isna(row["suggested_category"])
    assert pd.isna(row["suggested_group"])


def test_money_in_with_no_category_is_listed(connection, card) -> None:
    """Check: a money-in row with no category waits too."""
    row_id = add_row(connection, card, "SOMETHING IN", 2500)
    assert review_ids(connection) == [(row_id, None)]


def test_the_list_ignores_dates(connection, card) -> None:
    """Check: a 2019 row waits no matter which dates the page has chosen."""
    rules.add_rule(connection, "OLD", "groceries", needs_review=True)
    old_id = records.add_transaction(
        connection, card, datetime.date(2019, 1, 2), -500, "USD", "OLD SHOP"
    )
    assert review_ids(connection) == [(old_id, None)]
    assert queries.get_transactions(connection, YEAR).empty


def test_the_list_is_newest_first_then_by_id_and_piece(connection, card) -> None:
    """Check: ordering is date descending, then transaction id, then piece number."""
    older = records.add_transaction(
        connection, card, datetime.date(2025, 1, 1), -100, "USD", "A"
    )
    newer = records.add_transaction(
        connection, card, datetime.date(2025, 3, 1), -100, "USD", "B"
    )
    same_day = records.add_transaction(
        connection, card, datetime.date(2025, 3, 1), -100, "USD", "C"
    )
    assert review_ids(connection) == [(newer, None), (same_day, None), (older, None)]


def test_count_matches_the_list_and_labels_are_exact(connection, card) -> None:
    """Check: count_review_rows equals the list length; labels are as agreed."""
    add_row(connection, card, "ONE")
    add_row(connection, card, "TWO")
    assert queries.count_review_rows(connection) == 2
    assert len(queries.get_review_rows(connection)) == 2
    assert queries.REVIEW_REASON_LABELS == {
        "rule": "rule asks for review",
        "monthly": "monthly charge, no rule",
        "none": "no category",
    }


def test_a_monthly_row_without_a_rule_is_listed(connection, card) -> None:
    """Check: a monthly charge no rule names lists with reason `monthly`.

    Nothing is suggested, so Accept suggestion cannot file it as uncategorized.
    """
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    row = queries.get_review_rows(connection).iloc[0]
    assert row["review_reason"] == "monthly"
    assert pd.isna(row["suggested_category"])
    assert pd.isna(row["suggested_group"])


def test_a_chosen_monthly_default_is_suggested(connection, card) -> None:
    """Check: a real category chosen on the Settings page is still suggested."""
    settings.set_monthly_default(connection, "misc")
    mark_monthly(connection, add_row(connection, card, "SHOP ONE"))
    row = queries.get_review_rows(connection).iloc[0]
    assert (row["suggested_category"], row["review_reason"]) == ("misc", "monthly")


# --- Hand choices never come back -----------------------------------------------


def test_a_row_chosen_by_hand_leaves_the_list_for_good(connection, card) -> None:
    """Check: choosing a category removes the row, whatever later changes."""
    rules.add_rule(connection, "SHOP", "groceries", needs_review=True)
    flagged = add_row(connection, card, "SHOP ONE")
    monthly = add_row(connection, card, "OTHER ONE")
    mark_monthly(connection, monthly)
    nothing = add_row(connection, card, "THIRD ONE")
    assert len(review_ids(connection)) == 3

    for row_id in (flagged, monthly, nothing):
        records.save_correction(connection, row_id, None, "category", "gifts")
    assert review_ids(connection) == []

    # Later changes to rules and findings must not bring any of them back.
    rules.add_rule(connection, "OTHER", "household", needs_review=True)
    rules.add_rule(connection, "THIRD", "household", needs_review=True)
    connection.execute("UPDATE rules SET needs_review = 1")
    connection.execute("DELETE FROM monthly_charges")
    mark_monthly(connection, monthly)
    assert review_ids(connection) == []


def test_choosing_uncategorized_by_hand_also_removes_the_row(connection, card) -> None:
    """Check: saying "leave it" (uncategorized) is a decision too."""
    row_id = add_row(connection, card, "SHOP ONE")
    records.save_correction(connection, row_id, None, "category", "uncategorized")
    assert review_ids(connection) == []


def test_a_confirmed_transfer_is_never_listed(connection, card) -> None:
    """Check: both halves of a confirmed pair stay off the list."""
    other = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    add_row(connection, other, "CARD PAYMENT", -5000)
    add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    assert review_ids(connection) == []


def test_a_split_parent_is_never_listed_but_its_open_pieces_are(
    connection, card
) -> None:
    """Check: the receipt is not listed; a piece with a category is not either."""
    receipt = add_row(connection, card, "BIG SHOP", -10000)
    ids = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000, "groceries"), SplitPiece(-4000)]
    )
    assert review_ids(connection) == [(receipt, ids[1])]


def test_choosing_for_a_piece_removes_only_that_piece(connection, card) -> None:
    """Check: a piece's own choice leaves the list; the receipt row is unaffected."""
    receipt = add_row(connection, card, "BIG SHOP", -10000)
    ids = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    assert review_ids(connection) == [(receipt, ids[0]), (receipt, ids[1])]
    records.save_correction(connection, receipt, ids[0], "category", "gifts")
    assert review_ids(connection) == [(receipt, ids[1])]


# --- Monthly charges found for real ---------------------------------------------


def add_monthly_series(
    connection: sqlite3.Connection, account_id: int, description: str, cents: int
) -> list[int]:
    """Helper: add four rows 30 days apart and find the series for real."""
    ids = []
    when = datetime.date(2025, 1, 5)
    for _ in range(4):
        ids.append(
            records.add_transaction(
                connection, account_id, when, cents, "USD", description
            )
        )
        when += datetime.timedelta(days=30)
    with db.write_transaction(connection):
        category_jobs.refresh_monthly_charges(connection)
    return ids


def test_a_phone_rule_gives_a_monthly_series_its_category(connection, card) -> None:
    """Check: a rule names the series: Phone, its group, source monthly."""
    categories.add_category(connection, "Phone", "Subscriptions")
    rules.add_rule(connection, "SAMPLE MOBILE", "Phone")
    ids = add_monthly_series(connection, card, "SAMPLE MOBILE AND INTERNET", -4500)

    row = effective_row(connection, ids[0])

    assert row["category"] == "Phone"
    assert row["category_group"] == "Subscriptions"
    assert (row["category_source"], int(row["is_monthly"])) == ("monthly", 1)
    assert int(row["needs_review"]) == 0
    assert review_ids(connection) == []


def test_a_monthly_series_without_a_rule_waits_as_monthly(connection, card) -> None:
    """Check: no rule: still found, listed with reason `monthly`."""
    ids = add_monthly_series(connection, card, "STREAMCO PLUS", -999)
    assert review_ids(connection) == [(row_id, None) for row_id in reversed(ids)]
    first = queries.get_review_rows(connection).iloc[0]
    assert first["review_reason"] == "monthly"
    check_row(connection, ids[0], ("uncategorized", "monthly", 1, "monthly", 1))


def test_a_rent_rule_gives_rent_not_the_default(connection, card) -> None:
    """Check: a monthly charge a Rent rule names is Rent, in Housing."""
    categories.add_category(connection, "Rent", "Housing")
    rules.add_rule(connection, "LANDLORD", "Rent")
    ids = add_monthly_series(connection, card, "LANDLORD CO", -120000)
    row = effective_row(connection, ids[0])
    assert (row["category"], row["category_group"]) == ("Rent", "Housing")


def test_a_fitness_rule_beats_the_monthly_default(connection, card) -> None:
    """Check: a Fitness rule wins over the default for a monthly series."""
    categories.add_category(connection, "Fitness", "Health")
    rules.add_rule(connection, "FIT GYM", "Fitness")
    ids = add_monthly_series(connection, card, "FIT GYM CLUB", -3000)
    assert effective_row(connection, ids[2])["category"] == "Fitness"


def test_a_review_rule_on_a_monthly_series_lists_with_reason_rule(
    connection, card
) -> None:
    """Check: a review-on rule on a monthly series waits, reason `rule`."""
    categories.add_category(connection, "Phone", "Subscriptions")
    rules.add_rule(connection, "SAMPLE MOBILE", "Phone", needs_review=True)
    add_monthly_series(connection, card, "SAMPLE MOBILE AND INTERNET", -4500)
    frame = queries.get_review_rows(connection)
    assert len(frame) == 4
    assert set(frame["review_reason"]) == {"rule"}
    assert set(frame["suggested_category"]) == {"Phone"}


def test_a_hand_choice_on_one_monthly_charge_keeps_the_series(connection, card) -> None:
    """Check: choosing by hand on one charge does not break the series."""
    ids = add_monthly_series(connection, card, "STREAMCO PLUS", -999)
    records.save_correction(connection, ids[0], None, "category", "gifts")
    with db.write_transaction(connection):
        category_jobs.refresh_monthly_charges(connection)
    count = connection.execute("SELECT COUNT(*) FROM monthly_charges").fetchone()[0]
    assert count == 4
    assert effective_row(connection, ids[0])["category"] == "gifts"


# --- Shop memory in the decision table ------------------------------------------
#
# These tests put a remembered category straight into `category_suggestions` with
# `insert_remembered`, so they need no history. Each test is one line of the category
# order written at the top of `finance/views.sql`.


def test_hand_choice_beats_shop_memory(connection, card) -> None:
    """A hand choice wins over a remembered category; never waits."""
    row_id = add_row(connection, card, "SHOP ONE")
    insert_remembered(connection, row_id, "dining")
    records.save_correction(connection, row_id, None, "category", "gifts")
    check_row(connection, row_id, ("gifts", "hand", 0, None, 0))


def test_confirmed_transfer_beats_shop_memory(connection, card) -> None:
    """A confirmed transfer pair beats a remembered category, on both halves."""
    other = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    out_id = add_row(connection, other, "CARD PAYMENT", -5000)
    in_id = add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    insert_remembered(connection, out_id, "dining")
    insert_remembered(connection, in_id, "dining")
    check_row(connection, out_id, ("transfer", "transfer", 0, None, 0))
    check_row(connection, in_id, ("transfer", "transfer", 0, None, 0))


def test_rule_beats_shop_memory(connection, card) -> None:
    """A rule outranks memory, with review off and with review on."""
    rules.add_rule(connection, "SHOP", "groceries")
    quiet = add_row(connection, card, "SHOP ONE")
    insert_remembered(connection, quiet, "dining")
    check_row(connection, quiet, ("groceries", "rule", 0, None, 0))

    rules.add_rule(connection, "LOUD", "groceries", needs_review=True)
    loud = add_row(connection, card, "LOUD ONE")
    insert_remembered(connection, loud, "dining")
    check_row(connection, loud, ("groceries", "rule", 1, "rule", 0))


def test_a_remembered_plain_row_does_not_wait(connection, card) -> None:
    """Shop memory gives its category, `remembered`, not waiting."""
    row_id = add_row(connection, card, "SHOP ONE")
    insert_remembered(connection, row_id, "dining")
    check_row(connection, row_id, ("dining", "remembered", 0, None, 0))


def test_shop_memory_on_a_monthly_row_beats_the_default(connection, card) -> None:
    """Memory comes before the monthly default."""
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    insert_remembered(connection, row_id, "dining")
    check_row(connection, row_id, ("dining", "remembered", 0, None, 1))


def test_monthly_row_nothing_names_is_uncategorized(connection, card) -> None:
    """No rule and no memory: `uncategorized`, waiting as `monthly`."""
    row_id = add_row(connection, card, "SHOP ONE")
    mark_monthly(connection, row_id)
    check_row(connection, row_id, ("uncategorized", "monthly", 1, "monthly", 1))


def test_a_row_nothing_decides_is_uncategorized_and_waits(connection, card) -> None:
    """Nothing at all: `uncategorized`, `none`, waiting as `none`."""
    row_id = add_row(connection, card, "SHOP ONE")
    check_row(connection, row_id, ("uncategorized", "none", 1, "none", 0))
    assert effective_row(connection, row_id)["category_group"] == "Uncategorized"


# --- Pieces and the new view columns -------------------------------------------


def test_piece_reads_its_own_memory_not_the_receipts(connection, card) -> None:
    """A piece with no category takes ITS remembered one, never the receipt's."""
    receipt, ids = make_split(connection, card, [SplitPiece(-6000), SplitPiece(-4000)])
    # The receipt's own whole-row entry must not leak onto its pieces.
    insert_remembered(connection, receipt, "gifts")
    insert_remembered(connection, receipt, "dining", split_id=ids[0])
    first = piece_row(connection, receipt, ids[0])
    second = piece_row(connection, receipt, ids[1])
    assert (first["category"], first["category_source"]) == ("dining", "remembered")
    assert int(first["needs_review"]) == 0
    assert (second["category"], second["category_source"]) == ("uncategorized", "none")


def test_piece_with_its_own_category_ignores_shop_memory(connection, card) -> None:
    """A piece's own category is a hand choice, whatever was remembered."""
    pieces = [SplitPiece(-6000, "groceries"), SplitPiece(-4000, None)]
    receipt, ids = make_split(connection, card, pieces)
    insert_remembered(connection, receipt, "dining", split_id=ids[0])
    row = piece_row(connection, receipt, ids[0])
    assert (row["category"], row["category_source"]) == ("groceries", "hand")


def test_the_view_has_no_model_columns(connection) -> None:
    """The five columns of the model's guesses are gone from the view."""
    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(v_effective_transactions)")
    }
    assert "bank_category" in columns
    assert not {name for name in columns if "guess" in name or "confidence" in name}


def test_bank_category_shows_in_the_view_and_for_a_piece(connection, card) -> None:
    """Columns: `bank_category` shows on a whole row and on each piece."""
    whole = connection.execute(
        "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
        " description, source, fingerprint, occurrence, bank_category)"
        " VALUES (?, '2025-06-15', -10000, 'USD', 'BIG SHOP', 'bank', 'f', 1,"
        " 'Dining')",
        (card,),
    ).lastrowid
    assert effective_row(connection, whole)["bank_category"] == "Dining"
    ids = splits.split_transaction(
        connection, whole, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    assert piece_row(connection, whole, ids[0])["bank_category"] == "Dining"


def test_a_new_rule_outranks_shop_memory_without_a_new_run(connection, card) -> None:
    """A rule added later wins at once; deleting it brings memory's answer back."""
    row_id = add_row(connection, card, "SHOP ONE")
    insert_remembered(connection, row_id, "dining")
    check_row(connection, row_id, ("dining", "remembered", 0, None, 0))

    rule_id = rules.add_rule(connection, "SHOP", "groceries")
    check_row(connection, row_id, ("groceries", "rule", 0, None, 0))

    rules.delete_rule(connection, rule_id)
    check_row(connection, row_id, ("dining", "remembered", 0, None, 0))


# --- What the Review list suggests ---------------------------------------------


def review_row(connection: sqlite3.Connection, transaction_id: int) -> pd.Series:
    """Helper: one waiting row from `get_review_rows`."""
    frame = queries.get_review_rows(connection)
    matches = frame[frame["transaction_id"] == transaction_id]
    assert len(matches) == 1
    return matches.iloc[0]


def test_each_reason_gives_its_own_suggestion(connection, card) -> None:
    """Review list: the rule's category, or nothing to suggest."""
    rules.add_rule(connection, "LOUD", "groceries", needs_review=True)
    ruled = add_row(connection, card, "LOUD SHOP")
    monthly = add_row(connection, card, "MONTH SHOP")
    mark_monthly(connection, monthly)
    nothing = add_row(connection, card, "PLAIN SHOP")

    for row_id, reason in ((ruled, "rule"), (monthly, "monthly"), (nothing, "none")):
        assert review_row(connection, row_id)["review_reason"] == reason
    assert review_row(connection, ruled)["suggested_category"] == "groceries"
    assert review_row(connection, ruled)["suggested_group"] == "Test food"
    assert pd.isna(review_row(connection, monthly)["suggested_category"])
    assert pd.isna(review_row(connection, nothing)["suggested_category"])
    assert pd.isna(review_row(connection, nothing)["suggested_group"])


def test_a_remembered_row_is_not_listed(connection, card) -> None:
    """Review list: a remembered row never waits."""
    remembered = add_row(connection, card, "REMEMBERED SHOP")
    insert_remembered(connection, remembered, "dining")
    assert queries.get_review_rows(connection).empty
    assert queries.count_review_rows(connection) == 0


def test_accepting_a_suggestion_saves_an_override(connection, card) -> None:
    """Accept suggestion saves the suggested category; the row leaves."""
    rules.add_rule(connection, "SHOP", "dining", needs_review=True)
    row_id = add_row(connection, card, "SHOP ONE")
    row = review_row(connection, row_id)

    records.save_correction(
        connection, row_id, None, "category", row["suggested_category"]
    )

    assert queries.get_review_rows(connection).empty
    check_row(connection, row_id, ("dining", "hand", 0, None, 0))
    stored = connection.execute(
        "SELECT category FROM overrides WHERE transaction_id = ?", (row_id,)
    ).fetchone()
    assert stored["category"] == "dining"


# --- Claude's suggestions on the Review list ------------------------------------


def test_review_columns_include_claude_and_fill_them(connection, card) -> None:
    """get_review_rows shows Claude's stored suggestion; empty without one."""
    for name in (
        "claude_category",
        "claude_note",
        "claude_knows_merchant",
        "claude_clue",
    ):
        assert name in queries.REVIEW_COLUMNS
    asked = add_row(connection, card, "ZZ UNCLEAR 4410")
    plain = add_row(connection, card, "PLAIN ONE")
    insert_claude_suggestion(
        connection,
        asked,
        "dining",
        knows_merchant=False,
        deciding_clue="surrounding_rows",
        note="Unclear name; hotel-sized charge",
    )
    frame = queries.get_review_rows(connection).set_index("transaction_id")
    shown = frame.loc[asked]
    assert shown["claude_category"] == "dining"
    assert shown["claude_note"] == "Unclear name; hotel-sized charge"
    assert shown["claude_knows_merchant"] == 0
    assert shown["claude_clue"] == "surrounding_rows"
    assert pd.isna(frame.loc[plain]["claude_category"])
    assert pd.isna(frame.loc[plain]["claude_knows_merchant"])


def test_three_saves_settle_two_rows_and_leave_one(connection, card) -> None:
    """Saves for known shops settle their rows; an unknown one stays."""
    first = add_row(connection, card, "SHOP A")
    second = add_row(connection, card, "SHOP B")
    unknown = add_row(connection, card, "SHOP D")
    for row_id in (first, second, unknown):
        claude_suggestions.save_claude_suggestion(
            connection,
            str(row_id),
            "dining",
            "Invented shop",
            row_id != unknown,
            "name",
            "Invented reason",
        )

    waiting = queries.get_review_rows(connection).set_index("transaction_id")
    assert set(waiting.index) == {unknown}
    assert waiting.loc[unknown]["review_reason"] == "none"

    # Settled rows count under Claude's category in the per-category totals.
    counted = connection.execute(
        "SELECT COUNT(*) FROM v_effective_transactions WHERE category = 'dining'"
        " AND category_source = 'claude'"
    ).fetchone()[0]
    assert counted == 2

    # A hand choice on a settled row wins at once and the row stays findable.
    records.save_correction(connection, first, None, "category", "gifts")
    after = effective_row(connection, first)
    assert (after["category"], after["category_source"]) == ("gifts", "hand")
