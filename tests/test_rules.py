"""Tests for categorization rules (invented data only).

A rule never changes a stored row: the view works out the category every time
it is read. So most checks add rows and rules, then read `get_transactions`
and the totals.
"""

import collections
import datetime
import sqlite3
import time

import pandas as pd
import pytest
from conftest import INSURER_IN, INSURER_OUT, effective_row

from finance import (
    categories,
    map_corrections,
    places,
    queries,
    records,
    rules,
    splits,
    transfers,
)
from finance.queries import Filters

DAY = datetime.date(2025, 6, 15)
YEAR = Filters.for_year(2025)

# The most time a full read of 10,000 rows with 100 rules may take.
SPEED_LIMIT_SECONDS = 2


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "K Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )


@pytest.fixture
def other_card(connection: sqlite3.Connection) -> int:
    """A second invented USD credit card owned by p2."""
    return records.add_account(
        connection, "L Card", "Test Bank", "p2", "USD", account_type="credit_card"
    )


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    description: str,
    cents: int = -1000,
) -> int:
    """Helper: add one manual USD row on a fixed day."""
    return records.add_transaction(
        connection, account_id, DAY, cents, "USD", description
    )


def snapshot(connection: sqlite3.Connection) -> list[list[tuple]]:
    """Helper: every stored row of the three tables a rule must never touch."""
    tables = ("transactions", "overrides", "transaction_splits")
    result = []
    for table in tables:
        # Table names come from the tuple above, never from outside.
        rows = connection.execute(f"SELECT * FROM {table}").fetchall()
        result.append([tuple(row) for row in rows])
    return result


# --- find_rule_problems -------------------------------------------------------


def test_a_good_rule_has_no_problems(connection, card) -> None:
    """Check: a valid rule gives an empty list."""
    assert rules.find_rule_problems(connection, "WOOLWORTHS", "groceries", None) == []
    assert rules.find_rule_problems(connection, "WOOLWORTHS", "groceries", card) == []


def test_empty_text_and_category_are_problems(connection) -> None:
    """Check: empty or spaces-only text and category each have their message."""
    assert rules.find_rule_problems(connection, "   ", "food", None) == [
        rules.EMPTY_TEXT_MESSAGE
    ]
    assert rules.find_rule_problems(connection, "x", "", None) == [
        rules.EMPTY_CATEGORY_MESSAGE
    ]
    assert rules.find_rule_problems(connection, None, None, None) == [
        rules.EMPTY_TEXT_MESSAGE,
        rules.EMPTY_CATEGORY_MESSAGE,
    ]


@pytest.mark.parametrize("category", ["uncategorized", "  UnCategorized "])
def test_uncategorized_cannot_be_a_rule_category(connection, category) -> None:
    """Check: 'uncategorized' in any capitals is refused."""
    assert rules.find_rule_problems(connection, "x", category, None) == [
        rules.UNCATEGORIZED_RULE_MESSAGE
    ]


def test_duplicate_rules(connection, card, other_card) -> None:
    """Check: same text and scope is a duplicate; another scope is not."""
    rules.add_rule(connection, "Woolworths", "groceries", card)
    assert rules.find_rule_problems(connection, "WOOLWORTHS", "x", card) == [
        rules.DUPLICATE_RULE_MESSAGE
    ]
    assert rules.find_rule_problems(connection, "WOOLWORTHS", "x", other_card) == []
    assert rules.find_rule_problems(connection, "WOOLWORTHS", "x", None) == []


def test_a_rule_is_not_its_own_duplicate(connection) -> None:
    """Check: editing a rule with its own id raises no duplicate problem."""
    rule_id = rules.add_rule(connection, "UBER", "transport")
    assert rules.find_rule_problems(connection, "uber", "taxi", None, rule_id) == []


def test_unknown_account_is_a_problem(connection) -> None:
    """Check: an account id that does not exist is refused."""
    assert rules.find_rule_problems(connection, "x", "y", 999) == [
        rules.UNKNOWN_ACCOUNT_MESSAGE
    ]


def test_several_problems_give_several_messages(connection) -> None:
    """Check: each problem has its own message."""
    problems = rules.find_rule_problems(connection, "", "uncategorized", 999)
    assert len(problems) == 3


# --- add, update, delete --------------------------------------------------------


def test_add_rule_stores_trimmed_text(connection) -> None:
    """Check: add_rule returns the id and trims the text and category."""
    rule_id = rules.add_rule(connection, "  UBER  ", " transport ")
    stored = connection.execute("SELECT * FROM rules").fetchone()
    assert stored["rule_id"] == rule_id
    assert stored["pattern"] == "UBER"
    assert stored["category"] == "transport"


def test_refused_rule_stores_nothing(connection) -> None:
    """Check: a refused rule raises RuleError with the first problem."""
    with pytest.raises(rules.RuleError, match="enter the text"):
        rules.add_rule(connection, " ", "food")
    assert connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0


def test_update_rule(connection, card) -> None:
    """Check: update_rule changes text, category, and scope."""
    rule_id = rules.add_rule(connection, "UBER", "transport")
    rules.update_rule(connection, rule_id, "LYFT", "taxis", card)
    stored = connection.execute("SELECT * FROM rules").fetchone()
    assert (stored["pattern"], stored["category"], stored["account_id"]) == (
        "LYFT",
        "taxis",
        card,
    )
    with pytest.raises(rules.RuleError):
        rules.update_rule(connection, 999, "A", "b", None)
    with pytest.raises(rules.RuleError):
        rules.update_rule(connection, rule_id, "A", "uncategorized", None)


def test_delete_rule(connection) -> None:
    """Check: delete_rule is True once, then False."""
    rule_id = rules.add_rule(connection, "UBER", "transport")
    assert rules.delete_rule(connection, rule_id) is True
    assert rules.delete_rule(connection, rule_id) is False


# --- The scenarios --------------------------------------------------------------


def test_rule_categorizes_matching_rows_and_totals(connection, card) -> None:
    """Check: 1.1 five mixed-capitals rows follow one rule and reach the totals."""
    ids = [
        add_row(connection, card, text)
        for text in [
            "WOOLWORTHS 1",
            "woolworths 2",
            "Woolworths 3",
            "x WOOLWORTHS x",
            "WoOlWoRtHs",
        ]
    ]
    rules.add_rule(connection, "woolworths", "groceries")
    for transaction_id in ids:
        row = effective_row(connection, transaction_id)
        assert row["category"] == "groceries"
        assert row["category_source"] == "rule"
    spending = queries.get_spending_by_category(connection, YEAR)
    assert dict(zip(spending["category"], spending["spent_cents"], strict=True)) == {
        "groceries": 5000
    }


def test_hand_category_beats_a_rule(connection, card) -> None:
    """Check: 1.2 a row corrected by hand keeps its category."""
    row_id = add_row(connection, card, "WOOLWORTHS 1")
    records.set_override(connection, row_id, category="household")
    rules.add_rule(connection, "woolworths", "groceries")
    row = effective_row(connection, row_id)
    assert (row["category"], row["category_source"]) == ("household", "hand")


def test_rows_added_later_are_categorized(connection, card) -> None:
    """Check: 1.3 a new row follows an existing rule with no extra step."""
    rules.add_rule(connection, "woolworths", "groceries")
    later = add_row(connection, card, "WOOLWORTHS NEW")
    assert effective_row(connection, later)["category"] == "groceries"


def test_deleted_rule_goes_back_to_uncategorized(connection, card) -> None:
    """Check: 1.4 deleting a rule undoes it and nothing stored was touched."""
    row_id = add_row(connection, card, "WOOLWORTHS 1")
    before = snapshot(connection)
    rule_id = rules.add_rule(connection, "woolworths", "groceries")
    assert effective_row(connection, row_id)["category"] == "groceries"
    rules.delete_rule(connection, rule_id)
    row = effective_row(connection, row_id)
    assert (row["category"], row["category_source"]) == ("uncategorized", "none")
    assert snapshot(connection) == before


def test_changing_a_rule_category_moves_every_row(connection, card) -> None:
    """Check: 1.5 editing the category changes all the rows at once."""
    ids = [add_row(connection, card, f"WOOLWORTHS {n}") for n in range(3)]
    rule_id = rules.add_rule(connection, "woolworths", "groceries")
    rules.update_rule(connection, rule_id, "woolworths", "food", None)
    for transaction_id in ids:
        assert effective_row(connection, transaction_id)["category"] == "food"


def test_longer_text_wins_then_oldest_rule(connection, card) -> None:
    """Check: 1.6 the longer text wins; equal lengths go to the oldest rule."""
    short_id = rules.add_rule(connection, "WOOLWORTHS", "groceries")
    long_id = rules.add_rule(connection, "WOOLWORTHS METRO", "convenience")
    metro = add_row(connection, card, "WOOLWORTHS METRO 123")
    plain = add_row(connection, card, "WOOLWORTHS 9")
    assert effective_row(connection, metro)["category"] == "convenience"
    assert effective_row(connection, metro)["rule_id"] == long_id
    assert effective_row(connection, metro)["rule_pattern"] == "WOOLWORTHS METRO"
    assert effective_row(connection, plain)["rule_id"] == short_id

    first_id = rules.add_rule(connection, "AAA", "first")
    rules.add_rule(connection, "BBB", "second")
    tie = add_row(connection, card, "AAA BBB")
    for _ in range(2):
        assert effective_row(connection, tie)["rule_id"] == first_id


def test_split_pieces_and_rules(connection, card) -> None:
    """Check: 1.7 a cleared piece stays uncategorized; an untouched piece follows."""
    receipt = add_row(connection, card, "WOOLWORTHS BIG SHOP", -12000)
    splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-6000, "household"), splits.SplitPiece(-6000)],
    )
    rules.add_rule(connection, "woolworths", "groceries")
    frame = queries.get_split_original(connection, receipt)
    assert list(frame["category"]) == ["household", "groceries"]
    assert list(frame["category_source"]) == ["hand", "rule"]

    cleared_id = int(frame["split_id"][1])
    records.save_correction(connection, receipt, cleared_id, "category", "")
    frame = queries.get_split_original(connection, receipt)
    assert frame["category"][1] == "uncategorized"
    assert frame["category_source"][1] == "hand"


def test_account_rule_beats_a_longer_general_rule(connection, card, other_card) -> None:
    """Check: 1.8 a rule for one account wins even against longer general text."""
    rules.add_rule(connection, "AMAZON MARKETPLACE", "shopping")
    rules.add_rule(connection, "AMAZON", "household", other_card)
    mine = add_row(connection, card, "AMAZON MARKETPLACE 1")
    theirs = add_row(connection, other_card, "AMAZON MARKETPLACE 2")
    assert effective_row(connection, mine)["category"] == "shopping"
    assert effective_row(connection, theirs)["category"] == "household"


# --- Edge cases --------------------------------------------------------------------


def test_short_text_matches_inside_longer_text(connection, card) -> None:
    """Check: UBER matches UBER EATS."""
    rules.add_rule(connection, "UBER", "transport")
    row_id = add_row(connection, card, "UBER EATS")
    assert effective_row(connection, row_id)["category"] == "transport"


@pytest.mark.parametrize(
    ("pattern", "matching", "not_matching"),
    [
        ("50%", "SALE 50% OFF", "SALE 500 OFF"),
        ("A_B", "CODE A_B", "CODE AXB"),
        ("*", "STAR * SHOP", "STAR SHOP"),
        (".", "A.B", "AB"),
    ],
)
def test_symbols_are_plain_text(
    connection, card, pattern, matching, not_matching
) -> None:
    """Check: %, _, *, and . match only themselves."""
    rules.add_rule(connection, pattern, "symbols")
    match_id = add_row(connection, card, matching)
    other_id = add_row(connection, card, not_matching)
    assert effective_row(connection, match_id)["category"] == "symbols"
    assert effective_row(connection, other_id)["category"] == "uncategorized"


def test_a_transfer_rule_keeps_rows_out_of_totals(connection, card) -> None:
    """Check: a rule with category 'transfer' leaves the row out of spending."""
    add_row(connection, card, "CARD PAYMENT", -5000)
    add_row(connection, card, "TEST SHOP", -700)
    rules.add_rule(connection, "CARD PAYMENT", "transfer")
    spending = queries.get_spending_by_category(connection, YEAR)
    assert dict(zip(spending["category"], spending["spent_cents"], strict=True)) == {
        "uncategorized": 700
    }


# --- list_rules --------------------------------------------------


def test_list_rules_shape_and_counts(connection, card) -> None:
    """Check: list_rules has the documented columns, order, and counts."""
    add_row(connection, card, "WOOLWORTHS 1")
    hand = add_row(connection, card, "WOOLWORTHS 2")
    records.set_override(connection, hand, category="household")
    add_row(connection, card, "OLD ROW")
    outside = records.add_transaction(
        connection, card, datetime.date(2024, 1, 1), -100, "USD", "WOOLWORTHS OLD"
    )
    assert outside > 0
    rules.add_rule(connection, "zebra", "z", card)
    rules.add_rule(connection, "Woolworths", "groceries")

    frame = rules.list_rules(connection, YEAR)

    assert list(frame.columns) == rules.RULE_COLUMNS
    assert list(frame["pattern"]) == ["Woolworths", "zebra"]
    assert list(frame["account_name"]) == ["All accounts", "K Card"]
    assert list(frame["rows_decided"]) == [1, 0]
    assert str(frame["rows_decided"].dtype) == "int64"
    assert str(frame["account_id"].dtype) == "Int64"
    assert str(frame["place_id"].dtype) == "Int64"


# --- How much of the sample the rules decide ------------------------------


def test_ten_rules_cover_most_of_the_sample(sample_connection) -> None:
    """Check: rules for the 10 most common descriptions decide >= 80%."""
    # The rules below name `ruled`, so it must be in the category list.
    categories.add_category(sample_connection, "ruled", "Test other")
    sample_connection.execute("UPDATE overrides SET category = NULL")
    # Start without the sample's own two rules, so the ten new ones decide.
    sample_connection.execute("DELETE FROM rules")
    everything = Filters(datetime.date(2000, 1, 1), datetime.date(2100, 1, 1))
    frame = queries.get_transactions(sample_connection, everything)
    money_out = frame[frame["amount_cents"] < 0]

    counts: collections.Counter[str] = collections.Counter()
    for description in money_out["description"]:
        counts[description] += 1
    for description, _ in counts.most_common(10):
        rules.add_rule(sample_connection, description, "ruled")

    # The sample's transfer pairs (savings moves, card payments) are already
    # decided by pair detection, which always wins over a rule, so they are
    # not rows a rule needs to decide. Count only the rest.
    after = queries.get_transactions(sample_connection, everything)
    out_after = after[after["amount_cents"] < 0]
    needs_a_rule = out_after[out_after["category_source"] != "transfer"]
    # A monthly charge a rule names has source `monthly`, but a rule decided it.
    decided = needs_a_rule["rule_id"].notna().sum()
    assert decided >= 0.8 * len(needs_a_rule)


@pytest.mark.stopwatch
def test_ten_thousand_rows_and_100_rules_are_fast(connection, card) -> None:
    """Check: reading rows and totals stays under the speed limit."""
    connection.execute("BEGIN")
    for number in range(10_000):
        connection.execute(
            "INSERT INTO transactions (account_id, txn_date, amount_cents, currency,"
            " description, source) VALUES (?, '2025-06-15', -100, 'USD', ?, 'manual')",
            (card, f"SHOP {number % 300} BRANCH {number}"),
        )
    for number in range(100):
        connection.execute(
            "INSERT INTO rules (pattern, category) VALUES (?, ?)",
            (f"SHOP {number} BRANCH 1", f"category {number}"),
        )
    connection.execute("COMMIT")

    started = time.perf_counter()
    queries.get_transactions(connection, YEAR)
    queries.get_spending_by_category(connection, YEAR)
    elapsed = time.perf_counter() - started

    assert elapsed < SPEED_LIMIT_SECONDS


# --- Place-scoped rules ---------------------------------------------------------

STAY_START = datetime.date(2025, 6, 1)
STAY_END = datetime.date(2025, 6, 30)


@pytest.fixture
def nz_and_au(connection: sqlite3.Connection) -> dict[str, int]:
    """Invented places: New Zealand with Auckland under it, and Australia.

    p1 is in Auckland for the whole of June 2025 (the day `DAY` falls inside).
    """
    new_zealand = places.add_place(connection, "New Zealand", -41.0, 174.0)
    auckland = places.add_place(connection, "Auckland", -36.8, 174.7, new_zealand)
    australia = places.add_place(connection, "Australia", -25.0, 134.0)
    places.add_stay(connection, auckland, "p1", STAY_START, STAY_END)
    return {"nz": new_zealand, "auckland": auckland, "au": australia}


def category_of(connection: sqlite3.Connection, transaction_id: int) -> str:
    """Helper: the category the view gives one whole row."""
    return effective_row(connection, transaction_id)["category"]


def spending_by_category(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: cents spent in 2025 for each category."""
    frame = queries.get_spending_by_category(connection, YEAR)
    return dict(zip(frame["category"], frame["spent_cents"], strict=True))


def test_rule_problems_for_places(connection, nz_and_au) -> None:
    """Check: an unknown place is refused; one text can have one rule per place."""
    assert rules.find_rule_problems(connection, "UBER", "transport", None, None, 999)
    rules.add_rule(connection, "UBER", "transport", None, nz_and_au["nz"])
    # The same text for another place, and for anywhere, is allowed.
    assert not rules.find_rule_problems(
        connection, "UBER", "transport", None, None, nz_and_au["au"]
    )
    assert not rules.find_rule_problems(connection, "UBER", "transport", None)
    # An exact repeat for the same place is refused, with the new wording.
    repeat = rules.find_rule_problems(
        connection, "uber", "transport", None, None, nz_and_au["nz"]
    )
    assert repeat == [rules.DUPLICATE_RULE_MESSAGE]
    assert "account and place" in rules.DUPLICATE_RULE_MESSAGE


def test_add_and_update_a_place_rule(connection, nz_and_au) -> None:
    """Check: a place saves, can change, and an unknown place stores nothing."""
    with pytest.raises(rules.RuleError):
        rules.add_rule(connection, "UBER", "transport", None, 999)
    assert connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0

    rule_id = rules.add_rule(connection, "UBER", "transport", None, nz_and_au["nz"])
    rules.update_rule(connection, rule_id, "UBER", "transport", None, nz_and_au["au"])
    stored = connection.execute(
        "SELECT place_id FROM rules WHERE rule_id = ?", (rule_id,)
    ).fetchone()
    assert stored["place_id"] == nz_and_au["au"]
    with pytest.raises(rules.RuleError):
        rules.update_rule(connection, rule_id, "UBER", "transport", None, 999)


def test_a_rule_is_not_its_own_duplicate_with_a_place(connection, nz_and_au) -> None:
    """Check: saving a place rule again unchanged is allowed."""
    rule_id = rules.add_rule(connection, "UBER", "transport", None, nz_and_au["nz"])
    rules.update_rule(connection, rule_id, "UBER", "transport", None, nz_and_au["nz"])


def test_list_rules_gives_place_id_and_name(connection, nz_and_au) -> None:
    """Check: list_rules shows the place, or a gap for anywhere."""
    rules.add_rule(connection, "Anywhere", "misc")
    rules.add_rule(connection, "UBER", "transport", None, nz_and_au["nz"])

    frame = rules.list_rules(connection, YEAR).set_index("pattern")

    assert frame.loc["UBER", "place_id"] == nz_and_au["nz"]
    assert frame.loc["UBER", "place_name"] == "New Zealand"
    assert frame.loc["Anywhere", "place_id"] is pd.NA
    assert frame.loc["Anywhere", "place_name"] == rules.ANYWHERE_LABEL


def test_a_place_rule_applies_only_at_that_place(connection, card, nz_and_au) -> None:
    """Check: a New Zealand rule covers a row in Auckland, not elsewhere."""
    in_auckland = add_row(connection, card, "UBER TRIP")
    elsewhere = records.add_transaction(
        connection, card, datetime.date(2025, 8, 1), -1000, "USD", "UBER TRIP"
    )
    rules.add_rule(connection, "UBER", "transport", None, nz_and_au["nz"])

    assert category_of(connection, in_auckland) == "transport"
    assert category_of(connection, elsewhere) == "uncategorized"


def test_a_place_rule_beats_a_general_rule(connection, card, nz_and_au) -> None:
    """Check: the place rule wins over a general rule on the same text."""
    row = add_row(connection, card, "UBER TRIP")
    rules.add_rule(connection, "UBER", "general-pick")
    rules.add_rule(connection, "UBER", "place-pick", None, nz_and_au["auckland"])

    assert category_of(connection, row) == "place-pick"


def test_correcting_the_place_redecides_the_category(
    connection, card, nz_and_au
) -> None:
    """Check: a correction moves the row; a hand-set category stays."""
    row = add_row(connection, card, "UBER TRIP")
    by_hand = add_row(connection, card, "UBER OTHER")
    records.set_override(connection, by_hand, category="chosen")
    rules.add_rule(connection, "UBER", "nz-pick", None, nz_and_au["nz"])
    rules.add_rule(connection, "UBER", "au-pick", None, nz_and_au["au"])
    assert category_of(connection, row) == "nz-pick"

    map_corrections.set_place(connection, row, None, nz_and_au["au"])
    map_corrections.set_place(connection, by_hand, None, nz_and_au["au"])

    assert category_of(connection, row) == "au-pick"
    assert category_of(connection, by_hand) == "chosen"


def test_sc006_exception_money_moves_between_categories(
    connection, card, nz_and_au
) -> None:
    """Check: a correction under a place rule moves money, total unchanged."""
    add_row(connection, card, "UBER TRIP", -2500)
    row = add_row(connection, card, "UBER SECOND", -1500)
    rules.add_rule(connection, "UBER", "nz-pick", None, nz_and_au["nz"])
    rules.add_rule(connection, "UBER", "au-pick", None, nz_and_au["au"])

    before = spending_by_category(connection)
    map_corrections.set_place(connection, row, None, nz_and_au["au"])
    after = spending_by_category(connection)

    assert before == {"nz-pick": 4000}
    assert after == {"nz-pick": 2500, "au-pick": 1500}
    assert sum(before.values()) == sum(after.values())


def test_sc006_exception_total_changes_only_for_a_transfer_rule(
    connection, card, nz_and_au
) -> None:
    """Check: a place rule whose category is transfer takes the row out of totals."""
    row = add_row(connection, card, "MOVE MONEY", -5000)
    rules.add_rule(connection, "MOVE", "transfer", None, nz_and_au["au"])
    assert spending_by_category(connection) == {"uncategorized": 5000}

    map_corrections.set_place(connection, row, None, nz_and_au["au"])

    assert spending_by_category(connection) == {}


# --- Category list, review flag and note ---------------------------------------


def test_a_rule_with_an_unlisted_category_is_refused(connection) -> None:
    """Check: a rule may only give a category that is in the list."""
    expected = categories.unlisted_message("Boats")
    assert rules.find_rule_problems(connection, "BOAT", "Boats", None) == [expected]
    with pytest.raises(rules.RuleError, match="not in the category list"):
        rules.add_rule(connection, "BOAT", "Boats")
    assert connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0


def test_update_rule_refuses_an_unlisted_category(connection) -> None:
    """Check: changing a rule to an unlisted category is refused, nothing changes."""
    rule_id = rules.add_rule(connection, "BOAT", "groceries")
    with pytest.raises(rules.RuleError, match="not in the category list"):
        rules.update_rule(connection, rule_id, "BOAT", "Boats", None)
    stored = connection.execute("SELECT category FROM rules").fetchone()
    assert stored["category"] == "groceries"


def test_transfer_is_allowed_but_uncategorized_is_not(connection) -> None:
    """Check: `transfer` needs no list entry; `uncategorized` stays refused."""
    assert rules.find_rule_problems(connection, "CARD", "transfer", None) == []
    problems = rules.find_rule_problems(connection, "CARD", "uncategorized", None)
    assert problems == [rules.UNCATEGORIZED_RULE_MESSAGE]


def test_a_rule_can_store_a_review_choice_and_a_note(connection) -> None:
    """Check: add_rule keeps needs_review and the note; list_rules shows them."""
    categories.add_category(connection, "Phone", "Subscriptions")
    rules.add_rule(
        connection, "SAMPLE MOBILE", "Phone", needs_review=True, note="  my phone  "
    )
    rules.add_rule(connection, "OTHER", "groceries")

    frame = rules.list_rules(connection, YEAR).set_index("pattern")

    assert frame.loc["SAMPLE MOBILE", "needs_review"]
    assert frame.loc["SAMPLE MOBILE", "note"] == "my phone"
    assert frame.loc["SAMPLE MOBILE", "category_group"] == "Subscriptions"
    assert not frame.loc["OTHER", "needs_review"]
    assert frame.loc["OTHER", "note"] is None
    assert frame["needs_review"].dtype == bool


def test_list_rules_group_falls_back_like_the_view(connection) -> None:
    """Check: `transfer` shows the Transfer group; an old unlisted name, No group."""
    rules.add_rule(connection, "CARD PAYMENT", "transfer")
    connection.execute(
        "INSERT INTO rules (pattern, category) VALUES ('OLD', 'long-gone')"
    )
    frame = rules.list_rules(connection, YEAR).set_index("pattern")
    assert frame.loc["CARD PAYMENT", "category_group"] == categories.TRANSFER_GROUP
    assert frame.loc["OLD", "category_group"] == categories.NO_GROUP


def test_update_rule_stores_review_and_note(connection) -> None:
    """Check: update_rule can turn review on and set a note."""
    rule_id = rules.add_rule(connection, "UBER", "transport")
    rules.update_rule(
        connection, rule_id, "UBER", "transport", None, needs_review=True, note="n"
    )
    stored = connection.execute("SELECT needs_review, note FROM rules").fetchone()
    assert (stored["needs_review"], stored["note"]) == (1, "n")


# --- Whole words and longest text first, through the view ----------------------


def test_a_rule_does_not_match_inside_a_longer_word(connection, card) -> None:
    """Check: `REWE` gives groceries to REWE MARKT but not to THE OLD BREWERY."""
    rules.add_rule(connection, "REWE", "groceries")
    market = add_row(connection, card, "REWE MARKT 123")
    brewer = add_row(connection, card, "THE OLD BREWERY")
    assert category_of(connection, market) == "groceries"
    assert category_of(connection, brewer) == "uncategorized"


def test_grab_matches_a_ride_but_not_a_bakery(connection, card) -> None:
    """Check: `GRAB` matches `GRAB*RIDE 1234`, not `GRABOWSKI BAKERY`."""
    rules.add_rule(connection, "GRAB", "transport")
    ride = add_row(connection, card, "GRAB*RIDE 1234")
    bakery = add_row(connection, card, "GRABOWSKI BAKERY")
    assert category_of(connection, ride) == "transport"
    assert category_of(connection, bakery) == "uncategorized"


def test_the_longer_rule_wins_when_digits_follow(connection, card) -> None:
    """Check: `SAFEWAY FUEL` beats `SAFEWAY` for `SAFEWAY FUEL0815`."""
    rules.add_rule(connection, "SAFEWAY", "groceries")
    rules.add_rule(connection, "SAFEWAY FUEL", "transport")
    fuel = add_row(connection, card, "SAFEWAY FUEL0815")
    store = add_row(connection, card, "SAFEWAY 0042")
    assert category_of(connection, fuel) == "transport"
    assert category_of(connection, store) == "groceries"


def test_a_later_occurrence_is_found(connection, card) -> None:
    """Check: `BREWER REWE` matches `REWE` on the second word."""
    rules.add_rule(connection, "REWE", "groceries")
    row_id = add_row(connection, card, "BREWER REWE")
    assert category_of(connection, row_id) == "groceries"


def test_whole_word_matching_applies_to_pieces_too(connection, card) -> None:
    """Check: a split receipt's pieces use the same whole-word search."""
    rules.add_rule(connection, "REWE", "groceries")
    receipt = add_row(connection, card, "THE OLD BREWERY", -10000)
    piece_ids = splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    row = effective_row(connection, receipt, piece_ids[0])
    assert row["category"] == "uncategorized"
    other = add_row(connection, card, "REWE MARKT", -10000)
    other_ids = splits.split_transaction(
        connection, other, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    assert effective_row(connection, other, other_ids[0])["category"] == "groceries"


def test_place_scope_still_beats_length(connection, card) -> None:
    """Check: a place rule with short text beats a longer general rule."""
    country = places.add_place(connection, "Testland", 10.0, 20.0)
    rules.add_rule(connection, "SHOP", "gifts", place_id=country)
    rules.add_rule(connection, "SHOP MEGASTORE", "groceries")
    row_id = add_row(connection, card, "SHOP MEGASTORE 5")
    map_corrections.set_place(connection, row_id, None, country)
    assert category_of(connection, row_id) == "gifts"


def test_equal_scope_and_length_means_the_older_rule_wins(connection, card) -> None:
    """Check: two rules of equal length both match; the older one decides."""
    older = rules.add_rule(connection, "AAA", "first")
    rules.add_rule(connection, "BBB", "second")
    row_id = add_row(connection, card, "AAA BBB")
    assert effective_row(connection, row_id)["rule_id"] == older


# --- Review flag and note editing ----------------------------------------------


def test_set_rule_review_adds_and_removes_the_rows_from_the_review_list(
    connection, card
) -> None:
    """Check: turning review on lists the rows; off (undo) removes them."""
    rule_id = rules.add_rule(connection, "SHOP", "groceries")
    row_id = add_row(connection, card, "SHOP ONE")
    records.save_correction(connection, row_id, None, "category", "gifts")
    other_id = add_row(connection, card, "SHOP TWO")
    assert queries.count_review_rows(connection) == 0

    rules.set_rule_review(connection, rule_id, True)
    listed = queries.get_review_rows(connection)
    assert list(listed["transaction_id"]) == [other_id]
    assert list(listed["review_reason"]) == ["rule"]

    rules.set_rule_review(connection, rule_id, False)
    assert queries.count_review_rows(connection) == 0


def test_set_rule_note_stores_and_clears(connection) -> None:
    """Check: a note is stored trimmed; empty text clears it."""
    rule_id = rules.add_rule(connection, "SHOP", "groceries")
    rules.set_rule_note(connection, rule_id, "  weekly shop ")
    assert connection.execute("SELECT note FROM rules").fetchone()[0] == "weekly shop"
    rules.set_rule_note(connection, rule_id, "  ")
    assert connection.execute("SELECT note FROM rules").fetchone()[0] is None


def test_set_rule_review_and_note_refuse_a_missing_rule(connection) -> None:
    """Check: a rule that no longer exists raises RuleError."""
    with pytest.raises(rules.RuleError, match="no longer exists"):
        rules.set_rule_review(connection, 999, True)
    with pytest.raises(rules.RuleError, match="no longer exists"):
        rules.set_rule_note(connection, 999, "x")


def test_update_rule_keeps_the_review_flag_and_note_it_is_given(
    connection, card
) -> None:
    """Check: update_rule keeps needs_review and note when passed them again."""
    rule_id = rules.add_rule(
        connection, "SHOP", "groceries", needs_review=True, note="n"
    )
    rules.update_rule(
        connection, rule_id, "SHOP", "gifts", None, needs_review=True, note="n"
    )
    stored = connection.execute("SELECT * FROM rules").fetchone()
    assert (stored["category"], stored["needs_review"], stored["note"]) == (
        "gifts",
        1,
        "n",
    )


# --- Money direction -----------------------------------------------------------


def test_an_out_rule_decides_only_money_out_and_an_in_rule_only_money_in(
    connection, card
) -> None:
    """Each direction-limited rule ignores rows going the other way."""
    rules.add_rule(connection, "KASSE", "groceries", direction=rules.DIRECTION_OUT)
    rules.add_rule(connection, "BONUS", "gifts", direction=rules.DIRECTION_IN)
    out_kasse = add_row(connection, card, "KASSE 1", -1000)
    in_kasse = add_row(connection, card, "KASSE 2", 1000)
    out_bonus = add_row(connection, card, "BONUS 1", -1000)
    in_bonus = add_row(connection, card, "BONUS 2", 1000)

    assert category_of(connection, out_kasse) == "groceries"
    assert category_of(connection, in_kasse) == "uncategorized"
    assert category_of(connection, out_bonus) == "uncategorized"
    assert category_of(connection, in_bonus) == "gifts"


def test_both_insurer_rules_split_by_direction(connection, card) -> None:
    """The same text is Insurance going out and Refunds & Rewards coming in."""
    categories.add_category(connection, "Insurance", "Test bills")
    categories.add_category(connection, "Refunds & Rewards", "Income")
    rules.add_rule(connection, "BEISPIEL KRANKENKASSE", "Insurance", direction="out")
    rules.add_rule(
        connection,
        "BEISPIEL KRANKENKASSE",
        "Refunds & Rewards",
        direction="in",
    )
    paid = add_row(connection, card, INSURER_OUT, -15000)
    paid_back = add_row(connection, card, INSURER_IN, 4000)

    assert category_of(connection, paid) == "Insurance"
    assert category_of(connection, paid_back) == "Refunds & Rewards"


def test_a_direction_limited_rule_beats_an_equal_general_one(connection, card) -> None:
    """With equal scope and text length, the direction-limited rule wins."""
    rules.add_rule(connection, "SAMPLE SHOP", "groceries")
    rules.add_rule(connection, "SAMPLE SHOP", "dining", direction="out")
    spent = add_row(connection, card, "SAMPLE SHOP 1", -500)
    back = add_row(connection, card, "SAMPLE SHOP 2", 500)
    assert category_of(connection, spent) == "dining"
    assert category_of(connection, back) == "groceries"


def test_a_hand_choice_and_a_confirmed_transfer_beat_a_direction_rule(
    connection, card
) -> None:
    """The resolution order above the rules is unchanged."""
    checking = records.add_account(connection, "Chk", "Test Bank", "p1", "USD")
    rules.add_rule(connection, "CARD PAYMENT", "misc")
    rules.add_rule(connection, "HANDMADE", "misc", direction="out")
    chosen = add_row(connection, card, "HANDMADE 1", -700)
    records.save_correction(connection, chosen, None, "category", "dining")
    out_id = records.add_transaction(
        connection, checking, DAY, -50000, "USD", "CARD PAYMENT"
    )
    in_id = records.add_transaction(connection, card, DAY, 50000, "USD", "CARD PAYMENT")
    transfers.detect_transfers(connection)

    assert category_of(connection, chosen) == "dining"
    assert effective_row(connection, out_id)["category_source"] == "transfer"
    assert effective_row(connection, in_id)["category_source"] == "transfer"


def test_a_split_piece_follows_its_receipts_sign(connection, card) -> None:
    """A piece uses the receipt's direction, not its own amount alone."""
    rules.add_rule(connection, "BIG SHOP", "groceries", direction="out")
    receipt = add_row(connection, card, "BIG SHOP", -10000)
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
    )
    frame = queries.get_transactions(connection, YEAR)
    assert set(frame["category"]) == {"groceries"}

    rules.add_rule(connection, "BIG BONUS", "gifts", direction="out")
    refund_receipt = add_row(connection, card, "BIG BONUS", 10000)
    splits.split_transaction(
        connection, refund_receipt, [splits.SplitPiece(6000), splits.SplitPiece(4000)]
    )
    frame = queries.get_transactions(connection, YEAR)
    pieces = frame[frame["transaction_id"] == refund_receipt]
    assert set(pieces["category"]) == {"uncategorized"}


def test_a_duplicate_text_scope_and_direction_is_refused(connection) -> None:
    """Same text, limits and direction twice is refused with a message."""
    rules.add_rule(connection, "KASSE", "misc", direction="out")
    with pytest.raises(rules.RuleError, match="already exists"):
        rules.add_rule(connection, "kasse", "misc", direction="out")
    # A different direction is a different rule.
    rules.add_rule(connection, "KASSE", "misc", direction="in")
    rules.add_rule(connection, "KASSE", "misc")


def test_a_bad_direction_is_refused(connection) -> None:
    """Only None, 'in' and 'out' are directions."""
    with pytest.raises(rules.RuleError, match="Money"):
        rules.add_rule(connection, "KASSE", "misc", direction="sideways")
    assert rules.find_rule_problems(
        connection, "KASSE", "misc", None, direction="up"
    ) == [rules.BAD_DIRECTION_MESSAGE]


def test_update_rule_saves_the_direction(connection) -> None:
    """Editing a rule can change its direction."""
    rule_id = rules.add_rule(connection, "KASSE", "misc")
    rules.update_rule(connection, rule_id, "KASSE", "misc", None, direction="in")
    frame = rules.list_rules(connection, YEAR)
    assert frame["direction"].tolist() == ["In"]


def test_list_rules_shows_a_direction_label(connection) -> None:
    """List_rules has a `direction` column of Both / In / Out."""
    rules.add_rule(connection, "AAA", "misc")
    rules.add_rule(connection, "BBB", "misc", direction="in")
    rules.add_rule(connection, "CCC", "misc", direction="out")
    frame = rules.list_rules(connection, YEAR)
    assert frame["direction"].tolist() == ["Both", "In", "Out"]


def test_direction_from_label() -> None:
    """The drop-down labels map to stored values."""
    assert rules.direction_from_label("Both") is None
    assert rules.direction_from_label(None) is None
    assert rules.direction_from_label("In") == "in"
    assert rules.direction_from_label("Out") == "out"
    with pytest.raises(ValueError):
        rules.direction_from_label("Sideways")


# --- Extra categories -------------------------------------------------------------


def extras_of(connection: sqlite3.Connection, transaction_id: int) -> tuple:
    """Helper: `(primary, extras text, source)` of a row, from the view."""
    row = effective_row(connection, transaction_id)
    return row["category"], row["extra_categories"], row["extras_source"]


def test_a_rules_extras_reach_every_matching_row_and_go_with_it(
    connection, card
) -> None:
    """Check: past and new rows; editing and deleting take effect at once."""
    past = add_row(connection, card, "SAMPLE GYM")
    rule_id = rules.add_rule(connection, "SAMPLE GYM", "misc", extras=["gifts", "x"])
    new = add_row(connection, card, "SAMPLE GYM")
    assert extras_of(connection, past) == ("misc", '["gifts","x"]', "rule")
    assert extras_of(connection, new) == ("misc", '["gifts","x"]', "rule")

    rules.set_rule_categories(connection, rule_id, "misc", ["y"])
    assert extras_of(connection, past) == ("misc", '["y"]', "rule")
    rules.delete_rule(connection, rule_id)
    assert extras_of(connection, past) == ("uncategorized", "[]", None)
    left = connection.execute("SELECT COUNT(*) FROM rule_extra_categories")
    assert left.fetchone()[0] == 0


def test_editing_another_cell_keeps_the_extras(connection) -> None:
    """Check: a caller that does not name extras cannot lose them."""
    rule_id = rules.add_rule(connection, "GYM", "misc", note="a", extras=["x", "gifts"])
    rules.update_rule(connection, rule_id, "GYM CLUB", "misc", None)
    rules.set_rule_note(connection, rule_id, "b")
    [rule] = rules.list_rules(connection, YEAR).to_dict("records")
    assert (rule["pattern"], rule["extra_categories"]) == ("GYM CLUB", '["x","gifts"]')

    # And the window changes nothing but the categories.
    rules.set_rule_categories(connection, rule_id, "food", [])
    [rule] = rules.list_rules(connection, YEAR).to_dict("records")
    assert (rule["pattern"], rule["note"]) == ("GYM CLUB", "b")
    assert (rule["category"], rule["extra_categories"]) == ("food", "[]")


def test_an_extra_chosen_as_the_rules_category_swaps(connection) -> None:
    """Check: for a rule, in the grid (no extras named) and in the window."""
    rule_id = rules.add_rule(connection, "GYM", "misc", extras=["gifts", "x"])
    rules.update_rule(connection, rule_id, "GYM", "gifts", None)
    assert rules.read_rule_text(connection, rule_id) == ("GYM", "gifts")
    assert rules.read_rule_extras(connection, rule_id) == ("misc", "x")
    rules.set_rule_categories(connection, rule_id, "x", ["misc", "x"])
    assert rules.read_rule_extras(connection, rule_id) == ("misc", "gifts")


@pytest.mark.parametrize(
    ("category", "extras"),
    [
        ("misc", ["misc"]),
        ("misc", ["not listed"]),
        ("misc", ["gifts", "gifts"]),
        ("misc", ["transfer"]),
        ("misc", ["uncategorized"]),
        ("transfer", ["gifts"]),
    ],
)
def test_bad_extras_are_refused_and_nothing_is_stored(
    connection, category: str, extras: list[str]
) -> None:
    """Check: when adding and when editing."""
    with pytest.raises(rules.RuleError):
        rules.add_rule(connection, "GYM", category, extras=extras)
    assert rules.list_rules(connection, YEAR).empty

    rule_id = rules.add_rule(connection, "GYM", "misc", extras=["x"])
    with pytest.raises(rules.RuleError):
        rules.set_rule_categories(connection, rule_id, category, extras)
    assert rules.read_rule_text(connection, rule_id) == ("GYM", "misc")
    assert rules.read_rule_extras(connection, rule_id) == ("x",)


def test_accepting_a_review_rules_suggestion_keeps_its_extras(connection, card) -> None:
    """Check: the row leaves Review as a hand choice with the rule's extras."""
    row = add_row(connection, card, "GYM")
    rules.add_rule(connection, "GYM", "misc", needs_review=True, extras=["gifts"])
    assert effective_row(connection, row)["needs_review"] == 1
    records.save_correction(connection, row, None, "category", "misc")
    stored = effective_row(connection, row)
    assert (stored["needs_review"], stored["category_source"]) == (0, "hand")
    assert extras_of(connection, row) == ("misc", '["gifts"]', "rule")
