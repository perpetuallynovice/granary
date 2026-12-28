"""Tests for the two category settings (`finance/settings.py`).

The first part shows that no total moves by accident. It compares with the group
`category totals` of `sample_answers.json`, a "golden file": saved, known-good answers.
If that test fails, the code changed what a month adds up to; the file is not what needs
editing.

All data is invented.
"""

import datetime
import json
import sqlite3
from pathlib import Path

import pytest
from conftest import (
    copy_of,
    effective_row,
    insert_claude_suggestion,
    insert_remembered,
)
from household import IDS
from sample_totals import AS_OF, all_totals

from finance import (
    categories,
    category_jobs,
    change_preview,
    db,
    items,
    queries,
    records,
    rules,
    sample_data,
    sample_redesign,
    settings,
    splits,
)

ANSWERS_FILE = Path(__file__).parent / "sample_answers.json"


def saved_totals() -> dict:
    """Helper: each month and category of the sample, as they were saved."""
    answers = json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))
    return answers["category totals"]


REFUNDS = "Refunds & Rewards"
MONTHLY_DEFAULT = "uncategorized"
# Another choice than the starting value.
OLD_DEFAULT = "Digital"


def add_rows_the_settings_decide(connection: sqlite3.Connection) -> None:
    """Helper: give the sample rows whose treatment depends on each setting.

    The plain sample has no money in filed under "Refunds & Rewards", so without
    these rows the test below could not notice a lost refund rule.
    """
    account = connection.execute(
        "SELECT account_id FROM accounts WHERE name = 'K Checking'"
    ).fetchone()["account_id"]
    categories.add_category(connection, REFUNDS, "Income")
    refund = records.add_transaction(
        connection, account, datetime.date(2026, 5, 6), 1999, "USD", "CASHBACK BONUS"
    )
    records.set_override(connection, refund, category=REFUNDS)

    # The same charge four months running, which no rule names: a monthly charge.
    for month in (2, 3, 4, 5):
        day = datetime.date(2026, month, 9)
        records.add_transaction(
            connection, account, day, -1307, "USD", "INVENTED STREAMING"
        )
    category_jobs.run_jobs(connection)


@pytest.fixture(scope="module")
def household_template(
    tmp_path_factory: pytest.TempPathFactory,
) -> sqlite3.Connection:
    """The whole sample household, both layers, plus the rows above."""
    connection = db.connect(tmp_path_factory.mktemp("settings") / "sample.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, AS_OF)
    add_rows_the_settings_decide(connection)
    return connection


# --- Installing the feature changes nothing -------------------------------------


def test_every_month_and_category_adds_up_as_before(
    household_template: sqlite3.Connection,
) -> None:
    """Check: for everyone and for each person."""
    expected = saved_totals()

    assert all_totals(household_template) == expected


def test_the_saved_figures_depend_on_both_settings() -> None:
    """Check: the sample holds rows that each setting treats.

    A charge that ignored the monthly default would be "uncategorized" as well, so the
    test after this one repeats the comparison with a real category as the default.
    """
    expected = saved_totals()
    may_categories = expected["everyone"]["categories"]["2026-05"]

    # A refund lowers spending, so its category shows a negative amount spent.
    assert may_categories[REFUNDS] == -1999
    assert may_categories[MONTHLY_DEFAULT] >= 1307


def test_the_sample_totals_follow_another_monthly_default(
    household_template: sqlite3.Connection, tmp_path: Path
) -> None:
    """Check: with "Digital" chosen, only the streaming charge moves there."""
    household = copy_of(household_template, tmp_path / "household.db")
    expected = saved_totals()
    for person in ("everyone", "p1"):
        for month in ("2026-02", "2026-03", "2026-04", "2026-05"):
            month_categories = expected[person]["categories"][month]
            month_categories[OLD_DEFAULT] = month_categories.pop(MONTHLY_DEFAULT)

    settings.set_monthly_default(household, OLD_DEFAULT)

    assert all_totals(household) == expected
    household.close()


# --- The names live in the database, not in the code -----------------------------

# The invented household may use any name it likes.
SAMPLE_FILES = {"sample_data.py", "sample_redesign.py"}


def test_no_app_code_names_the_two_categories() -> None:
    """Check: only the starting value in `schema.sql` names one, and only once."""
    project = Path(__file__).resolve().parent.parent
    found = []
    for folder in ("finance", "app", "mcp_server"):
        for path in (project / folder).rglob("*"):
            is_code = path.suffix in (".py", ".sql", ".js", ".css")
            if not is_code:
                continue
            if path.name in SAMPLE_FILES:
                continue
            text = path.read_text(encoding="utf-8")
            if OLD_DEFAULT in text or REFUNDS in text:
                found.append(path.name)
    assert found == ["schema.sql"]
    schema = (project / "finance" / "schema.sql").read_text(encoding="utf-8")
    assert (schema.count(REFUNDS), schema.count(OLD_DEFAULT)) == (1, 0)


# --- Reading ----------------------------------------------------------------------


def test_a_new_database_starts_with_these_settings(
    connection: sqlite3.Connection,
) -> None:
    """Check: the starting values, before any category is loaded."""
    assert settings.read_settings(connection) == settings.Settings(
        (REFUNDS,), MONTHLY_DEFAULT
    )


# --- Refund categories ------------------------------------------------------------

YEAR_START = datetime.date(2026, 1, 1)
YEAR_END = datetime.date(2026, 12, 31)
NOTHING_CHANGES = change_preview.ChangeSummary(0, None, None, ())


def month_figures(connection: sqlite3.Connection, currency: str) -> tuple[int, int]:
    """Helper: a year's spending and income of the rows in one currency.

    No exchange rate is stored in these tests, so rows in another currency are
    left out and each currency can be checked on its own.
    """
    filters = queries.Filters(YEAR_START, YEAR_END, currency=currency)
    frame = queries.get_monthly_figures(connection, filters)
    return int(frame["spent_cents"].sum()), int(frame["earned_cents"].sum())


def every_figure(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every row of the view, to compare before and after exactly."""
    rows = connection.execute(
        "SELECT * FROM v_effective_transactions ORDER BY transaction_id, split_id"
    )
    return [tuple(row) for row in rows]


# What a setting must never write to.
UNTOUCHED_TABLES = (
    "SELECT * FROM transactions",
    "SELECT * FROM overrides",
    "SELECT * FROM transaction_splits",
    "SELECT * FROM rules",
    "SELECT * FROM category_suggestions",
    "SELECT * FROM monthly_charges",
)


def stored_choices(connection: sqlite3.Connection) -> list[list[tuple]]:
    """Helper: everything in the tables a setting must leave alone."""
    return [[tuple(row) for row in connection.execute(sql)] for sql in UNTOUCHED_TABLES]


@pytest.fixture
def money_in(connection: sqlite3.Connection, make_typed_account) -> sqlite3.Connection:
    """A database with money filed under "misc" in every awkward way."""
    checking = make_typed_account("Checking", "p1", "checking")
    euro = make_typed_account("Giro", "p2", "checking", "EUR")
    card = make_typed_account("Card", "p1", "credit_card")

    def add(account: int, month: int, cents: int, currency: str = "USD") -> int:
        day = datetime.date(2026, month, 5)
        row_id = records.add_transaction(
            connection, account, day, cents, currency, "INVENTED"
        )
        records.set_override(connection, row_id, category="misc")
        return row_id

    # These change: odd cents, and euros beside dollars.
    add(checking, 3, 3333)
    add(checking, 7, 1)
    add(euro, 12, 1999, "EUR")
    # One receipt with two pieces that change and one that does not.
    receipt = add(checking, 5, 1001)
    splits.split_transaction(
        connection,
        receipt,
        [
            splits.SplitPiece(334, "misc"),
            splits.SplitPiece(334, "misc"),
            splits.SplitPiece(333, "gifts"),
        ],
    )
    # These do not: money out, a card (a refund already), a kind set by hand, a
    # linked resale, and a transfer.
    add(checking, 1, -4567)
    add(card, 1, 2500)
    by_hand = add(checking, 1, 10_001)
    records.set_money_in_kind(connection, by_hand, "income")
    resale = add(checking, 1, 50_000)
    items.link_transaction(
        connection, resale, items.add_item(connection, "Old bike"), items.SALE
    )
    moved = add(checking, 1, 70_000)
    records.set_override(connection, moved, category="transfer")
    return connection


def test_preview_refunds_counts_rows_and_amounts_per_currency(
    money_in: sqlite3.Connection,
) -> None:
    """Check: months, one line per currency, a broken-up receipt once."""
    summary = settings.preview_refunds(money_in, [REFUNDS, "misc"])

    dollars = 3333 + 1 + 334 + 334
    assert summary == change_preview.ChangeSummary(
        transaction_count=4,
        first_month="2026-03",
        last_month="2026-12",
        lines=(
            change_preview.CurrencyChange("EUR", -1999, -1999, 0),
            change_preview.CurrencyChange("USD", -dollars, -dollars, 0),
        ),
    )


def test_the_preview_stores_nothing(money_in: sqlite3.Connection) -> None:
    """Check: a warning that is never confirmed changes nothing."""
    before = every_figure(money_in)

    settings.preview_refunds(money_in, ["misc"])

    assert not money_in.in_transaction
    assert settings.read_settings(money_in).refund_categories == (REFUNDS,)
    assert every_figure(money_in) == before


@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_the_preview_equals_the_real_change(
    money_in: sqlite3.Connection, currency: str
) -> None:
    """Check: to the cent, against the figures the pages show."""
    spent_before, earned_before = month_figures(money_in, currency)
    summary = settings.preview_refunds(money_in, ["misc"])
    [line] = [line for line in summary.lines if line.currency == currency]

    settings.set_refund_categories(money_in, ["misc"])

    spent_after, earned_after = month_figures(money_in, currency)
    assert line.income_change_cents == earned_after - earned_before < 0
    assert line.spending_change_cents == spent_after - spent_before
    # What was kept (income minus spending) does not move.
    assert earned_after - spent_after == earned_before - spent_before


def test_setting_and_undoing_restores_every_figure(
    money_in: sqlite3.Connection,
) -> None:
    """Check: no stored row or choice is rewritten."""
    figures, choices = every_figure(money_in), stored_choices(money_in)

    settings.set_refund_categories(money_in, [REFUNDS, "misc"])
    assert every_figure(money_in) != figures
    assert stored_choices(money_in) == choices
    settings.set_refund_categories(money_in, [REFUNDS])

    assert every_figure(money_in) == figures


def test_an_emptied_list_makes_refunds_income(
    connection: sqlite3.Connection, make_typed_account
) -> None:
    """Check: the list may be empty; the amounts then go up."""
    account = make_typed_account("Checking", "p1", "checking")
    row = records.add_transaction(connection, account, YEAR_START, 777, "USD", "BACK")
    records.set_override(connection, row, category=REFUNDS)

    summary = settings.preview_refunds(connection, [])
    settings.set_refund_categories(connection, [])

    assert summary.lines == (change_preview.CurrencyChange("USD", 777, 777, 0),)
    assert effective_row(connection, row)["money_in_kind"] == "income"
    assert settings.read_settings(connection).refund_categories == ()


def test_an_unlisted_refund_category_is_refused_and_nothing_is_stored(
    money_in: sqlite3.Connection,
) -> None:
    """Check: by the preview and by the save."""
    for change in (settings.preview_refunds, settings.set_refund_categories):
        with pytest.raises(settings.SettingsError, match="'nowhere' is not in"):
            change(money_in, ["misc", "nowhere"])
        assert not money_in.in_transaction
    assert settings.read_settings(money_in).refund_categories == (REFUNDS,)


@pytest.mark.parametrize("name", ["transfer", "uncategorized"])
def test_a_built_in_name_cannot_be_a_refund_category(
    connection: sqlite3.Connection, name: str
) -> None:
    """Check: the two built-in names are not in the list, so they are refused."""
    with pytest.raises(settings.SettingsError):
        settings.set_refund_categories(connection, [name])


def test_a_stored_name_that_is_not_listed_can_be_kept(
    connection: sqlite3.Connection,
) -> None:
    """Check: a new database keeps its refund rule when something is added."""
    assert not categories.is_listed(connection, REFUNDS)

    settings.set_refund_categories(connection, ["misc", REFUNDS, "misc"])

    assert settings.read_settings(connection).refund_categories == ("misc", REFUNDS)


# --- The default for monthly charges ----------------------------------------------


@pytest.fixture
def monthly_rows(
    connection: sqlite3.Connection, make_typed_account
) -> tuple[sqlite3.Connection, dict[str, int]]:
    """Monthly charges, each decided in another way, by the name of that way."""
    account = make_typed_account("Card", "p1", "credit_card")
    euro = make_typed_account("Giro", "p2", "checking", "EUR")
    ids = {}
    ways = ("undecided", "hand", "rule", "memory", "claude", "undecided_euro")
    for month, way in enumerate(ways, start=1):
        in_euros = way == "undecided_euro"
        ids[way] = records.add_transaction(
            connection,
            euro if in_euros else account,
            datetime.date(2026, month, 9),
            -1307,
            "EUR" if in_euros else "USD",
            f"SHOP {way.upper()}",
        )
        connection.execute(
            "INSERT INTO monthly_charges VALUES (?, ?, 1307, ?, 3)",
            (ids[way], way, "EUR" if in_euros else "USD"),
        )
    records.set_override(connection, ids["hand"], category="gifts")
    rules.add_rule(connection, "SHOP RULE", "utilities")
    insert_remembered(connection, ids["memory"], "dining")
    insert_claude_suggestion(connection, ids["claude"], "taxi")
    return connection, ids


def test_only_undecided_monthly_charges_follow_the_default(monthly_rows) -> None:
    """Check: the moved rows still wait on Review."""
    connection, ids = monthly_rows
    waiting_before = queries.count_review_rows(connection)

    settings.set_monthly_default(connection, "misc")

    found = {way: effective_row(connection, ids[way])["category"] for way in ids}
    assert found == {
        "undecided": "misc",
        "hand": "gifts",
        "rule": "utilities",
        "memory": "dining",
        "claude": "taxi",
        "undecided_euro": "misc",
    }
    moved = effective_row(connection, ids["undecided"])
    assert (moved["needs_review"], moved["review_reason"]) == (1, "monthly")
    assert queries.count_review_rows(connection) == waiting_before


def test_preview_monthly_default_says_how_much_moves(monthly_rows) -> None:
    """Check: the amount per currency; income and spending stay."""
    connection, _ids = monthly_rows

    summary = settings.preview_monthly_default(connection, "misc")

    assert summary == change_preview.ChangeSummary(
        transaction_count=2,
        first_month="2026-01",
        last_month="2026-06",
        lines=(
            change_preview.CurrencyChange("EUR", 0, 0, 1307),
            change_preview.CurrencyChange("USD", 0, 0, 1307),
        ),
    )
    assert settings.read_settings(connection).monthly_default == MONTHLY_DEFAULT


def test_the_moved_amount_is_what_the_category_gains(monthly_rows) -> None:
    """Check: for the default, against the spending chart's own figures."""
    connection, _ids = monthly_rows
    filters = queries.Filters(YEAR_START, YEAR_END, currency="USD")
    settings.set_monthly_default(connection, "misc")

    spending = queries.get_spending_by_category(connection, filters)

    by_category = dict(zip(spending["category"], spending["spent_cents"], strict=True))
    assert by_category["misc"] == 1307
    assert MONTHLY_DEFAULT not in by_category


def test_a_default_that_moves_nothing(connection: sqlite3.Connection) -> None:
    """Check: no such monthly charge gives a count of 0, so no question is asked."""
    assert settings.preview_monthly_default(connection, "misc") == NOTHING_CHANGES


@pytest.mark.parametrize(
    "name", [None, "", "transfer", "Transfer", "Uncategorized", "nowhere"]
)
def test_a_default_that_may_not_be_used_is_refused(
    connection: sqlite3.Connection, name: str | None
) -> None:
    """Check: by the preview and by the save; nothing is stored."""
    for change in (settings.preview_monthly_default, settings.set_monthly_default):
        with pytest.raises(settings.SettingsError):
            change(connection, name)
    assert settings.read_settings(connection).monthly_default == MONTHLY_DEFAULT


def test_the_default_can_be_kept_when_it_is_not_listed(
    connection: sqlite3.Connection,
) -> None:
    """Check: saving an untouched value that is missing from the list is allowed."""
    connection.execute("UPDATE app_settings SET value = 'Old name'")
    settings.set_monthly_default(connection, "Old name")
    assert settings.read_settings(connection).monthly_default == "Old name"


def test_uncategorized_can_be_chosen_again(connection: sqlite3.Connection) -> None:
    """Check: it is built in, so it needs no place in the category list."""
    settings.set_monthly_default(connection, "misc")

    settings.set_monthly_default(connection, MONTHLY_DEFAULT)

    assert not categories.is_listed(connection, MONTHLY_DEFAULT)
    assert settings.read_settings(connection).monthly_default == MONTHLY_DEFAULT


def test_only_a_name_that_is_hard_to_choose_again_is_given_up(
    connection: sqlite3.Connection,
) -> None:
    """Check: no "not in your list" line for the built-in name or a listed one."""
    for old, expected in (
        (MONTHLY_DEFAULT, []),
        ("misc", []),
        ("Old name", ["Old name"]),
    ):
        found = settings.unlisted_names_given_up(connection, [old], ["gifts"])
        assert found == expected


def test_the_old_default_can_be_deleted_once_it_is_not_named(
    connection: sqlite3.Connection,
) -> None:
    """Check: the new default is the one that is protected."""
    categories.add_category(connection, OLD_DEFAULT, "Test other")
    settings.set_monthly_default(connection, OLD_DEFAULT)
    settings.set_monthly_default(connection, "misc")

    categories.delete_category(connection, OLD_DEFAULT)

    assert not categories.is_listed(connection, OLD_DEFAULT)
    with pytest.raises(categories.CategoryError, match="Settings page"):
        categories.delete_category(connection, "misc")


def test_changing_the_default_back_restores_every_figure(monthly_rows) -> None:
    """Check: for the second setting."""
    connection, _ids = monthly_rows
    figures, choices = every_figure(connection), stored_choices(connection)

    settings.set_monthly_default(connection, "misc")
    assert every_figure(connection) != figures
    assert stored_choices(connection) == choices
    settings.set_monthly_default(connection, MONTHLY_DEFAULT)

    assert every_figure(connection) == figures


def test_no_category_job_needs_to_run_after_a_change(
    household_template: sqlite3.Connection, tmp_path: Path
) -> None:
    """Check: shop memory and monthly charges find the same with either setting."""
    household = copy_of(household_template, tmp_path / "household.db")
    settings.set_monthly_default(household, "Phone")
    settings.set_refund_categories(household, ["Salary"])
    before = stored_choices(household)

    category_jobs.run_jobs(household)

    # Row numbers may be given out afresh, so compare the rest of each row.
    after = stored_choices(household)
    # `key=str` sorts as text, because an empty value cannot be compared.
    assert [sorted((row[1:] for row in table), key=str) for table in after] == [
        sorted((row[1:] for row in table), key=str) for table in before
    ]
    household.close()


def test_the_sample_household_comes_back_to_its_totals(
    household_template: sqlite3.Connection, tmp_path: Path
) -> None:
    """Check: on the whole sample, every month and category."""
    household = copy_of(household_template, tmp_path / "household.db")
    expected = saved_totals()

    settings.set_monthly_default(household, "Phone")
    settings.set_refund_categories(household, ["Salary"])
    assert all_totals(household) != expected
    settings.set_monthly_default(household, MONTHLY_DEFAULT)
    settings.set_refund_categories(household, [REFUNDS])

    assert all_totals(household) == expected
    household.close()


def test_a_real_lock_is_recognized_as_busy(
    connection: sqlite3.Connection, tmp_path: Path
) -> None:
    """Check: another writer gives the "busy" error, a missing table does not."""
    other = db.connect(tmp_path / "test.db")
    other.execute("PRAGMA busy_timeout = 0")
    with db.write_transaction(connection):
        with pytest.raises(sqlite3.OperationalError) as locked:
            settings.preview_refunds(other, [])
    with pytest.raises(sqlite3.OperationalError) as missing:
        other.execute("SELECT 1 FROM no_such_table")
    other.close()

    assert db.is_busy_error(locked.value)
    assert not db.is_busy_error(missing.value)


def test_the_switches_are_on_until_they_are_turned_off(connection) -> None:
    """Check: each switch for itself, and no figure is stored with it."""
    switches = (
        (settings.is_offering_same_shop, settings.set_offering_same_shop),
        (settings.are_shortcuts_on, settings.set_shortcuts_on),
    )
    assert all(is_on(connection) for is_on, _turn in switches)
    for is_on, turn in switches:
        turn(connection, False)
        turn(connection, False)
        assert not is_on(connection)
        assert sum(other(connection) for other, _turn in switches) == 1
        turn(connection, True)
        assert is_on(connection)
    # A switch without a stored row counts as on.
    connection.execute("DELETE FROM app_switches")
    assert settings.are_shortcuts_on(connection)


def test_the_starting_day_is_set_changed_and_cleared(connection) -> None:
    """Check: there is none at first, and never two."""
    today = datetime.date(2026, 12, 26)
    assert settings.read_starting_day(connection) is None
    for day in (datetime.date(2026, 1, 1), today):
        settings.set_starting_day(connection, day, today)
        assert settings.read_starting_day(connection) == day
    settings.set_starting_day(connection, None, today)
    assert settings.read_starting_day(connection) is None


def test_a_starting_day_after_today_is_refused(connection) -> None:
    """Check: the stored day stays."""
    today = datetime.date(2026, 12, 26)
    settings.set_starting_day(connection, today, today)
    with pytest.raises(settings.SettingsError, match="later than today"):
        settings.set_starting_day(connection, datetime.date(2026, 12, 27), today)
    assert settings.read_starting_day(connection) == today
