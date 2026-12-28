"""Tests for how the view treats Claude's suggestions.

Invented data only. Claude rows are inserted with `insert_claude_suggestion` and
remembered ones with `insert_remembered`, so no MCP server is involved: the
tests check the category order at the top of `finance/views.sql`
one line at a time, for whole rows and for split pieces.
"""

import datetime
import sqlite3
from pathlib import Path

import pandas as pd
import pytest
from conftest import effective_row, insert_claude_suggestion, insert_remembered

from finance import (
    categories,
    category_changes,
    category_jobs,
    claude_suggestions,
    db,
    queries,
    records,
    rules,
    splits,
    transfers,
)
from finance.splits import SplitPiece

DAY = datetime.date(2025, 6, 15)
FINANCE_FOLDER = Path(db.__file__).parent
VIEWS_FILE = FINANCE_FOLDER / "views.sql"
SCHEMA_FILE = FINANCE_FOLDER / "schema.sql"

# Names used below: both are in the test category list.
CLAUDE_CATEGORY = "dining"
MEMORY_CATEGORY = "groceries"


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


def check_row(connection, transaction_id, expected, split_id=None) -> None:
    """Helper: compare category, source, review flag and reason of one row."""
    row = effective_row(connection, transaction_id, split_id)
    reason = None if pd.isna(row["review_reason"]) else row["review_reason"]
    found = (
        row["category"],
        row["category_source"],
        int(row["needs_review"]),
        reason,
    )
    assert found == expected


# --- The texts must agree across files ------------------------------------------


def test_shared_texts_agree_across_files() -> None:
    """Check: the codes written in SQL match the ones in the Python files."""
    sql_text = VIEWS_FILE.read_text(encoding="utf-8") + SCHEMA_FILE.read_text(
        encoding="utf-8"
    )
    assert f"'{claude_suggestions.CLAUDE_SOURCE}'" in sql_text
    for clue in claude_suggestions.DECIDING_CLUES:
        assert f"'{clue}'" in sql_text
    assert set(claude_suggestions.CLUE_LABELS) == set(claude_suggestions.DECIDING_CLUES)


# --- The decision table, whole rows ---------------------------------------------


def test_claude_knows_and_nothing_else_decides_settles_the_row(
    connection, card
) -> None:
    """Claude knows: Claude's category, source claude, not waiting."""
    row_id = add_row(connection, card, "NEW CAFE")
    check_row(connection, row_id, ("uncategorized", "none", 1, "none"))
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY)
    check_row(connection, row_id, (CLAUDE_CATEGORY, "claude", 0, None))


def test_a_monthly_charge_nobody_names_is_settled_when_claude_knows(
    connection, card
) -> None:
    """Monthly, no rule + Claude knows: Claude's category, not the default."""
    row_id = add_row(connection, card, "QUIET STREAM TV")
    mark_monthly(connection, row_id)
    check_row(connection, row_id, ("uncategorized", "monthly", 1, "monthly"))
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY)
    check_row(connection, row_id, (CLAUDE_CATEGORY, "claude", 0, None))


def test_a_monthly_charge_keeps_the_default_when_claude_does_not_know(
    connection, card
) -> None:
    """Monthly + Claude does not know: `uncategorized`, still waiting."""
    row_id = add_row(connection, card, "QUIET STREAM TV")
    mark_monthly(connection, row_id)
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY, knows_merchant=False)
    check_row(connection, row_id, ("uncategorized", "monthly", 1, "monthly"))


def test_claude_that_does_not_know_changes_nothing_about_waiting(
    connection, card
) -> None:
    """A plain waiting row + Claude does not know: it waits as before."""
    row_id = add_row(connection, card, "PLAIN ONE")
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY, knows_merchant=False)
    check_row(connection, row_id, ("uncategorized", "none", 1, "none"))


def test_a_rule_with_review_on_keeps_its_category_and_keeps_waiting(
    connection, card
) -> None:
    """Rule (review on) + Claude knows: the rule's category, still waiting."""
    rules.add_rule(connection, "SHOP", "groceries", needs_review=True)
    row_id = add_row(connection, card, "SHOP ONE")
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY)
    check_row(connection, row_id, ("groceries", "rule", 1, "rule"))


def test_a_rule_with_review_off_beats_claude(connection, card) -> None:
    """Rule (review off) beats a knows Claude row."""
    rules.add_rule(connection, "SHOP", "groceries")
    row_id = add_row(connection, card, "SHOP ONE")
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY)
    check_row(connection, row_id, ("groceries", "rule", 0, None))


def test_a_hand_choice_beats_claude(connection, card) -> None:
    """A hand choice beats a knows Claude row."""
    row_id = add_row(connection, card, "NEW CAFE")
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY)
    records.save_correction(connection, row_id, None, "category", "gifts")
    check_row(connection, row_id, ("gifts", "hand", 0, None))


def test_a_confirmed_transfer_beats_claude(connection, card) -> None:
    """A confirmed transfer beats a knows Claude row."""
    other = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    out_id = add_row(connection, other, "CARD PAYMENT", -5000)
    in_id = add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    insert_claude_suggestion(connection, in_id, CLAUDE_CATEGORY)
    check_row(connection, in_id, ("transfer", "transfer", 0, None))
    assert out_id


def test_shop_memory_beats_claude(connection, card) -> None:
    """A remembered category beats a knows Claude row."""
    row_id = add_row(connection, card, "NEW CAFE")
    insert_remembered(connection, row_id, MEMORY_CATEGORY)
    insert_claude_suggestion(connection, row_id, CLAUDE_CATEGORY)
    check_row(connection, row_id, (MEMORY_CATEGORY, "remembered", 0, None))


def test_the_claude_columns_show_what_was_stored_whatever_decided(
    connection, card
) -> None:
    """The five new columns show the stored suggestion; NULL without one."""
    decided_by_hand = add_row(connection, card, "HAND ONE")
    records.save_correction(connection, decided_by_hand, None, "category", "gifts")
    insert_claude_suggestion(
        connection,
        decided_by_hand,
        CLAUDE_CATEGORY,
        knows_merchant=False,
        deciding_clue="note",
        note="Ferry company",
    )
    without = add_row(connection, card, "NOTHING ONE")

    shown = effective_row(connection, decided_by_hand)
    assert shown["claude_category"] == CLAUDE_CATEGORY
    assert shown["claude_note"] == "Ferry company"
    assert shown["claude_knows_merchant"] == 0
    assert shown["claude_clue"] == "note"
    assert shown["claude_saved_at"] == "2026-11-19T10:00:00"
    absent = effective_row(connection, without)
    assert pd.isna(absent["claude_category"])
    assert pd.isna(absent["claude_knows_merchant"])


# --- Pieces ----------------------------------------------------------------------


def split_receipt(connection: sqlite3.Connection, card: int) -> tuple[int, list[int]]:
    """Helper: a receipt split into two pieces with no category of their own."""
    receipt = add_row(connection, card, "BIG STORE", -10000)
    piece_ids = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    return receipt, piece_ids


def test_a_piece_reads_its_own_claude_row_never_the_receipts(connection, card) -> None:
    """A piece uses its own Claude row; the receipt's whole-row one is ignored."""
    receipt, (first, second) = split_receipt(connection, card)
    insert_claude_suggestion(connection, receipt, "transport")
    insert_claude_suggestion(connection, receipt, CLAUDE_CATEGORY, split_id=first)
    check_row(connection, receipt, (CLAUDE_CATEGORY, "claude", 0, None), first)
    check_row(connection, receipt, ("uncategorized", "none", 1, "none"), second)


def test_a_piece_with_its_own_category_ignores_claude(connection, card) -> None:
    """A piece with a hand category keeps it, whatever Claude saved."""
    receipt = add_row(connection, card, "BIG STORE", -10000)
    first, _ = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000, "gifts"), SplitPiece(-4000)]
    )
    insert_claude_suggestion(connection, receipt, CLAUDE_CATEGORY, split_id=first)
    check_row(connection, receipt, ("gifts", "hand", 0, None), first)


def test_settled_and_unsettled_work_for_pieces(connection, card) -> None:
    """Pieces: settled when Claude knows the shop, still waiting when not."""
    receipt, (first, second) = split_receipt(connection, card)
    insert_claude_suggestion(connection, receipt, CLAUDE_CATEGORY, split_id=first)
    insert_claude_suggestion(
        connection, receipt, CLAUDE_CATEGORY, knows_merchant=False, split_id=second
    )
    check_row(connection, receipt, (CLAUDE_CATEGORY, "claude", 0, None), first)
    check_row(connection, receipt, ("uncategorized", "none", 1, "none"), second)


def test_piece_order_is_hand_rule_memory_claude(connection, card) -> None:
    """A piece: a rule and shop memory both beat a settled Claude row."""
    rules.add_rule(connection, "BIG STORE", "groceries", needs_review=True)
    receipt, (first, second) = split_receipt(connection, card)
    insert_claude_suggestion(connection, receipt, CLAUDE_CATEGORY, split_id=first)
    check_row(connection, receipt, ("groceries", "rule", 1, "rule"), first)

    plain = add_row(connection, card, "OTHER STORE", -2000)
    one, _ = splits.split_transaction(
        connection, plain, [SplitPiece(-1000), SplitPiece(-1000)]
    )
    insert_remembered(connection, plain, "snacks", split_id=one)
    insert_claude_suggestion(connection, plain, CLAUDE_CATEGORY, split_id=one)
    check_row(connection, plain, ("snacks", "remembered", 0, None), one)


def test_a_suggested_category_cannot_be_deleted_only_merged(connection, card) -> None:
    """A suggestion keeps its category; a merge moves it along."""
    row_id = add_row(connection, card, "NEW CAFE")
    categories.add_category(connection, "Temporary", "Test other")
    insert_claude_suggestion(connection, row_id, "Temporary")
    check_row(connection, row_id, ("Temporary", "claude", 0, None))
    with pytest.raises(categories.CategoryError, match="1 suggestion"):
        categories.delete_category(connection, "Temporary")
    category_changes.merge_categories(connection, "Temporary", "snacks")
    check_row(connection, row_id, ("snacks", "claude", 0, None))


# --- Totals and money -------------------------------------------------------------


def money_snapshot(connection: sqlite3.Connection) -> dict:
    """Helper: row count, amounts, money-in kinds and per-currency totals."""
    rows = connection.execute(
        "SELECT transaction_id, split_id, amount_cents, currency, money_in_kind"
        " FROM v_effective_transactions ORDER BY transaction_id, split_id"
    ).fetchall()
    totals: dict[str, int] = {}
    for row in rows:
        totals[row["currency"]] = totals.get(row["currency"], 0) + row["amount_cents"]
    return {"rows": [tuple(row) for row in rows], "totals": totals}


def test_claude_changes_categories_but_never_amounts_or_counts(
    connection, card
) -> None:
    """Claude rows move only `category`: amounts, rows and totals stay exact."""
    foreign = records.add_account(
        connection, "Euro Card", "Test Bank", "p1", "EUR", account_type="credit_card"
    )
    first = add_row(connection, card, "NEW CAFE", -1007)
    second = add_row(connection, card, "OTHER SHOP", -333)
    refund = add_row(connection, card, "SHOP REFUND", 2501)
    euro = records.add_transaction(connection, foreign, DAY, -4999, "EUR", "EURO SHOP")
    _, _ = split_receipt(connection, card)
    before = money_snapshot(connection)
    untouched_before = effective_row(connection, second)

    insert_claude_suggestion(connection, first, CLAUDE_CATEGORY)
    insert_claude_suggestion(connection, refund, "shopping")
    insert_claude_suggestion(connection, euro, "dining")

    assert money_snapshot(connection) == before
    untouched_after = effective_row(connection, second)
    assert untouched_after["category"] == untouched_before["category"]
    assert untouched_after["amount_cents"] == untouched_before["amount_cents"]
    # A settled refund is still a refund: it adds nothing to income.
    settled_refund = effective_row(connection, refund)
    assert settled_refund["category_source"] == "claude"
    assert settled_refund["money_in_kind"] == "refund"


# --- Surviving a run of the category jobs ------------------------------------------


def test_claude_rows_survive_the_category_jobs(connection, card) -> None:
    """Running the category jobs keeps Claude's rows and what they settled."""
    first = add_row(connection, card, "NEW CAFE")
    second = add_row(connection, card, "OTHER SHOP")
    insert_claude_suggestion(connection, first, CLAUDE_CATEGORY)
    insert_claude_suggestion(connection, second, CLAUDE_CATEGORY)
    before = connection.execute(
        "SELECT * FROM category_suggestions WHERE source = 'claude'"
        " ORDER BY suggestion_id"
    ).fetchall()

    category_jobs.run_jobs(connection)

    after = connection.execute(
        "SELECT * FROM category_suggestions WHERE source = 'claude'"
        " ORDER BY suggestion_id"
    ).fetchall()
    assert [tuple(row) for row in after] == [tuple(row) for row in before]
    check_row(connection, first, (CLAUDE_CATEGORY, "claude", 0, None))
    review_ids = set(queries.get_review_rows(connection)["transaction_id"])
    assert first not in review_ids


def test_a_later_rule_or_hand_choice_wins_and_the_row_stays_findable(
    connection, card
) -> None:
    """A rule or hand choice made after Claude's save decides the row."""
    ruled = add_row(connection, card, "SHOP ONE")
    chosen = add_row(connection, card, "SHOP TWO")
    insert_claude_suggestion(connection, ruled, CLAUDE_CATEGORY)
    insert_claude_suggestion(connection, chosen, CLAUDE_CATEGORY)
    rules.add_rule(connection, "SHOP ONE", "groceries")
    records.save_correction(connection, chosen, None, "category", "gifts")
    check_row(connection, ruled, ("groceries", "rule", 0, None))
    check_row(connection, chosen, ("gifts", "hand", 0, None))
    assert effective_row(connection, ruled)["claude_category"] == CLAUDE_CATEGORY
    assert effective_row(connection, chosen)["claude_category"] == CLAUDE_CATEGORY
