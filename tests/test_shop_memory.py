"""Tests for `finance/shop_memory.py` (invented data only).

Most of these tests come from the old guesser's test files, with what they expect left
unchanged: shop memory must behave exactly as it did before the category model was
removed.
"""

import ast
import datetime
import sqlite3
from pathlib import Path

import pytest
from conftest import (
    PAYPAL_NO_SHOP,
    effective_row,
    insert_claude_suggestion,
    raw_refund_link,
)

from finance import (
    category_jobs,
    db,
    queries,
    records,
    rules,
    shop_memory,
    splits,
    transfers,
)
from finance.queries import Filters
from finance.shop_memory import KnownRow, build_memory
from finance.splits import SplitPiece

DAY = datetime.date(2025, 6, 15)
YEAR = Filters.for_year(2025)
FINANCE_FOLDER = Path(db.__file__).parent
PROJECT_FOLDER = FINANCE_FOLDER.parent


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "K Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    description: str,
    cents: int = -1500,
    currency: str = "USD",
) -> int:
    """Helper: add one manual row on a fixed day."""
    return records.add_transaction(
        connection, account_id, DAY, cents, currency, description
    )


def choose(connection: sqlite3.Connection, transaction_id: int, category: str) -> None:
    """Helper: give a row a category by hand (an override)."""
    records.save_correction(connection, transaction_id, None, "category", category)


def mark_monthly(connection: sqlite3.Connection, transaction_id: int) -> None:
    """Helper: store a monthly finding for a row."""
    connection.execute(
        "INSERT INTO monthly_charges VALUES (?, 'TEST MERCHANT', 999, 'USD', 3)",
        (transaction_id,),
    )


def refresh(connection: sqlite3.Connection) -> int:
    """Helper: run shop memory alone (the monthly findings stay as they are)."""
    with db.write_transaction(connection):
        return category_jobs.refresh_shop_memory(connection)


def remembered_rows(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every stored memory row as `(transaction_id, split_id, category)`."""
    rows = connection.execute(
        "SELECT transaction_id, split_id, category FROM category_suggestions"
        " WHERE source = 'memory' ORDER BY transaction_id, split_id"
    ).fetchall()
    return [tuple(row) for row in rows]


def raw_tables(connection: sqlite3.Connection) -> list[list[tuple]]:
    """Helper: every row of `transactions` and `overrides`, to compare runs."""
    queries_to_run = (
        "SELECT * FROM transactions ORDER BY transaction_id",
        "SELECT * FROM overrides ORDER BY transaction_id",
    )
    return [
        [tuple(row) for row in connection.execute(query).fetchall()]
        for query in queries_to_run
    ]


# --- The lookup table (no database) ---------------------------------------------


def known(description: str, category: str, from_hand: bool = True) -> KnownRow:
    """Helper: an invented row with a trusted category."""
    return KnownRow(description, category, from_hand)


def test_one_hand_category_is_remembered() -> None:
    """A shop given one category by hand is remembered."""
    assert build_memory([known("CORNER BAKERY 0423", "dining")]) == {
        "CORNER BAKERY": "dining"
    }


def test_one_rule_category_is_remembered_when_there_are_no_hand_rows() -> None:
    """With no hand rows, one rule category is remembered."""
    rows = [known("CORNER BAKERY 0423", "dining", from_hand=False)]
    assert build_memory(rows) == {"CORNER BAKERY": "dining"}


def test_two_hand_categories_are_not_remembered() -> None:
    """A shop with two hand categories has no clear answer."""
    rows = [known("WALMART 12", "groceries"), known("WALMART 99", "household")]
    assert build_memory(rows) == {}


def test_two_hand_categories_are_not_settled_by_a_rule() -> None:
    """When hand choices disagree, a rule's category is not used instead."""
    rows = [
        known("WALMART 12", "groceries"),
        known("WALMART 99", "household"),
        known("WALMART 7", "groceries", from_hand=False),
    ]
    assert build_memory(rows) == {}


def test_hand_choice_beats_a_disagreeing_rule() -> None:
    """One hand category plus a disagreeing rule category: the hand one."""
    rows = [
        known("CORNER BAKERY 1", "dining"),
        known("CORNER BAKERY 2", "groceries", from_hand=False),
    ]
    assert build_memory(rows) == {"CORNER BAKERY": "dining"}


def test_two_rule_categories_without_hand_rows_are_not_remembered() -> None:
    """Rules that disagree, and no hand rows, give no memory."""
    rows = [
        known("CORNER BAKERY 1", "dining", from_hand=False),
        known("CORNER BAKERY 2", "groceries", from_hand=False),
    ]
    assert build_memory(rows) == {}


def test_store_and_reference_numbers_share_one_shop() -> None:
    """Descriptions differing only in numbers are one shop."""
    rows = [
        known("CORNER BAKERY 0423", "dining"),
        known("CORNER BAKERY 0815", "dining"),
    ]
    assert build_memory(rows) == {"CORNER BAKERY": "dining"}


def test_a_description_with_no_letters_is_skipped() -> None:
    """An empty shop key never becomes a memory entry."""
    assert build_memory([known("12345 *** 99", "dining")]) == {}


# --- What it learns from, and what it fills in -----------------------------------


def test_a_remembered_shops_new_row_is_remembered(connection, card) -> None:
    """A new row from a shop with one hand category is remembered, and settled."""
    old = add_row(connection, card, "CORNER BAKERY 0423")
    choose(connection, old, "dining")
    new = add_row(connection, card, "CORNER BAKERY 0815")

    assert refresh(connection) == 1

    row = effective_row(connection, new)
    assert (row["category"], row["category_source"]) == ("dining", "remembered")
    assert int(row["needs_review"]) == 0
    assert new not in queries.get_review_rows(connection)["transaction_id"].tolist()


def test_a_settled_rule_teaches_and_a_review_rule_does_not(connection, card) -> None:
    """A rule with review off teaches a shop; one with review on does not."""
    quiet = rules.insert_rule(connection, "QUIET SHOP", "dining")
    loud = rules.insert_rule(connection, "LOUD SHOP", "groceries", needs_review=True)
    add_row(connection, card, "QUIET SHOP")
    add_row(connection, card, "LOUD SHOP")
    assert refresh(connection) == 0  # every row is decided by its rule

    # `merchant_key` uses two words, so these names share the shops' keys. A rule
    # for one account only leaves the same shop on another account undecided.
    other = records.add_account(connection, "Other", "Test Bank", "p2", "USD")
    for rule_id in (quiet, loud):
        connection.execute(
            "UPDATE rules SET account_id = ? WHERE rule_id = ?", (card, rule_id)
        )
    quiet_row = add_row(connection, other, "QUIET SHOP 2")
    add_row(connection, other, "LOUD SHOP 2")

    refresh(connection)
    assert remembered_rows(connection) == [(quiet_row, None, "dining")]


def test_transfers_and_unlisted_hand_choices_teach_nothing(connection, card) -> None:
    """Transfers, `uncategorized` and names not in the list are ignored."""
    other = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    add_row(connection, other, "CARD PAYMENT", -5000)
    add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    skipped = add_row(connection, card, "SKIP ME")
    choose(connection, skipped, "uncategorized")
    old_name = add_row(connection, card, "OLD NAME")
    connection.execute(
        "INSERT INTO overrides (transaction_id, category) VALUES (?, 'not listed')",
        (old_name,),
    )
    for description in ("CARD PAYMENT", "SKIP ME", "OLD NAME"):
        add_row(connection, card, description, -42)

    refresh(connection)
    assert remembered_rows(connection) == []


def test_a_remembered_refund_keeps_its_refund_kind(connection, card) -> None:
    """A refund from a remembered shop gets the spending category."""
    choose(connection, add_row(connection, card, "CORNER BAKERY 1"), "dining")
    refund = add_row(connection, card, "CORNER BAKERY 2", 700)
    refresh(connection)
    row = effective_row(connection, refund)
    assert (row["category"], row["money_in_kind"]) == ("dining", "refund")


def test_a_monthly_charge_with_a_hand_history_is_remembered(connection, card) -> None:
    """A monthly row no rule names takes the shop's hand category."""
    choose(connection, add_row(connection, card, "STREAM SERVICE 1"), "dining")
    monthly = add_row(connection, card, "STREAM SERVICE 2")
    mark_monthly(connection, monthly)
    refresh(connection)
    row = effective_row(connection, monthly)
    assert (row["category"], row["category_source"]) == ("dining", "remembered")
    assert int(row["needs_review"]) == 0


def test_a_monthly_charge_without_history_keeps_the_default(connection, card) -> None:
    """Without a hand history the monthly default and its wait stay."""
    monthly = add_row(connection, card, "STREAM SERVICE 2")
    mark_monthly(connection, monthly)
    refresh(connection)
    row = effective_row(connection, monthly)
    assert (row["category"], row["category_source"]) == ("uncategorized", "monthly")
    assert row["review_reason"] == "monthly"


def test_an_unknown_shop_stays_uncategorized_and_waits(connection, card) -> None:
    """Nothing guesses any more, so an unknown shop is simply waiting."""
    choose(connection, add_row(connection, card, "CORNER BAKERY 1"), "dining")
    unknown = add_row(connection, card, "BRAND NEW VENDOR")
    refresh(connection)
    row = effective_row(connection, unknown)
    assert (row["category"], row["category_source"]) == ("uncategorized", "none")
    assert (row["needs_review"], row["review_reason"]) == (1, "none")


def test_paypal_rows_with_no_shop_teach_nothing_and_get_nothing(
    connection, card
) -> None:
    """All such rows look alike although the money went to different places."""
    choose(connection, add_row(connection, card, PAYPAL_NO_SHOP), "dining")
    waiting = add_row(connection, card, PAYPAL_NO_SHOP)
    refresh(connection)
    assert remembered_rows(connection) == []
    assert effective_row(connection, waiting)["review_reason"] == "none"


def test_a_piece_is_remembered_and_the_receipt_is_not(connection, card) -> None:
    """A piece with no category is filled in; its receipt never is."""
    choose(connection, add_row(connection, card, "FRESH MARKET 1"), "groceries")
    receipt = add_row(connection, card, "FRESH MARKET SPECIAL", -10000)
    pieces = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000, "groceries"), SplitPiece(-4000)]
    )
    refresh(connection)
    assert remembered_rows(connection) == [(receipt, pieces[1], "groceries")]
    row = effective_row(connection, receipt, pieces[1])
    assert (row["category"], row["category_source"]) == ("groceries", "remembered")


def test_a_hand_choice_on_a_piece_teaches(connection, card) -> None:
    """A piece's own category counts as a hand choice for the receipt's shop."""
    receipt = add_row(connection, card, "BIG STORE 1", -10000)
    splits.split_transaction(
        connection, receipt, [SplitPiece(-6000, "groceries"), SplitPiece(-4000)]
    )
    new = add_row(connection, card, "BIG STORE 2")
    refresh(connection)
    assert (new, None, "groceries") in remembered_rows(connection)


def test_a_foreign_currency_row_is_remembered_like_any_row(connection, card) -> None:
    """A EUR row is filled in, and its amount is unchanged."""
    choose(connection, add_row(connection, card, "FRESH MARKET 1"), "groceries")
    euro = records.add_account(connection, "Euro", "Test Bank", "p2", "EUR")
    row_id = add_row(connection, euro, "FRESH MARKET 5", -4321, "EUR")
    refresh(connection)
    row = effective_row(connection, row_id)
    assert row["category"] == "groceries"
    assert (int(row["amount_cents"]), row["currency"]) == (-4321, "EUR")


# --- Running again, and what it leaves alone --------------------------------------


def test_a_second_run_replaces_the_first(connection, card) -> None:
    """Each run replaces the last; nothing stale is left behind."""
    choose(connection, add_row(connection, card, "CORNER BAKERY 1"), "dining")
    new = add_row(connection, card, "CORNER BAKERY 2")
    refresh(connection)
    assert remembered_rows(connection) == [(new, None, "dining")]

    # The new row is now chosen by hand, so the next run has nothing to fill in.
    choose(connection, new, "groceries")
    assert effective_row(connection, new)["category_source"] == "hand"
    refresh(connection)
    assert remembered_rows(connection) == []


def test_it_never_learns_from_its_own_answers(connection, card) -> None:
    """Undoing the only hand choice makes the shop unknown again."""
    old = add_row(connection, card, "CORNER BAKERY 1")
    choose(connection, old, "dining")
    add_row(connection, card, "CORNER BAKERY 2")
    refresh(connection)

    records.remove_override(connection, old)
    refresh(connection)
    assert remembered_rows(connection) == []


def test_a_run_never_touches_transactions_or_overrides(connection, card) -> None:
    """Raw bank rows and hand choices are identical before and after a run."""
    choose(connection, add_row(connection, card, "CORNER BAKERY 1"), "dining")
    add_row(connection, card, "CORNER BAKERY 2")
    before = raw_tables(connection)
    refresh(connection)
    assert raw_tables(connection) == before


def test_a_run_leaves_decided_totals_unchanged(connection, card) -> None:
    """Rows decided before the run have identical totals after it."""
    rules.add_rule(connection, "RULED", "shopping")
    add_row(connection, card, "RULED SHOP", -1111)
    choose(connection, add_row(connection, card, "CORNER BAKERY 1", -777), "dining")
    add_row(connection, card, "CORNER BAKERY 2", -2222)

    def spent() -> dict[str, int]:
        frame = queries.get_spending_by_category(connection, YEAR)
        return {row.category: int(row.spent_cents) for row in frame.itertuples()}

    assert spent() == {"shopping": 1111, "dining": 777, "uncategorized": 2222}
    refresh(connection)
    assert spent() == {"shopping": 1111, "dining": 777 + 2222}


def test_deleting_a_category_drops_what_was_remembered(connection, card) -> None:
    """A deleted category's remembered rows go, and the rows wait again."""
    old = add_row(connection, card, "CORNER BAKERY 1")
    choose(connection, old, "treats")
    new = add_row(connection, card, "CORNER BAKERY 2")
    refresh(connection)
    assert effective_row(connection, new)["category"] == "treats"

    # Nothing uses `treats` once the hand choice goes, so it can be deleted.
    records.remove_override(connection, old)
    connection.execute("DELETE FROM categories WHERE name = 'treats'")

    assert remembered_rows(connection) == []
    row = effective_row(connection, new)
    assert (row["category"], row["review_reason"]) == ("uncategorized", "none")


def test_claudes_suggestions_survive_a_run(connection, card) -> None:
    """Claude's rows are the same, column for column, after two runs."""
    choose(connection, add_row(connection, card, "FRESH MARKET 1"), "groceries")
    known_shop = add_row(connection, card, "FRESH MARKET 4242")
    unknown = add_row(connection, card, "ZZ UNCLEAR 4410")
    insert_claude_suggestion(connection, unknown, "dining", knows_merchant=False)
    insert_claude_suggestion(connection, known_shop, "dining", deciding_clue="note")

    def claude_rows() -> list[tuple]:
        rows = connection.execute(
            "SELECT * FROM category_suggestions WHERE source = 'claude'"
            " ORDER BY suggestion_id"
        ).fetchall()
        return [tuple(row) for row in rows]

    before = claude_rows()
    refresh(connection)
    refresh(connection)
    assert claude_rows() == before
    assert len(before) == 2
    # Shop memory still wrote its own answer, which outranks Claude's.
    row = effective_row(connection, known_shop)
    assert (row["category"], row["category_source"]) == ("groceries", "remembered")


def test_a_row_settled_by_claude_teaches_nothing(connection, card) -> None:
    """Only choices by hand and rules teach, so a wrong note cannot spread."""
    settled = add_row(connection, card, "NEW CAFE 1")
    insert_claude_suggestion(connection, settled, "dining")
    assert effective_row(connection, settled)["category_source"] == "claude"
    add_row(connection, card, "NEW CAFE 2")
    refresh(connection)
    assert remembered_rows(connection) == []


# --- The files agree, and the model is gone ---------------------------------------


def test_stored_texts_agree_across_files() -> None:
    """The text shop memory stores matches the view and the schema."""
    view_text = (FINANCE_FOLDER / "views.sql").read_text(encoding="utf-8")
    schema = FINANCE_FOLDER / "schema.sql"
    quoted = f"'{shop_memory.MEMORY_SOURCE}'"
    assert f"source = {quoted}" in view_text
    assert f"source = {quoted}" in schema.read_text(encoding="utf-8")
    assert "'remembered'" in view_text


def _imported_names(path: Path) -> set[str]:
    """Helper: the top-level package names a Python file imports."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_nothing_imports_scikit_learn() -> None:
    """No file of the app needs the machine-learning package any more."""
    checked = 0
    for folder in ("app", "finance", "mcp_server", "tools"):
        for path in (PROJECT_FOLDER / folder).rglob("*.py"):
            assert "sklearn" not in _imported_names(path), path
            checked += 1
    assert checked > 100
    requirements = (PROJECT_FOLDER / "requirements.txt").read_text(encoding="utf-8")
    assert "scikit" not in requirements


# --- Linked refunds --------------------------------------------------------------


def test_linking_a_refund_moves_no_other_row(connection, card) -> None:
    """Check: shop memory keeps learning from the refund's own category."""
    # Both rows are from one shop, so this shop has one clear category: gifts.
    refund = add_row(connection, card, "TEST BOUTIQUE 0001", 4000)
    choose(connection, refund, "gifts")
    other = add_row(connection, card, "TEST BOUTIQUE 0002")
    purchase = add_row(connection, card, "ANOTHER SELLER", -4000)
    choose(connection, purchase, "shopping")
    refresh(connection)
    before = effective_row(connection, other)["category"]
    assert before == "gifts"

    raw_refund_link(connection, (refund, None), (purchase, None))
    refresh(connection)

    assert effective_row(connection, refund)["category"] == "shopping"
    assert effective_row(connection, other)["category"] == before
    assert remembered_rows(connection) == [(other, None, "gifts")]
