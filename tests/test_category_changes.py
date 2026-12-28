"""Tests for renaming and merging categories, on invented data only.

The household below uses one category in every way the app knows, so a table that a
rename or a merge forgets shows up at once.
"""

import ast
import datetime
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import (
    TEST_DATE,
    add_brokerage_row,
    copy_of,
    effective_row,
    insert_remembered,
    raw_refund_link,
)
from household import IDS
from investment_stand_in import add_brokerage
from sample_totals import AS_OF, all_totals
from test_settings import REFUNDS, add_rows_the_settings_decide

from finance import (
    brokerage_marks,
    categories,
    category_changes,
    category_jobs,
    db,
    duplicates,
    extra_categories,
    map_corrections,
    queries,
    records,
    rules,
    sample_data,
    sample_redesign,
    settings,
    splits,
)
from finance.categories import CategoryError

OLD = "Hobby club"
NEW = "Clubs, all"

# Every column that names a category of the list. The two after them are left alone on
# purpose: the history of a split, and the bank's own words.
NAMED_IN = {
    ("app_settings", "value"),
    ("brokerage_marks", "category"),
    ("categories", "name"),
    ("category_map_settings", "category"),
    ("category_suggestions", "category"),
    ("extra_categories", "category"),
    ("overrides", "category"),
    ("refund_categories", "name"),
    ("rule_extra_categories", "category"),
    ("rules", "category"),
    ("transaction_splits", "category"),
}
LEFT_ALONE = {("split_version_pieces", "category"), ("transactions", "bank_category")}


def places_naming(connection: sqlite3.Connection, name: str) -> set[tuple[str, str]]:
    """Helper: every `(table, column)` of the database that holds this exact text."""
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    found = set()
    for (table,) in tables:
        for row in connection.execute(f'SELECT * FROM "{table}"'):
            found |= {(table, column) for column in row.keys() if row[column] == name}
    return found


def history(connection: sqlite3.Connection) -> list[list[tuple]]:
    """Helper: the bank's rows and the split history, which must never change."""
    queries_to_keep = (
        "SELECT * FROM transactions ORDER BY transaction_id",
        "SELECT * FROM split_version_pieces ORDER BY 1, 2",
    )
    return [[tuple(row) for row in connection.execute(sql)] for sql in queries_to_keep]


def everything(connection: sqlite3.Connection) -> list[str]:
    """Helper: the whole database as SQL text, to show that nothing was stored."""
    return list(connection.iterdump())


@pytest.fixture
def used_everywhere(connection: sqlite3.Connection) -> dict[str, int]:
    """A household that uses `OLD` in every possible place; gives the row ids."""
    categories.add_category(connection, OLD, "Play", "evenings out")
    categories.add_category(connection, "Fun", "Play")
    account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
    rows = {}
    for name, cents in (
        ("by hand", -1099),
        ("by rule", -2150),
        ("remembered", -333),
        ("receipt", -1001),
        ("refund", 777),
        ("extra only", -4000),
        ("other", -5000),
    ):
        rows[name] = records.add_transaction(
            connection, account, TEST_DATE, cents, "USD", f"ROW {name.upper()}"
        )
    records.save_correction(connection, rows["by hand"], None, "category", OLD)
    records.save_correction(connection, rows["refund"], None, "category", OLD)
    records.save_correction(connection, rows["other"], None, "category", "Fun")
    rules.add_rule(connection, "ROW BY RULE", OLD, extras=["gifts"])
    rules.add_rule(connection, "ROW EXTRA ONLY", "misc", extras=[OLD, "Fun"])
    insert_remembered(connection, rows["remembered"], OLD)
    splits.split_transaction(
        connection,
        rows["receipt"],
        [splits.SplitPiece(-501, OLD), splits.SplitPiece(-500, "Fun")],
    )
    extra_categories.save_categories(
        connection, rows["other"], None, "Fun", ["gifts", OLD], keep_primary=True
    )
    map_corrections.set_category_map_mode(connection, OLD, "never")
    settings.set_refund_categories(connection, [REFUNDS, OLD])
    settings.set_monthly_default(connection, OLD)
    broker = add_brokerage(connection, "Broker", "p1")
    deposit = add_brokerage_row(connection, broker, "2025-01-05", "Funds Received", 100)
    income = brokerage_marks.Choice(brokerage_marks.INCOME, category=OLD)
    brokerage_marks.mark(connection, deposit, income)
    return rows


# --- Rename -----------------------------------------------------------------------


def test_every_column_that_names_a_category_is_known(connection) -> None:
    """Check: a table added later cannot be forgotten by a rename or a merge."""
    named = set()
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    for (table,) in tables:
        for column in connection.execute(f'PRAGMA table_info("{table}")'):
            if "category" in column["name"]:
                named.add((table, column["name"]))
    others = {("app_settings", "value"), ("categories", "name")}
    assert named == (NAMED_IN | LEFT_ALONE) - others - {("refund_categories", "name")}


def test_a_rename_reaches_every_place(connection, used_everywhere) -> None:
    """Check: bank rows and split history stay as they were."""
    assert places_naming(connection, OLD) == NAMED_IN | {
        ("split_version_pieces", "category")
    }
    kept = history(connection)

    stored = category_changes.rename_category(connection, OLD, f"  {NEW} ")

    assert stored == NEW
    assert places_naming(connection, NEW) == NAMED_IN
    assert places_naming(connection, OLD) == {("split_version_pieces", "category")}
    assert history(connection) == kept
    row = connection.execute("SELECT * FROM categories WHERE name = ?", (NEW,))
    assert tuple(row.fetchone()) == (NEW, "Play", "evenings out")
    other = effective_row(connection, used_everywhere["other"])
    assert other["extra_categories"] == f'["gifts","{NEW}"]'


@pytest.fixture(scope="module")
def household_template(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole sample household, plus refund and monthly rows."""
    household = db.connect(tmp_path_factory.mktemp("changes") / "sample.db")
    db.create_schema(household)
    sample_data.create_sample_household(household, IDS)
    sample_redesign.add_redesign_layer(household, AS_OF)
    add_rows_the_settings_decide(household)
    return household


def with_name(totals: dict, old: str, new: str) -> dict:
    """Helper: the same totals with one category under another name (or added to it)."""
    changed = {}
    for person, figures in totals.items():
        months = {}
        for month, by_category in figures["categories"].items():
            months[month] = {}
            for name, cents in by_category.items():
                key = new if name == old else name
                months[month][key] = months[month].get(key, 0) + cents
        changed[person] = {"months": figures["months"], "categories": months}
    return changed


def test_a_rename_moves_no_figure_of_any_month(household_template, tmp_path) -> None:
    """Check: every total to the cent, for everyone and each person."""
    household = copy_of(household_template, tmp_path / "copy.db")
    before = all_totals(household)
    category_changes.rename_category(household, "Eating Out", "Restaurants")
    after = all_totals(household)
    assert after == with_name(before, "Eating Out", "Restaurants")
    assert after != before


def test_only_the_capitals_may_change(connection, used_everywhere) -> None:
    """Check: the edge case, "Hobby club" to "HOBBY CLUB" is no clash with itself."""
    category_changes.rename_category(connection, OLD, OLD.upper())
    assert places_naming(connection, OLD.upper()) == NAMED_IN


@pytest.mark.parametrize(
    ("new_name", "fragment"),
    [
        ("fun", "'Fun' is already in the list. Use Merge"),
        ("Transfer", "built in"),
        ("uncategorized", "built in"),
        ("+ Add another", "choice in the drop-downs"),
        ("   ", "enter a name"),
    ],
)
def test_a_bad_new_name_stores_nothing(
    connection, used_everywhere, new_name: str, fragment: str
) -> None:
    """Check: the edge cases."""
    before = everything(connection)
    with pytest.raises(CategoryError, match=re.escape(fragment)):
        category_changes.rename_category(connection, OLD, new_name)
    with pytest.raises(CategoryError, match="not in the list"):
        category_changes.rename_category(connection, "Nope", "Fine")
    assert everything(connection) == before


def test_a_rename_to_an_unlisted_name_in_use_is_refused(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: it would join the two and turn the deposit into a refund."""
    row = add_txn(5000, description="DEPOSIT")
    records.set_override(connection, row, category="Cash back")
    settings.set_refund_categories(connection, ["treats"])
    before = everything(connection)
    with pytest.raises(CategoryError, match="Add it to the list first"):
        category_changes.rename_category(connection, "treats", "Cash back")
    assert everything(connection) == before
    # The way the message names works, and so does a change of capitals.
    categories.add_category(connection, "Cash back", "Test", None)
    category_changes.merge_categories(connection, "Cash back", "treats")
    assert category_changes.rename_category(connection, "treats", "Treats") == "Treats"


def test_new_capitals_already_typed_on_a_row_are_refused_with_a_way_out(
    connection: sqlite3.Connection, add_txn: Callable[..., int]
) -> None:
    """Check: the message's advice works, step by step."""
    typed = add_txn(-500, description="MARKET")
    records.set_override(connection, typed, category="Treats")
    listed = add_txn(-700, description="SWEETS")
    records.save_correction(connection, listed, None, "category", "treats")
    # A Map setting outlives the rows it was made for, so it must not block the way.
    map_corrections.set_category_map_mode(connection, "Treats", "never")
    with pytest.raises(CategoryError, match="Rename this category to something else"):
        category_changes.rename_category(connection, "treats", "Treats")

    category_changes.rename_category(connection, "treats", "for now")
    categories.add_category(connection, "Treats", "Test", None)
    category_changes.merge_categories(connection, "for now", "Treats")
    for row in (typed, listed):
        assert effective_row(connection, row)["category"] == "Treats"
    assert not categories.is_listed(connection, "for now")


def make_updates_of_suggestions_fail(connection: sqlite3.Connection) -> None:
    """Helper: a trap in one of the later tables, so a change breaks half way."""
    connection.execute(
        "CREATE TEMP TRIGGER trap BEFORE UPDATE ON main.category_suggestions"
        " BEGIN SELECT RAISE(ABORT, 'trap'); END"
    )


@pytest.mark.parametrize(
    "change", [category_changes.rename_category, category_changes.merge_categories]
)
def test_a_failure_half_way_stores_nothing(connection, used_everywhere, change) -> None:
    """Check: all together or not at all."""
    before = everything(connection)
    make_updates_of_suggestions_fail(connection)
    target = "Fun" if change is category_changes.merge_categories else NEW
    with pytest.raises(sqlite3.IntegrityError, match="trap"):
        change(connection, OLD, target)
    assert everything(connection) == before


def test_a_hidden_duplicate_follows_too(connection, used_everywhere) -> None:
    """Check: the edge case, a row left out of the view is right if it comes back."""
    row_id = used_everywhere["by hand"]
    # Any mark hides a row; this one skips the check of what may be a duplicate.
    connection.execute("DROP TRIGGER possible_duplicate_rows_match")
    connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at)"
        " VALUES (?, ?, '2026-10-02T08:00:00', ?, '2026-10-02T08:00:00')",
        (row_id, used_everywhere["other"], duplicates.WAITING),
    )
    assert queries.get_effective_row(connection, row_id, None).empty
    category_changes.rename_category(connection, OLD, NEW)
    category_changes.merge_categories(connection, NEW, "Fun")
    connection.execute("DELETE FROM possible_duplicates")
    assert effective_row(connection, row_id)["category"] == "Fun"


# --- Groups -----------------------------------------------------------------------


def test_a_group_is_renamed_with_all_its_categories(connection, used_everywhere):
    """Check: past rows count in the new group."""
    category_changes.rename_group(connection, "Play", " Leisure ")
    assert category_changes.count_in_group(connection, "Play") == 0
    assert category_changes.count_in_group(connection, "Leisure") == 2
    row = effective_row(connection, used_everywhere["by hand"])
    assert row["category_group"] == "Leisure"
    # Only the capitals.
    category_changes.rename_group(connection, "Leisure", "LEISURE")
    assert category_changes.count_in_group(connection, "LEISURE") == 2


def test_joining_two_groups_must_be_asked_for(connection, used_everywhere) -> None:
    """Check: the joined group keeps the other's capitals."""
    categories.add_category(connection, "Bikes", "Sport")
    assert category_changes.find_group(connection, " play ") == "Play"
    assert category_changes.find_group(connection, "play", not_this="Play") is None
    with pytest.raises(CategoryError, match="'Play' already exists"):
        category_changes.rename_group(connection, "Sport", "play")
    assert category_changes.count_in_group(connection, "Sport") == 1

    category_changes.rename_group(connection, "Sport", "play", join=True)
    assert category_changes.count_in_group(connection, "Play") == 3


@pytest.mark.parametrize("name", ["transfer", "UNCATEGORIZED", "No group", "  "])
def test_reserved_group_names_are_refused(connection, used_everywhere, name) -> None:
    """Check: a group can never look like one of the app's own headings."""
    with pytest.raises(CategoryError, match="^Group: "):
        category_changes.rename_group(connection, "Play", name, join=True)
    with pytest.raises(CategoryError, match="^Group: "):
        categories.set_group(connection, OLD, name)
    with pytest.raises(CategoryError, match="not there any more"):
        category_changes.rename_group(connection, "Nope", "Fine")
    assert category_changes.count_in_group(connection, "Play") == 2


# --- Merge ------------------------------------------------------------------------


def test_a_merge_reaches_every_place(connection, used_everywhere) -> None:
    """Check: everything that named one names the other."""
    kept = history(connection)
    category_changes.merge_categories(connection, OLD, "Fun")

    assert places_naming(connection, OLD) == {("split_version_pieces", "category")}
    assert history(connection) == kept
    for name in ("by hand", "by rule", "remembered", "other"):
        row = effective_row(connection, used_everywhere[name])
        assert row["category"] == "Fun"
    # "Fun" with the extra OLD: Fun once. The other extra stays.
    other = effective_row(connection, used_everywhere["other"])
    assert other["extra_categories"] == '["gifts"]'
    # A rule with both as extras keeps one; a rule never lists its own category.
    only = effective_row(connection, used_everywhere["extra only"])
    assert (only["category"], only["extra_categories"]) == ("misc", '["Fun"]')
    both_settings = settings.read_settings(connection)
    assert both_settings.refund_categories == ("Fun", REFUNDS)
    assert both_settings.monthly_default == "Fun"
    assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def test_an_extra_that_becomes_the_category_goes(connection) -> None:
    """Check: the other way round, on a row, a piece and a rule."""
    account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
    add = lambda cents, text: records.add_transaction(  # noqa: E731
        connection, account, TEST_DATE, cents, "USD", text
    )
    row, receipt, ruled = add(-100, "A"), add(-300, "B"), add(-500, "GYM")
    extra_categories.save_categories(
        connection, row, None, "misc", ["gifts"], keep_primary=False
    )
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-100, "misc"), splits.SplitPiece(-200)]
    )
    [first, _second] = connection.execute(
        "SELECT split_id FROM transaction_splits ORDER BY split_id"
    ).fetchall()
    extra_categories.save_categories(
        connection, receipt, first["split_id"], "misc", ["x", "gifts"], True
    )
    rules.add_rule(connection, "GYM", "misc", extras=["gifts"])

    category_changes.merge_categories(connection, "misc", "gifts")

    shown = [
        effective_row(connection, row),
        effective_row(connection, receipt, first["split_id"]),
        effective_row(connection, ruled),
    ]
    assert [one["category"] for one in shown] == ["gifts"] * 3
    assert [one["extra_categories"] for one in shown] == ["[]", '["x"]', "[]"]
    left = connection.execute("SELECT COUNT(*) FROM rule_extra_categories")
    assert left.fetchone()[0] == 0


def test_the_targets_total_is_the_sum_of_the_two(household_template, tmp_path) -> None:
    """Check: all other totals of every month are the same."""
    household = copy_of(household_template, tmp_path / "copy.db")
    before = all_totals(household)
    preview = category_changes.preview_merge(household, "Eating Out", "Groceries")
    assert all_totals(household) == before

    category_changes.merge_categories(household, "Eating Out", "Groceries")

    assert all_totals(household) == with_name(before, "Eating Out", "Groceries")
    assert preview.becomes_refund is None
    assert all(
        line.income_change_cents == line.spending_change_cents == 0
        for line in preview.summary.lines
    )


def view_rows(connection: sqlite3.Connection) -> dict[tuple, dict]:
    """Helper: every row of the view by its key."""
    rows = connection.execute("SELECT * FROM v_effective_transactions")
    return {(row["transaction_id"], row["split_id"]): dict(row) for row in rows}


def summed(rows: dict[tuple, dict], counts) -> dict[str, int]:
    """Helper: the total per currency of the rows a test function accepts."""
    totals: dict[str, int] = {}
    for row in rows.values():
        if counts(row):
            currency = row["currency"]
            totals[currency] = totals.get(currency, 0) + row["amount_cents"]
    return totals


@pytest.mark.parametrize(
    ("source", "target", "refund"),
    [
        (REFUNDS, "Salary", "Salary"),
        ("Salary", REFUNDS, "Salary"),
        ("Rent", "Utilities", None),
    ],
)
def test_the_warning_equals_the_real_change(
    household_template, tmp_path, source: str, target: str, refund: str | None
) -> None:
    """Check: with the refund mark on either side and on none."""
    household = copy_of(household_template, tmp_path / "copy.db")
    before = view_rows(household)
    preview = category_changes.preview_merge(household, source, target)
    category_changes.merge_categories(household, source, target)
    after = view_rows(household)

    changed = [
        key
        for key, old in before.items()
        if (old["category"], old["money_in_kind"])
        != (after[key]["category"], after[key]["money_in_kind"])
    ]
    months = sorted(before[key]["txn_date"][:7] for key in changed)
    summary = preview.summary
    assert preview.becomes_refund == refund
    assert summary.transaction_count == len({key[0] for key in changed}) > 0
    assert (summary.first_month, summary.last_month) == (months[0], months[-1])
    for line in summary.lines:
        for counts, sign, expected in (
            (queries.counts_as_income, 1, line.income_change_cents),
            (queries.counts_as_spending, -1, line.spending_change_cents),
        ):
            old_total = summed(before, counts).get(line.currency, 0)
            new_total = summed(after, counts).get(line.currency, 0)
            assert sign * (new_total - old_total) == expected
    assert (summary.lines[0].income_change_cents < 0) == (refund is not None)


def test_the_warning_counts_a_linked_refund_with_its_purchase(connection) -> None:
    """Check: the refund moves along, in the purchase's month."""
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    rows = []
    for when, cents, category in (
        (datetime.date(2025, 3, 12), -12000, "shopping"),
        (datetime.date(2026, 11, 5), 4000, "misc"),
    ):
        row_id = records.add_transaction(connection, card, when, cents, "USD", "SHOES")
        records.set_override(connection, row_id, category=category)
        rows.append(row_id)
    purchase, refund = rows
    raw_refund_link(connection, (refund, None), (purchase, None))

    summary = category_changes.preview_merge(connection, "shopping", "gifts").summary
    assert summary.transaction_count == 2
    assert (summary.first_month, summary.last_month) == ("2025-03", "2025-03")
    assert summary.lines[0].moved_cents == 16000

    category_changes.merge_categories(connection, "shopping", "gifts")
    march = queries.Filters(datetime.date(2025, 3, 1), datetime.date(2025, 3, 31))
    spending = queries.get_spending_by_category(connection, march)
    assert dict(zip(spending["category"], spending["spent_cents"], strict=True)) == {
        "gifts": 8000
    }


def test_a_money_in_choice_made_by_hand_is_kept(connection, used_everywhere) -> None:
    """Check: a row marked income by hand stays income when its category is a refund."""
    row_id = used_everywhere["refund"]
    records.save_correction(connection, row_id, None, "money_in_kind", "income")
    category_changes.merge_categories(connection, OLD, "Fun")
    assert effective_row(connection, row_id)["money_in_kind"] == "income"


def test_the_preview_counts_rules_and_stores_nothing(
    connection, used_everywhere
) -> None:
    """Check: a rule with it only as an extra counts too."""
    before = everything(connection)
    preview = category_changes.preview_merge(connection, OLD, "Fun")
    assert everything(connection) == before
    assert preview.rule_count == 2
    # By hand, by rule, remembered, the receipt, the refund.
    assert preview.summary.transaction_count == 5
    # "extra only" and "other" lose the extra, and nothing else.
    assert preview.summary.extras_changed_count == 2


@pytest.mark.parametrize("own_mode", [None, "always"])
def test_the_map_setting_of_the_target_wins(
    connection, used_everywhere, own_mode: str | None
) -> None:
    """Check: b's own Map setting is kept; without one it takes A's."""
    if own_mode is not None:
        connection.execute(
            "INSERT INTO category_map_settings VALUES ('Fun', ?)", (own_mode,)
        )
    category_changes.merge_categories(connection, OLD, "Fun")
    rows = connection.execute("SELECT category, map_mode FROM category_map_settings")
    assert [tuple(row) for row in rows] == [("Fun", own_mode or "never")]


@pytest.mark.parametrize(
    ("source", "target", "fragment"),
    [
        (OLD, OLD, "into itself"),
        (OLD, "transfer", "built in"),
        (OLD, "uncategorized", "built in"),
        (OLD, "Gone", "not in the list"),
        ("transfer", "Fun", "built in"),
        ("Gone", "Fun", "not in the list"),
    ],
)
def test_a_bad_merge_is_refused(
    connection, used_everywhere, source: str, target: str, fragment: str
) -> None:
    """Check: the edge cases, for the warning and for the merge itself."""
    before = everything(connection)
    for change in (category_changes.preview_merge, category_changes.merge_categories):
        with pytest.raises(CategoryError, match=fragment):
            change(connection, source, target)
    assert everything(connection) == before


def test_waiting_monthly_charges_follow_the_default(connection) -> None:
    """Check: the default for monthly charges is merged, and its rows move along."""
    account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
    for month in (2, 3, 4, 5):
        records.add_transaction(
            connection,
            account,
            datetime.date(2026, month, 9),
            -1307,
            "USD",
            "INVENTED STREAMING",
        )
    settings.set_monthly_default(connection, "misc")
    category_jobs.run_jobs(connection)
    waiting = {
        key for key, row in view_rows(connection).items() if row["category"] == "misc"
    }
    assert waiting

    preview = category_changes.preview_merge(connection, "misc", "gifts")
    category_changes.merge_categories(connection, "misc", "gifts")
    after = view_rows(connection)
    assert {after[key]["category"] for key in waiting} == {"gifts"}
    assert preview.summary.transaction_count == len(waiting)


# --- No category of the list is named in the code ----------------------------------

# Headings, not the categories of the same name: "Flights" on the Flights page, and
# "Gifts" above the money a person was given, in "Who carried what" and on People.
HEADINGS = {
    ("flights_view.py", "Flights"),
    ("carried_view.py", "Gifts"),
    ("people_view.py", "Gifts"),
}


def test_no_code_names_a_category_of_the_list(household_template) -> None:
    """Check: so a rename in the app can never break a function."""
    names = categories.category_names(household_template)
    assert "Groceries" in names
    project = Path(__file__).resolve().parent.parent
    found = set()
    for folder in ("finance", "app", "mcp_server"):
        for path in (project / folder).rglob("*.py"):
            # The invented household is allowed to name its own categories.
            if path.name.startswith("sample_"):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and node.value in names:
                    found.add((path.name, node.value))
    assert found == HEADINGS
    # The views, and the triggers of the layout, may only name the two built-in ones.
    # The database gives the text of each.
    statements = household_template.execute(
        "SELECT sql FROM sqlite_master WHERE type IN ('view', 'trigger')"
    ).fetchall()
    assert len(statements) > 60
    for (sql,) in statements:
        assert not [name for name in names if f"'{name}'" in sql]
