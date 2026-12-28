"""Tests for refund links: a refund that cancels its purchase.

All data is invented.
"""

import datetime
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from conftest import (
    capital_one_card_file,
    effective_row,
    insert_claude_suggestion,
    insert_cross_source_pair,
    insert_remembered,
    raw_insert_piece,
    raw_refund_link,
    seed_test_categories,
    store_rates,
)
from household import IDS, start_people
from sample_totals import AS_OF, FIRST_MONTH, LAST_DAY, all_totals
from stored_marks import store_mark
from test_settings import add_rows_the_settings_decide

from finance import (
    categories,
    category_changes,
    category_jobs,
    db,
    duplicates,
    extra_categories,
    flights,
    items,
    linking,
    manual_entries,
    map_corrections,
    places,
    queries,
    records,
    refund_links,
    refund_suggestions,
    rules,
    sample_data,
    sample_redesign,
    splits,
    transfers,
    uploads,
)
from finance.queries import Filters
from finance.refund_links import RefundLinkError


def people_totals(connection: sqlite3.Connection) -> dict:
    """Helper: what each person earned and paid, overall and in each month."""
    filters = Filters(FIRST_MONTH, LAST_DAY)
    overall = {}
    for row in queries.get_person_totals(connection, filters).to_dict("records"):
        person = row.pop("person")
        overall[person] = row

    by_month: dict[str, dict[str, int]] = {}
    found = queries.get_who_paid(connection, filters)
    for month in found.months:
        by_month[month] = {person: found.cents[person][month] for person in IDS}
    return {"overall": overall, "paid_by_month": by_month}


def household_totals(connection: sqlite3.Connection) -> dict:
    """Helper: every month, category and person, to compare before and after."""
    return {"filtered": all_totals(connection), "people": people_totals(connection)}


@pytest.fixture(scope="module")
def household_template(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole sample household, both layers, plus refund and monthly rows."""
    household = db.connect(tmp_path_factory.mktemp("refunds") / "sample.db")
    db.create_schema(household)
    sample_data.create_sample_household(household, IDS)
    sample_redesign.add_redesign_layer(household, AS_OF)
    add_rows_the_settings_decide(household)
    return household


def by_month_and_category(connection: sqlite3.Connection) -> dict[tuple, int]:
    """Helper: each month's spending per category, and its income, in dollar cents."""
    everyone = all_totals(connection)["everyone"]
    figures = {}
    for month, spent_by in everyone["categories"].items():
        for category, cents in spent_by.items():
            figures[(month, category)] = cents
    for month, (_spent, earned, _left_out) in everyone["months"].items():
        figures[(month, "income")] = earned
    return figures


# What the invented links of `sample_redesign.REFUND_EXAMPLES` move, worked out by hand.
# Each refund's own category is "uncategorized": there it lowered spending, so without
# it that line goes up. The euro refund is 89.90 EUR at 1.0814, its own day's rate.
EURO_REFUND_IN_DOLLARS = 9722
EXPECTED_CHANGES = {
    ("2025-12", "Other shopping"): -18000,
    ("2026-10", "Other shopping"): -4000 - 4000,
    ("2026-10", "Groceries"): -2000,
    ("2026-10", "Fun"): -1333,
    ("2026-10", "uncategorized"): 18000 + 4000,
    ("2026-11", "Other shopping"): -EURO_REFUND_IN_DOLLARS,
    ("2026-11", "uncategorized"): 4000 + EURO_REFUND_IN_DOLLARS + 3333,
}


def test_links_change_only_the_months_the_spec_says(
    household_template: sqlite3.Connection, connection: sqlite3.Connection
) -> None:
    """Check: every month's totals stay, except where a linked purchase or refund is.

    The sample household gets its invented refunds. Its months with links are held
    against the same months without them. Every difference must be one that is listed
    here by hand: down where the purchase is, up where the refund came in.
    """
    household_template.backup(connection)
    before_examples = household_totals(connection)
    link_ids = sample_redesign.add_refund_examples(connection, AS_OF)
    assert len(link_ids) == 6
    linked = by_month_and_category(connection)
    linked_overall = saving_all_time(connection)
    for link_id in link_ids:
        # Unlinking one part of the shared refund already removed the other part.
        if connection.execute(
            "SELECT 1 FROM refund_links WHERE refund_link_id = ?", (link_id,)
        ).fetchone():
            refund_links.unlink(connection, link_id)
    unlinked = by_month_and_category(connection)

    changes = {
        key: linked.get(key, 0) - unlinked.get(key, 0)
        for key in set(linked) | set(unlinked)
        if linked.get(key, 0) != unlinked.get(key, 0)
    }
    assert changes == EXPECTED_CHANGES
    assert saving_all_time(connection) == linked_overall
    # And the examples themselves were added to the household everybody else tests.
    assert household_totals(connection) != before_examples


# --- The view: what a linked refund takes, and what stays its own ----------------

MARCH = datetime.date(2025, 3, 12)
APRIL = datetime.date(2025, 4, 2)
NOVEMBER = datetime.date(2026, 11, 5)

# What a refund takes from its purchase.
INHERITED_COLUMNS = (
    "category",
    "category_group",
    "extra_categories",
    "extras_source",
    "paid_by",
    "funded_by",
    "for_whom",
    "place_id",
    "place_name",
    "place_source",
    "omit_from_map",
    "flight_id",
    "item_id",
    "item_role",
    "item_name",
)
# What linking changes besides those columns.
LINK_COLUMNS = {
    "money_in_kind": "refund",
    "category_source": "refund",
    "needs_review": 0,
    "rule_id": None,
    "rule_pattern": None,
    "review_reason": None,
    "counts_on": "2025-03-12",
    "purchase_txn_date": "2025-03-12",
}


def view_row(
    connection: sqlite3.Connection, transaction_id: int, split_id: int | None = None
) -> dict:
    """Helper: one row of the view, with every column as SQLite gives it."""
    row = connection.execute(
        "SELECT * FROM v_effective_transactions"
        " WHERE transaction_id = ? AND split_id IS ?",
        (transaction_id, split_id),
    ).fetchall()
    assert len(row) == 1
    return dict(row[0])


@pytest.fixture
def cards(make_typed_account: Callable[..., int]) -> dict[str, int]:
    """Four accounts in dollars: a card for each person, and p1's checking and p2's."""
    return {
        "p1": make_typed_account("K Card", "p1", "credit_card"),
        "p2": make_typed_account("L Card", "p2", "credit_card"),
        "checking": make_typed_account("Checking", "p1", "checking"),
        "euro": make_typed_account("Euro Card", "p2", "credit_card", "EUR"),
    }


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    category: str | None = None,
    text: str = "EXAMPLE SHOES",
    currency: str = "USD",
) -> int:
    """Helper: add one row, with a category set by hand if one is given."""
    transaction_id = records.add_transaction(
        connection, account_id, when, cents, currency, text
    )
    if category is not None:
        records.set_override(connection, transaction_id, category=category)
    return transaction_id


def make_rich_purchase(connection: sqlite3.Connection, account_id: int) -> int:
    """Helper: a purchase where everything a refund can take has a value."""
    purchase = add_row(connection, account_id, MARCH, -12000, "shopping")
    records.set_override(connection, purchase, for_whom="personal", paid_by="p2")
    records.save_correction(connection, purchase, None, "funded_by", "p1")
    extra_categories.save_categories(
        connection, purchase, None, "shopping", ["gifts"], keep_primary=True
    )
    place = places.add_place(connection, "Alpha", 1.0, 1.0)
    map_corrections.set_place(connection, purchase, None, place)
    map_corrections.set_no_location(connection, purchase, None)
    items.link_transaction(
        connection, purchase, items.add_item(connection, "Van"), items.PURCHASE
    )
    flights.save_airport(connection, "AAA", "Airport A", 10.0, 20.0)
    flights.save_airport(connection, "BBB", "Airport B", -30.0, 150.0)
    flight = flights.add_flight(connection, "AAA", "BBB", flights.ONE_WAY, MARCH)
    flights.link_ticket(connection, flight, purchase)
    return purchase


def test_a_linked_refund_takes_what_its_purchase_has(connection, cards) -> None:
    """Check: every column of the list comes from the purchase."""
    purchase = make_rich_purchase(connection, cards["p2"])
    refund = add_row(connection, cards["p1"], NOVEMBER, 4000, "misc")
    raw_refund_link(connection, (refund, None), (purchase, None))

    bought, returned = view_row(connection, purchase), view_row(connection, refund)
    for column in INHERITED_COLUMNS:
        assert bought[column] is not None, column
        assert returned[column] == bought[column], column
    assert {name: returned[name] for name in LINK_COLUMNS} == LINK_COLUMNS
    assert returned["refund_link_on_hold"] == 0


def test_everything_else_stays_the_refunds_own(connection, cards) -> None:
    """Check: date, amount, currency, account, owner and note do not change."""
    purchase = make_rich_purchase(connection, cards["p2"])
    refund = add_row(connection, cards["p1"], NOVEMBER, 4000)
    records.set_override(connection, refund, notes="my note")
    insert_claude_suggestion(connection, refund, "dining")
    before = view_row(connection, refund)
    purchase_before = view_row(connection, purchase)
    raw_refund_link(connection, (refund, None), (purchase, None))

    after = view_row(connection, refund)
    changed = {*INHERITED_COLUMNS, *LINK_COLUMNS, "refund_link_id"}
    assert {k: v for k, v in after.items() if k not in changed} == {
        k: v for k, v in before.items() if k not in changed
    }
    assert after["txn_date"] == "2026-11-05"
    # The purchase only learns that it has a refund.
    purchase_after = view_row(connection, purchase)
    assert purchase_after.pop("refund_count") == 1
    assert purchase_after.pop("latest_refund_date") == "2026-11-05"
    del purchase_before["refund_count"], purchase_before["latest_refund_date"]
    assert purchase_after == purchase_before


def test_empty_values_are_taken_too(connection, cards) -> None:
    """Check: a purchase without a note on who funded it clears the refund's own."""
    purchase = add_row(connection, cards["p1"], MARCH, -5000)
    refund = add_row(connection, cards["p2"], APRIL, 5000, "misc")
    records.set_override(connection, refund, for_whom="personal")
    records.save_correction(connection, refund, None, "funded_by", "p2")
    raw_refund_link(connection, (refund, None), (purchase, None))

    returned = view_row(connection, refund)
    assert returned["funded_by"] is None
    assert returned["category"] == "uncategorized"
    assert returned["paid_by"] == "p1"
    # The purchase waits on Review; the refund is not a second thing to do there.
    assert view_row(connection, purchase)["needs_review"] == 1
    assert returned["needs_review"] == 0


@pytest.mark.parametrize("side", ["refund", "purchase"])
@pytest.mark.parametrize("way", ["hand", "rule"])
def test_a_transfer_category_puts_the_link_on_hold(
    connection, cards, side, way
) -> None:
    """Check: both rows count as if not linked, until it changes back."""
    purchase = add_row(connection, cards["p1"], MARCH, -5000, text="SHOP BOUGHT")
    refund = add_row(connection, cards["p1"], APRIL, 5000, text="SHOP RETURNED")
    raw_refund_link(connection, (refund, None), (purchase, None))
    changed = refund if side == "refund" else purchase
    if way == "hand":
        records.set_override(connection, changed, category="transfer")
    else:
        text = "SHOP RETURNED" if side == "refund" else "SHOP BOUGHT"
        rule_id = rules.add_rule(connection, text, "transfer")

    held = view_row(connection, refund)
    assert (held["refund_link_on_hold"], held["counts_on"]) == (1, "2025-04-02")
    assert held["purchase_txn_date"] == "2025-03-12"
    assert held["category"] == ("transfer" if side == "refund" else "uncategorized")
    bought = view_row(connection, purchase)
    assert (bought["refund_count"], bought["latest_refund_date"]) == (0, None)

    if way == "hand":
        records.remove_override(connection, changed)
    else:
        rules.delete_rule(connection, rule_id)
    working = view_row(connection, refund)
    assert (working["refund_link_on_hold"], working["counts_on"]) == (0, "2025-03-12")


def test_a_refund_can_follow_one_piece(connection, cards) -> None:
    """Check: a refund of one piece takes that piece's category, not the other's."""
    receipt = add_row(connection, cards["p1"], MARCH, -10000)
    first, second = splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-6000, "groceries"), splits.SplitPiece(-4000, "household")],
    )
    refund = add_row(connection, cards["p1"], APRIL, 1000)
    raw_refund_link(connection, (refund, None), (receipt, second))

    assert view_row(connection, refund)["category"] == "household"
    assert view_row(connection, receipt, first)["refund_count"] == 0
    assert view_row(connection, receipt, second)["refund_count"] == 1


def test_several_refunds_do_not_double_the_purchase(connection, cards) -> None:
    """Check: a purchase with two refunds is still one row, and says 2."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    for when in (NOVEMBER, APRIL):
        refund = add_row(connection, cards["p1"], when, 4000)
        raw_refund_link(connection, (refund, None), (purchase, None))

    rows = queries.get_effective_transactions(connection)
    assert len(rows) == 3
    bought = effective_row(connection, purchase)
    assert (bought["refund_count"], bought["latest_refund_date"]) == (2, "2026-11-05")


# --- Link and unlink -------------------------------------------------------------


def view_dump(connection: sqlite3.Connection) -> list[dict]:
    """Helper: the whole view. Two equal dumps mean that every figure is equal.

    The mark "was split before" is left out: it stays after a break-up was undone.
    """
    rows = queries.get_effective_transactions(connection)
    for row in rows:
        del row["has_split_history"]
    return rows


def saving_all_time(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: income minus spending over all time, for each currency."""
    totals: dict[str, int] = {}
    for row in queries.get_effective_transactions(connection):
        if queries.counts_as_income(row) or queries.counts_as_spending(row):
            currency = row["currency"]
            totals[currency] = totals.get(currency, 0) + row["amount_cents"]
    return totals


def spent_by_category(
    connection: sqlite3.Connection, year: int, month: int
) -> dict[str, int]:
    """Helper: one month's spending per category, in dollar cents."""
    first = datetime.date(year, month, 1)
    last = (first + datetime.timedelta(days=31)).replace(day=1)
    filters = Filters(first, last - datetime.timedelta(days=1))
    frame = queries.get_spending_by_category(connection, filters)
    return dict(zip(frame["category"], frame["spent_cents"], strict=True))


def test_a_refund_moves_to_its_purchase_and_back(connection, cards) -> None:
    """Check: March goes down, November no longer holds it."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["p1"], NOVEMBER, 4000, "misc")
    before, saved = view_dump(connection), saving_all_time(connection)

    link_id = refund_links.link(connection, (refund, None), (purchase, None))
    assert spent_by_category(connection, 2025, 3) == {"shopping": 8000}
    assert spent_by_category(connection, 2026, 11) == {}
    assert saving_all_time(connection) == saved

    refund_links.unlink(connection, link_id)
    assert view_dump(connection) == before
    assert spent_by_category(connection, 2026, 11) == {"misc": -4000}


def test_both_rows_name_each_other(connection, cards) -> None:
    """Check: what the linked window reads, from either side."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000)
    later = add_row(connection, cards["p2"], NOVEMBER, 4000)
    earlier = add_row(connection, cards["p1"], APRIL, 3000)
    for refund in (later, earlier):
        refund_links.link(connection, (refund, None), (purchase, None))

    refunds = refund_links.list_links_of(connection, (purchase, None))
    assert [(one.row, one.txn_date, one.amount_cents) for one in refunds] == [
        ((earlier, None), "2025-04-02", 3000),
        ((later, None), "2026-11-05", 4000),
    ]
    assert [one.is_on_hold for one in refunds] == [False, False]
    (bought,) = refund_links.list_links_of(connection, (later, None))
    assert (bought.row, bought.amount_cents) == ((purchase, None), -12000)
    assert bought.account_name == "K Card"
    assert refund_links.list_links_of(connection, (999, None)) == []


def test_the_refund_follows_its_purchases_edits(connection, cards) -> None:
    """Check: a new category or payer of the purchase moves the refund."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["p1"], APRIL, 4000, "misc")
    refund_links.link(connection, (refund, None), (purchase, None))

    records.save_correction(connection, purchase, None, "category", "gifts")
    records.save_correction(connection, purchase, None, "paid_by", "p2")
    returned = view_row(connection, refund)
    assert (returned["category"], returned["paid_by"]) == ("gifts", "p2")

    # A rename and a merge reach it as well, because it reads its purchase.
    category_changes.rename_category(connection, "gifts", "Presents")
    assert view_row(connection, refund)["category"] == "Presents"
    category_changes.merge_categories(connection, "Presents", "household")
    assert view_row(connection, refund)["category"] == "household"
    # The purchase's date, typed by hand, takes the refund along.
    manual_entries.edit_manual_row(connection, purchase, "txn_date", "2025-02-28")
    assert view_row(connection, refund)["counts_on"] == "2025-02-28"


def test_money_that_was_income_becomes_a_refund(connection, cards) -> None:
    """Check: that unlinking makes it income again."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["checking"], APRIL, 4000)
    assert view_row(connection, refund)["money_in_kind"] == "income"

    link_id = refund_links.link(connection, (refund, None), (purchase, None))
    assert view_row(connection, refund)["money_in_kind"] == "refund"
    assert queries.get_income_by_source(connection, Filters.for_year(2025)).empty
    refund_links.unlink(connection, link_id)
    assert view_row(connection, refund)["money_in_kind"] == "income"


def test_links_that_make_no_sense_are_refused(connection, cards) -> None:
    """Check: each with its own message, and nothing is stored."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000)
    other = add_row(connection, cards["p1"], MARCH, -500)
    refund = add_row(connection, cards["p1"], APRIL, 4000)
    refund_links.link(connection, (refund, None), (purchase, None))
    second = add_row(connection, cards["p1"], APRIL, 700)
    dump = list(connection.iterdump())

    for money_in, money_out, message in (
        # Two windows were open: the second Link comes too late.
        (refund, other, refund_links.ALREADY_LINKED_MESSAGE),
        (second, second, refund_links.SAME_ROW_MESSAGE),
        (other, purchase, refund_links.NOT_MONEY_IN_MESSAGE),
        (second, refund, refund_links.NOT_MONEY_OUT_MESSAGE),
        (999, purchase, refund_links.GONE_MESSAGE),
        (second, 999, refund_links.GONE_MESSAGE),
    ):
        with pytest.raises(RefundLinkError) as refusal:
            refund_links.link(connection, (money_in, None), (money_out, None))
        assert str(refusal.value) == message
    with pytest.raises(RefundLinkError, match="no longer exists"):
        refund_links.unlink(connection, 999)
    assert list(connection.iterdump()) == dump


def test_a_link_survives_the_same_file_loaded_again(connection, make_account) -> None:
    """Check: the edge case, a repeated load keeps links and "No purchase"."""
    card = make_account("capital_one_card")
    bank_file = capital_one_card_file(
        [
            ("2025-03-12", "EXAMPLE SHOES", "120.00", ""),
            ("2025-04-02", "EXAMPLE SHOES", "", "40.00"),
            ("2025-04-03", "CASHBACK", "", "1.11"),
        ]
    )
    uploads.load_upload(connection, card, "card.csv", bank_file)
    rows = queries.get_effective_transactions(connection)
    purchase, refund, cashback = (row["transaction_id"] for row in rows)
    refund_links.link(connection, (refund, None), (purchase, None))
    refund_links.mark_no_purchase(connection, (cashback, None))
    before = view_dump(connection)

    uploads.load_upload(connection, card, "card.csv", bank_file)
    # What a start of the app and a sync do as well.
    db.create_schema(connection)
    transfers.detect_transfers(connection)
    category_jobs.run_jobs(connection)

    assert view_dump(connection) == before
    assert view_row(connection, cashback)["has_no_purchase"] == 1


# --- What changes, before linking -------------------------------------------------


def shown(preview: refund_links.LinkPreview) -> list[tuple]:
    """Helper: a preview's changes as short tuples."""
    return [
        (one.month, one.category, one.kind, one.change_cents, one.currency)
        for one in preview.changes
    ]


def test_the_window_lists_each_month_and_category(connection, cards) -> None:
    """Check: that a preview stores nothing."""
    store_rates(
        connection, {("2025-03-12", "USD"): 1_080_000, ("2026-11-05", "USD"): 1_095_000}
    )
    purchase = add_row(
        connection, cards["euro"], MARCH, -12000, "shopping", currency="EUR"
    )
    refund = add_row(connection, cards["euro"], NOVEMBER, 4000, "misc", currency="EUR")
    before = list(connection.iterdump())

    preview = refund_links.preview_link(
        connection, (refund, None), (purchase, None), today=NOVEMBER
    )
    assert shown(preview) == [
        ("2025-03", "shopping", "spending", -4380, "USD"),
        ("2026-11", "misc", "spending", 4380, "USD"),
    ]
    assert preview.earlier_years == (2025,)
    assert (preview.left_before_cents, preview.purchase_currency) == (12000, "EUR")
    assert (preview.more_than_left_cents, preview.has_no_rate) == (0, False)
    assert list(connection.iterdump()) == before

    # The charts then change by exactly that.
    march = spent_by_category(connection, 2025, 3)["shopping"]
    november = spent_by_category(connection, 2026, 11)["misc"]
    refund_links.link(connection, (refund, None), (purchase, None))
    assert spent_by_category(connection, 2025, 3) == {"shopping": march - 4380}
    assert november + 4380 == 0
    assert spent_by_category(connection, 2026, 11) == {}


def test_in_one_month_only_the_category_changes(connection, cards) -> None:
    """Check: the edge case, no earlier year is named."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["p1"], datetime.date(2025, 3, 20), 4000, "misc")
    pair = ((refund, None), (purchase, None))
    preview = refund_links.preview_link(connection, *pair, today=MARCH)
    assert shown(preview) == [
        ("2025-03", "misc", "spending", 4000, "USD"),
        ("2025-03", "shopping", "spending", -4000, "USD"),
    ]
    assert preview.earlier_years == ()
    # A year later the same link changes a closed year, although both are in it.
    preview = refund_links.preview_link(connection, *pair, today=NOVEMBER)
    assert preview.earlier_years == (2025,)

    # The same category as well: nothing changes at all.
    records.set_override(connection, refund, category="shopping")
    preview = refund_links.preview_link(connection, (refund, None), (purchase, None))
    assert preview.changes == ()


def preview_in_march(
    connection: sqlite3.Connection, card: int, purchase: int
) -> refund_links.LinkPreview:
    """Helper: a refund in the month and category of its purchase, not yet linked."""
    refund = add_row(connection, card, datetime.date(2025, 3, 20), 4000, "shopping")
    return refund_links.preview_link(connection, (refund, None), (purchase, None))


def test_a_link_that_changes_no_figure_says_so(connection, cards) -> None:
    """Check: same month, category, person and everything else."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    preview = preview_in_march(connection, cards["p1"], purchase)
    assert (preview.changes, preview.people) == ((), ())
    assert preview.changes_no_figure


def test_a_refund_that_moves_to_another_person(connection, cards) -> None:
    """Check: although no month and no category changes."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    preview = preview_in_march(connection, cards["p2"], purchase)
    assert preview.changes == ()
    assert preview.people == (
        refund_links.PersonChange("paid_by", "p2", "p1"),
        refund_links.PersonChange("funded_by", "p2", "p1"),
    )
    assert not preview.changes_no_figure

    # What the window says is what the People page then does.
    before = people_totals(connection)["overall"]
    refund = connection.execute("SELECT MAX(transaction_id) FROM transactions")
    refund_links.link(connection, (refund.fetchone()[0], None), (purchase, None))
    after = people_totals(connection)["overall"]
    assert after["p1"]["spent_cents"] == before["p1"]["spent_cents"] - 4000
    assert after["p2"]["spent_cents"] == before["p2"]["spent_cents"] + 4000


def test_only_one_of_the_two_people_can_change(connection, cards) -> None:
    """Check: "funded by" falls back on "paid by" like on the People page."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    # The payer funded it alone: nothing new, although the column now holds something.
    records.save_correction(connection, purchase, None, "funded_by", "p1")
    assert preview_in_march(connection, cards["p1"], purchase).people == ()

    records.save_correction(connection, purchase, None, "funded_by", "p2")
    assert preview_in_march(connection, cards["p1"], purchase).people == (
        refund_links.PersonChange("funded_by", "p1", "p2"),
    )
    assert preview_in_march(connection, cards["p2"], purchase).people == (
        refund_links.PersonChange("paid_by", "p2", "p1"),
    )


def test_a_shared_refund_names_the_other_person(connection, cards) -> None:
    """Check: for a whole receipt, whose pieces all have its people."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p2"], APRIL, 3333, "misc")
    preview = refund_links.preview_link(connection, (refund, None), (receipt, None))
    assert [(one.person_before, one.person_after) for one in preview.people] == [
        ("p2", "p1"),
        ("p2", "p1"),
    ]


@pytest.mark.parametrize("change", ["place", "omit", "item", "extra", "personal"])
def test_a_figure_without_a_month_line_is_still_a_figure(
    connection, cards, change
) -> None:
    """Check: "no figure" would be untrue for the Map, items and People."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    if change == "place":
        place = places.add_place(connection, "Alpha", 1.0, 1.0)
        map_corrections.set_place(connection, purchase, None, place)
    elif change == "omit":
        map_corrections.set_no_location(connection, purchase, None)
    elif change == "item":
        van = items.add_item(connection, "Van")
        items.link_transaction(connection, purchase, van, items.PURCHASE)
    elif change == "extra":
        extra_categories.save_categories(
            connection, purchase, None, "shopping", ["gifts"], keep_primary=True
        )
    else:
        store_mark(connection, purchase, None, "personal")
    preview = preview_in_march(connection, cards["p1"], purchase)
    assert (preview.changes, preview.people) == ((), ())
    assert not preview.changes_no_figure


def test_link_is_refused_when_the_person_changed_meanwhile(connection, cards) -> None:
    """Check: the window said Kira, and the purchase is Lennox's by now."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    old = preview_in_march(connection, cards["p1"], purchase).fingerprint
    refund = connection.execute(
        "SELECT MAX(transaction_id) FROM transactions"
    ).fetchone()[0]
    records.save_correction(connection, purchase, None, "paid_by", "p2")
    with pytest.raises(RefundLinkError, match="changed meanwhile"):
        refund_links.link_as_shown(connection, (refund, None), (purchase, None), old)


def test_income_that_goes_down_is_listed(connection, cards) -> None:
    """Check: money that counted as income says so."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["checking"], NOVEMBER, 4000)
    preview = refund_links.preview_link(connection, (refund, None), (purchase, None))
    assert shown(preview) == [
        ("2025-03", "shopping", "spending", -4000, "USD"),
        ("2026-11", "uncategorized", "income", -4000, "USD"),
    ]


def test_a_refund_without_a_rate_is_listed_in_its_own_currency(
    connection, cards
) -> None:
    """Check: the first table's "no exchange rate" line."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["euro"], NOVEMBER, 4000, "misc", currency="EUR")
    preview = refund_links.preview_link(connection, (refund, None), (purchase, None))
    assert shown(preview) == [
        ("2025-03", "shopping", "spending", -4000, "EUR"),
        ("2026-11", "misc", "spending", 4000, "EUR"),
    ]
    assert preview.has_no_rate
    assert (preview.refund_cents, preview.more_than_left_cents) == (None, 0)

    # It counts as "no rate" in the purchase's month, and changes no dollar figure.
    refund_links.link(connection, (refund, None), (purchase, None))
    monthly = queries.get_monthly_figures(connection, Filters.for_year(2025))
    assert list(monthly["rows_left_out"])[2] == 1
    assert monthly["spent_cents"][2] == 12000
    left = refund_suggestions.money_left(connection, (purchase, None))
    assert left.left_cents is None


# --- One purchase, several refunds ---------------------------------------------------


@pytest.fixture
def euro_clothes(connection, cards) -> int:
    """The table's purchase: 100.00 EUR on 12 March 2025, at 1.08 dollars."""
    store_rates(
        connection, {("2025-03-12", "USD"): 1_080_000, ("2025-04-02", "USD"): 1_100_000}
    )
    return add_row(connection, cards["euro"], MARCH, -10000, "shopping", currency="EUR")


def test_two_refunds_and_a_third_that_is_too_big(
    connection, cards, euro_clothes
) -> None:
    """Check: lines 1 and 2: 70.00 is left, then 20.00, then 5.00 too much."""
    purchase = (euro_clothes, None)
    expected = [(3000, 10000, 0), (5000, 7000, 0), (2500, 2000, 500)]
    for cents, left_before, too_much in expected:
        refund = add_row(connection, cards["euro"], APRIL, cents, currency="EUR")
        preview = refund_links.preview_link(connection, (refund, None), purchase)
        assert preview.left_before_cents == left_before
        assert preview.more_than_left_cents == too_much
        refund_links.link(connection, (refund, None), purchase)

    left = refund_suggestions.money_left(connection, purchase)
    assert left == refund_suggestions.MoneyLeft(-500, "EUR", False)
    # One more: nothing is left, so all of it is too much (not all of it plus 5.00).
    refund = add_row(connection, cards["euro"], APRIL, 100, currency="EUR")
    preview = refund_links.preview_link(connection, (refund, None), purchase)
    assert preview.more_than_left_cents == 100


def test_the_rates_difference_stays_in_the_category(
    connection, cards, euro_clothes
) -> None:
    """Check: line 3, 108.00 out and 110.00 back leave 2.00 gained in Clothes."""
    refund = add_row(connection, cards["euro"], APRIL, 10000, currency="EUR")
    refund_links.link(connection, (refund, None), (euro_clothes, None))
    assert spent_by_category(connection, 2025, 3) == {"shopping": -200}


def test_a_dollar_refund_of_a_euro_purchase(connection, cards, euro_clothes) -> None:
    """Check: line 4, 47.30 USD is about 43.00 EUR on its own day."""
    refund = add_row(connection, cards["p1"], APRIL, 4730)
    preview = refund_links.preview_link(
        connection, (refund, None), (euro_clothes, None)
    )
    assert (preview.refund_cents, preview.left_is_approximate) == (4300, True)
    refund_links.link(connection, (refund, None), (euro_clothes, None))
    left = refund_suggestions.money_left(connection, (euro_clothes, None))
    assert left == refund_suggestions.MoneyLeft(5700, "EUR", True)


# --- A refund shared over a broken-up receipt ---------------------------------------


def make_receipt(
    connection: sqlite3.Connection,
    account_id: int,
    *parts: tuple[int, str],
    currency: str = "USD",
) -> tuple[int, list[int]]:
    """Helper: a broken-up purchase; gives its id and its pieces' ids."""
    total = sum(cents for cents, _ in parts)
    receipt = add_row(connection, account_id, MARCH, total, currency=currency)
    pieces = [splits.SplitPiece(cents, category) for cents, category in parts]
    return receipt, splits.split_transaction(connection, receipt, pieces)


def test_a_refund_is_shared_over_the_receipt(connection, cards) -> None:
    """Check: 33.33 over 60.00 and 40.00 is 20.00 and 13.33."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 3333, "misc")
    insert_remembered(connection, refund, "gifts")
    before = view_dump(connection)

    preview = refund_links.preview_link(connection, (refund, None), (receipt, None))
    assert shown(preview) == [
        ("2025-03", "groceries", "spending", -2000, "USD"),
        ("2025-03", "household", "spending", -1333, "USD"),
        ("2025-04", "misc", "spending", 3333, "USD"),
    ]
    assert view_dump(connection) == before

    first, _second = refund_links.link_to_receipt(connection, (refund, None), receipt)
    assert spent_by_category(connection, 2025, 3) == {
        "groceries": 4000,
        "household": 2667,
    }
    assert splits.find_split_mismatches(connection) == []
    left = refund_suggestions.money_left(connection, (receipt, None))
    assert left.left_cents == 6667

    # Unlinking one part unlinks them all: the refund is one whole row again.
    refund_links.unlink(connection, first)
    assert view_dump(connection) == before


def parts_of(connection: sqlite3.Connection, refund: int) -> dict[str, int]:
    """Helper: how much of a refund lowers each category."""
    return {
        row["category"]: row["amount_cents"] for row in pieces_of(connection, refund)
    }


def receipt_with_household_refunded(
    connection: sqlite3.Connection, card: int, back: int, currency: str = "USD"
) -> int:
    """Helper: 60.00 and 40.00, of which some of the 40.00 came back already."""
    receipt, pieces = make_receipt(
        connection,
        card,
        (-6000, "groceries"),
        (-4000, "household"),
        currency=currency,
    )
    earlier = add_row(connection, card, APRIL, back, currency=currency)
    refund_links.link(connection, (earlier, None), (receipt, pieces[1]))
    return receipt


@pytest.mark.parametrize(
    ("back_already", "refund_cents", "left_before", "too_much", "expected"),
    [
        # Household came back in full: all of it goes to groceries.
        (4000, 5000, 6000, 0, {"groceries": 5000}),
        (4000, 6000, 6000, 0, {"groceries": 6000}),
        # Bigger than the 60.00 that is left: the extra goes 6 to 4.
        (4000, 7000, 6000, 1000, {"groceries": 6600, "household": 400}),
        # An extra of one cent goes to one piece.
        (4000, 6001, 6000, 1, {"groceries": 6001}),
        # 60.00 and 10.00 are left. 33.33 is shared 6 to 1: 28.57 and 4.76.
        (3000, 3333, 7000, 0, {"groceries": 2857, "household": 476}),
        # Too much came back for household: that takes nothing from groceries.
        (4500, 6000, 6000, 0, {"groceries": 6000}),
        (4500, 6100, 6000, 100, {"groceries": 6060, "household": 40}),
    ],
)
def test_a_refund_is_shared_by_what_is_left(
    connection, cards, back_already, refund_cents, left_before, too_much, expected
) -> None:
    """Check: also in the warning and after unlinking."""
    receipt = receipt_with_household_refunded(connection, cards["p1"], back_already)
    refund = add_row(connection, cards["p1"], APRIL, refund_cents)
    pair = ((refund, None), (receipt, None))
    before = view_dump(connection)

    preview = refund_links.preview_link(connection, *pair)
    assert preview.left_before_cents == left_before
    assert preview.more_than_left_cents == too_much
    refund_links.link_as_shown(connection, *pair, preview.fingerprint)
    assert parts_of(connection, refund) == expected
    assert sum(expected.values()) == refund_cents

    link_id = pieces_of(connection, refund)[0]["refund_link_id"]
    refund_links.unlink(connection, link_id)
    assert view_dump(connection) == before


def test_when_nothing_is_left_the_sizes_decide(connection, cards) -> None:
    """Check: a second refund of a receipt that came back in full, after a warning."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    first = add_row(connection, cards["p1"], APRIL, 10000)
    refund_links.link_to_receipt(connection, (first, None), receipt)
    refund = add_row(connection, cards["p1"], APRIL, 1001)
    preview = refund_links.preview_link(connection, (refund, None), (receipt, None))
    assert (preview.left_before_cents, preview.more_than_left_cents) == (0, 1001)
    refund_links.link_to_receipt(connection, (refund, None), receipt)
    assert parts_of(connection, refund) == {"groceries": 601, "household": 400}


def test_a_dollar_refund_is_shared_by_the_euros_that_are_left(
    connection, cards
) -> None:
    """Check: converted to compare, but the refund's own cents are what is shared."""
    receipt = receipt_with_household_refunded(connection, cards["euro"], 4000, "EUR")
    store_rates(connection, {("2025-04-02", "USD"): 1_100_000})
    # 55.00 USD is 50.00 EUR: it fits in the 60.00 EUR of groceries.
    fits = add_row(connection, cards["p1"], APRIL, 5500)
    refund_links.link_to_receipt(connection, (fits, None), receipt)
    assert parts_of(connection, fits) == {"groceries": 5500}

    # 22.00 USD is 20.00 EUR, and 10.00 EUR is left. The other 10.00 goes 6 to 4, so
    # groceries gets 16.00 of the 20.00 EUR, and that part of the dollars.
    too_big = add_row(connection, cards["p1"], APRIL, 2200)
    pair = ((too_big, None), (receipt, None))
    preview = refund_links.preview_link(connection, *pair)
    assert (preview.more_than_left_cents, preview.left_is_approximate) == (1000, True)
    refund_links.link_purchase(connection, *pair)
    assert parts_of(connection, too_big) == {"groceries": 1760, "household": 440}


def test_without_a_rate_the_sharing_still_adds_up(connection, cards) -> None:
    """Check: what is left counts when it is known, else the sizes."""
    receipt = receipt_with_household_refunded(connection, cards["p1"], 4000)
    no_rate = add_row(connection, cards["euro"], APRIL, 1001, currency="EUR")
    refund_links.link_to_receipt(connection, (no_rate, None), receipt)
    assert parts_of(connection, no_rate) == {"groceries": 1001}

    # Now nobody can say what is left of groceries.
    refund = add_row(connection, cards["p1"], APRIL, 1001)
    preview = refund_links.preview_link(connection, (refund, None), (receipt, None))
    assert (preview.left_before_cents, preview.more_than_left_cents) == (None, 0)
    refund_links.link_to_receipt(connection, (refund, None), receipt)
    assert parts_of(connection, refund) == {"groceries": 601, "household": 400}


def test_a_one_cent_refund_goes_to_one_piece(connection, cards) -> None:
    """Check: a share of nothing makes no piece, so the refund stays whole."""
    receipt, pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 1)
    (link_id,) = refund_links.link_to_receipt(connection, (refund, None), receipt)
    assert view_row(connection, refund)["category"] == "groceries"
    assert view_row(connection, receipt, pieces[0])["refund_count"] == 1
    refund_links.unlink(connection, link_id)
    assert view_row(connection, refund)["refund_link_id"] is None


def test_a_transfer_piece_gets_no_share(connection, cards) -> None:
    """Check: a piece that is a transfer is not part of the purchase."""
    receipt, _pieces = make_receipt(
        connection,
        cards["p1"],
        (-6000, "groceries"),
        (-3000, "household"),
        (-1000, "transfer"),
    )
    refund = add_row(connection, cards["p1"], APRIL, 900)
    refund_links.link_to_receipt(connection, (refund, None), receipt)
    shared = [
        (row["category"], row["amount_cents"])
        for row in queries.get_effective_transactions(connection)
        if row["transaction_id"] == refund
    ]
    assert shared == [("groceries", 600), ("household", 300)]


def test_a_failure_half_way_stores_nothing(connection, cards) -> None:
    """Check: all or nothing: the second link fails, so nothing stays."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 3333)
    connection.execute(
        "CREATE TRIGGER second_link_fails BEFORE INSERT ON refund_links"
        " WHEN (SELECT COUNT(*) FROM refund_links) = 1"
        " BEGIN SELECT RAISE(ABORT, 'invented failure'); END"
    )
    before = list(connection.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="invented failure"):
        refund_links.link_to_receipt(connection, (refund, None), receipt)
    assert list(connection.iterdump()) == before


def test_a_flight_and_an_answer_come_back_after_sharing(connection, cards) -> None:
    """Check: the refund's own flight link outlives being shared."""
    flights.save_airport(connection, "AAA", "Airport A", 10.0, 20.0)
    flights.save_airport(connection, "BBB", "Airport B", -30.0, 150.0)
    flight = flights.add_flight(connection, "AAA", "BBB", flights.ONE_WAY, MARCH)
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 3333)
    flights.link_ticket(connection, flight, refund)
    before = view_dump(connection)

    first, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)
    refund_links.unlink(connection, first)
    assert view_dump(connection) == before


def test_a_piece_added_by_hand_keeps_the_refund_broken_up(connection, cards) -> None:
    """Check: unlinking a shared refund never throws away a line typed by hand."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 1000)
    first, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)
    parts = [row["split_id"] for row in pieces_of(connection, refund)]
    splits.split_transaction(
        connection,
        refund,
        [
            splits.SplitPiece(600, replaces_split_id=parts[0]),
            splits.SplitPiece(300, replaces_split_id=parts[1]),
            splits.SplitPiece(100, "gifts", notes="a present"),
        ],
    )
    # The answer says so, and the page passes it on.
    assert refund_links.unlink(connection, first) is False
    rows = pieces_of(connection, refund)
    assert [row["amount_cents"] for row in rows] == [600, 300, 100]
    assert [row["refund_link_id"] for row in rows] == [None] * 3
    assert rows[2]["notes"] == "a present"


def pieces_of(connection: sqlite3.Connection, transaction_id: int) -> list[dict]:
    """Helper: the view's rows of one transaction."""
    rows = queries.get_effective_transactions(connection)
    return [row for row in rows if row["transaction_id"] == transaction_id]


def test_a_piece_of_a_refund_cannot_be_shared(connection, cards) -> None:
    """Check: a broken-up refund is linked piece by piece."""
    receipt, pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 1000)
    first, _ = splits.split_transaction(
        connection, refund, [splits.SplitPiece(700), splits.SplitPiece(300)]
    )
    with pytest.raises(RefundLinkError, match="Choose which piece"):
        refund_links.link_purchase(connection, (refund, first), (receipt, None))
    with pytest.raises(RefundLinkError, match="Link one of its pieces"):
        refund_links.link(connection, (refund, None), (receipt, pieces[0]))
    refund_links.link_purchase(connection, (refund, first), (receipt, pieces[1]))
    assert view_row(connection, refund, first)["category"] == "household"


# --- A broken-up receipt, step by step ------------------------------------------------


@pytest.fixture
def linked_pair(connection, cards) -> dict[str, int]:
    """A purchase of 120.00 and its linked refund of 40.00."""
    purchase = add_row(connection, cards["p1"], MARCH, -12000, "shopping")
    refund = add_row(connection, cards["p2"], APRIL, 4000, "misc")
    link_id = refund_links.link(connection, (refund, None), (purchase, None))
    return {"purchase": purchase, "refund": refund, "link": link_id}


@pytest.mark.parametrize("side", ["refund", "purchase"])
def test_a_linked_row_cannot_be_broken_up(connection, linked_pair, side) -> None:
    """Check: line 1, in Python and straight against the trigger."""
    row_id = linked_pair[side]
    whole = 4000 if side == "refund" else -12000
    pieces = [splits.SplitPiece(whole // 2), splits.SplitPiece(whole // 2)]
    with pytest.raises(splits.SplitError, match="Unlink it before breaking it up"):
        splits.split_transaction(connection, row_id, pieces)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be broken up"):
        raw_insert_piece(connection, row_id, 1, whole)


def test_a_hidden_row_cannot_be_linked_or_hidden_again(connection, cards) -> None:
    """Check: line 3, through the functions and the triggers."""
    csv_id, synced = insert_cross_source_pair(
        connection, cards["p1"], 4000, "2025-04-02", "2025-04-03"
    )
    mark = connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at) VALUES (?, ?, 'now', 'waiting', 'now')",
        (synced, csv_id),
    ).lastrowid
    purchase = add_row(connection, cards["p1"], MARCH, -12000)
    with pytest.raises(RefundLinkError, match="hidden as a possible duplicate"):
        refund_links.link(connection, (synced, None), (purchase, None))
    with pytest.raises(sqlite3.IntegrityError, match="possible duplicate"):
        raw_refund_link(connection, (synced, None), (purchase, None))

    # Its twin that counts can be linked, and so can the row once it is no duplicate.
    refund_links.link(connection, (csv_id, None), (purchase, None))
    duplicates.keep_both(connection, mark)
    refund_links.link(connection, (synced, None), (purchase, None))
    with pytest.raises(ValueError, match="linked to a refund or its purchase"):
        duplicates.undo_choice(connection, mark)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be hidden"):
        connection.execute("UPDATE possible_duplicates SET status = 'waiting'")


def test_a_paired_row_cannot_be_linked(connection, cards) -> None:
    """Check: line 4, "Undo the transfer first"."""
    out = add_row(connection, cards["checking"], MARCH, -5000, text="TO CARD")
    back = add_row(connection, cards["p1"], MARCH, 5000, text="FROM CHECKING")
    transfers.detect_transfers(connection)
    purchase = add_row(connection, cards["p1"], MARCH, -5000)
    refund = add_row(connection, cards["p1"], APRIL, 5001)
    for pair in ((back, purchase), (refund, out)):
        with pytest.raises(RefundLinkError, match="Undo the transfer first"):
            refund_links.link(connection, (pair[0], None), (pair[1], None))
        with pytest.raises(sqlite3.IntegrityError, match="in a transfer"):
            raw_refund_link(connection, (pair[0], None), (pair[1], None))


def test_a_linked_row_is_never_paired(connection, cards) -> None:
    """Check: line 4, by the app and by hand, also while the link is on hold."""
    purchase = add_row(connection, cards["p1"], MARCH, -5000)
    refund = add_row(connection, cards["checking"], MARCH, 5000)
    refund_links.link(connection, (refund, None), (purchase, None))
    rules.add_rule(connection, "EXAMPLE SHOES", "transfer")
    assert view_row(connection, refund)["refund_link_on_hold"] == 1

    assert transfers.detect_transfers(connection).pairs_added == 0
    pair = transfers.CandidatePair(purchase, refund)
    with pytest.raises(transfers.TransferError, match="Unlink it first"):
        transfers.choose_pair(connection, pair)
    with pytest.raises(sqlite3.IntegrityError, match="cannot be a transfer"):
        connection.execute(
            "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
            " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
            (purchase, refund),
        )


def test_a_transfer_category_cannot_be_linked(connection, cards) -> None:
    """Check: line 5, whether by hand or by a rule."""
    purchase = add_row(connection, cards["p1"], MARCH, -5000)
    refund = add_row(connection, cards["p1"], APRIL, 5000, "transfer")
    with pytest.raises(RefundLinkError, match="category transfer"):
        refund_links.link(connection, (refund, None), (purchase, None))


def test_a_resale_and_a_refund_exclude_each_other(
    connection, cards, linked_pair
) -> None:
    """Check: lines 6 and 7, both ways, and a refunded purchase can still be sold."""
    van = items.add_item(connection, "Van")
    sold = add_row(connection, cards["p1"], APRIL, 9000)
    items.link_transaction(connection, sold, van, items.SALE)
    purchase, refund = linked_pair["purchase"], linked_pair["refund"]
    with pytest.raises(RefundLinkError, match="Unlink it from the item first"):
        refund_links.link(connection, (sold, None), (purchase, None))
    with pytest.raises(sqlite3.IntegrityError, match="cannot have a purchase"):
        raw_refund_link(connection, (sold, None), (purchase, None))

    with pytest.raises(items.ItemError, match="cannot be a sale"):
        items.link_transaction(connection, refund, van, items.SALE)
    plan = linking.plan_link(
        connection,
        linking.source_target(refund, None),
        linking.LinkTarget(linking.KIND_ITEM, item_id=van),
    )
    assert (plan.kind, plan.message[:14]) == ("refused", "This refund is")
    with pytest.raises(sqlite3.IntegrityError, match="cannot be linked to an item"):
        connection.execute(
            "INSERT INTO item_links (transaction_id, item_id, role)"
            " VALUES (?, ?, 'sale')",
            (refund, van),
        )

    items.link_transaction(connection, purchase, van, items.PURCHASE)
    assert view_row(connection, refund)["item_name"] == "Van"
    # The refund is only in the item through its purchase, so it cannot leave alone.
    with pytest.raises(items.ItemError, match="follows its purchase"):
        items.unlink_transaction(connection, refund)


def test_a_link_can_only_be_added_or_removed(connection, linked_pair) -> None:
    """Check: the last triggers of the data model."""
    for statement, message in (
        ("UPDATE refund_links SET created_at = 'x'", "cannot be changed"),
        (
            "INSERT INTO refunds_without_purchase VALUES"
            " ((SELECT purchase_transaction_id FROM refund_links), NULL, 'now')",
            "Only money coming in",
        ),
    ):
        with pytest.raises(sqlite3.IntegrityError, match=message):
            connection.execute(statement)


def test_a_category_on_hold_can_be_changed_back(connection, cards) -> None:
    """Check: on hold the refund's own category can be edited."""
    purchase = add_row(connection, cards["p1"], MARCH, -5000, "shopping")
    refund = add_row(connection, cards["p1"], APRIL, 5000)
    refund_links.link(connection, (refund, None), (purchase, None))
    rules.add_rule(connection, "EXAMPLE SHOES", "transfer")
    assert view_row(connection, refund)["category"] == "transfer"
    records.save_correction(connection, refund, None, "category", "misc")
    assert view_row(connection, refund)["category"] == "shopping"
    assert categories.is_listed(connection, "shopping")


# --- What the reviewer found ---


def test_shop_memory_that_ran_meanwhile_is_not_lost(connection, cards) -> None:
    """Check: a sync's jobs run while the refund is in parts, then unlink."""
    known = add_row(connection, cards["p1"], MARCH, -500, "gifts", "MEMORY SHOP")
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 3333, None, "MEMORY SHOP")
    category_jobs.run_jobs(connection)
    assert view_row(connection, refund)["category_source"] == "remembered"
    before = view_dump(connection)

    first, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)
    category_jobs.run_jobs(connection)
    refund_links.unlink(connection, first)
    assert view_dump(connection) == before

    # When the shop has no clear answer any more, there is nothing to bring back.
    first, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)
    records.save_correction(connection, known, None, "category", "misc")
    add_row(connection, cards["p1"], MARCH, -500, "gifts", "MEMORY SHOP")
    category_jobs.run_jobs(connection)
    refund_links.unlink(connection, first)
    assert view_row(connection, refund)["category"] == "uncategorized"


def test_notes_on_the_parts_survive_unlinking(connection, cards) -> None:
    """Check: a note is the refund's own, wherever it was typed."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 3333)
    records.save_correction(connection, refund, None, "notes", "by post")
    first, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)
    parts = [row["split_id"] for row in pieces_of(connection, refund)]
    for part in parts:
        records.save_correction(connection, refund, part, "notes", "too small")
    refund_links.unlink(connection, first)
    assert view_row(connection, refund)["notes"] == "by post; too small"


def test_the_break_up_window_cannot_change_what_a_part_inherits(
    connection, cards
) -> None:
    """Check: in the Break Up window; amounts and notes stay free."""
    receipt, _pieces = make_receipt(
        connection, cards["p1"], (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, cards["p1"], APRIL, 1000)
    refund_links.link_to_receipt(connection, (refund, None), receipt)
    first, second = (row["split_id"] for row in pieces_of(connection, refund))
    kept = splits.SplitPiece(400, replaces_split_id=second)
    for changed in ({"category": "gifts"}, {"for_whom": "personal"}):
        piece = splits.SplitPiece(600, replaces_split_id=first, **changed)
        with pytest.raises(splits.SplitError, match="follows its purchase"):
            splits.split_transaction(connection, refund, [piece, kept])
    pieces = [
        splits.SplitPiece(500, notes="a note", replaces_split_id=first),
        splits.SplitPiece(500, replaces_split_id=second),
    ]
    splits.split_transaction(connection, refund, pieces)
    assert [row["amount_cents"] for row in pieces_of(connection, refund)] == [500, 500]


def test_link_is_refused_when_the_lines_are_old(connection, cards) -> None:
    """Check: the purchase is broken up between the window and Link."""
    purchase = add_row(connection, cards["p1"], MARCH, -10000, "shopping")
    refund = add_row(connection, cards["p1"], APRIL, 4000)
    pair = ((refund, None), (purchase, None))
    old = refund_links.preview_link(connection, *pair).fingerprint
    splits.split_transaction(
        connection,
        purchase,
        [splits.SplitPiece(-6000, "groceries"), splits.SplitPiece(-4000, "misc")],
    )
    before = list(connection.iterdump())
    with pytest.raises(RefundLinkError, match="changed meanwhile"):
        refund_links.link_as_shown(connection, *pair, old)
    assert list(connection.iterdump()) == before
    # Rows that only a sync added do not matter: the link changes its own rows.
    new = refund_links.preview_link(connection, *pair).fingerprint
    add_row(connection, cards["p1"], MARCH, -777)
    refund_links.link_as_shown(connection, *pair, new)
    assert len(pieces_of(connection, refund)) == 2


def test_link_as_shown_gives_what_undo_needs(connection, cards) -> None:
    """Check: the id takes back a plain link, and one that was shared."""
    whole = add_row(connection, cards["p1"], MARCH, -10000, "shopping")
    receipt = add_row(connection, cards["p1"], MARCH, -9000, "shopping")
    pieces = [splits.SplitPiece(-6000, "groceries"), splits.SplitPiece(-3000, "misc")]
    splits.split_transaction(connection, receipt, pieces)
    refund = add_row(connection, cards["p1"], APRIL, 3333)

    def rows() -> list[dict]:
        """Helper: every row of the view, without the one mark that stays.

        The app keeps the history of every break-up for ever, also of one that was
        undone. `has_split_history` says there is one; no figure uses it.
        """
        found = connection.execute("SELECT * FROM v_effective_transactions")
        return [{**dict(row), "has_split_history": None} for row in found]

    before = rows()
    for purchase, links in ((whole, 1), (receipt, 2)):
        pair = ((refund, None), (purchase, None))
        shown = refund_links.preview_link(connection, *pair).fingerprint
        link_id = refund_links.link_as_shown(connection, *pair, shown)
        stored = connection.execute("SELECT refund_link_id FROM refund_links")
        ids = [row[0] for row in stored]
        assert link_id in ids and len(ids) == links
        refund_links.unlink(connection, link_id)
        assert rows() == before


def test_link_is_refused_when_another_refund_came_first(connection, cards) -> None:
    """Check: two windows are open and nothing is left after the first Link."""
    purchase = add_row(connection, cards["p1"], MARCH, -10000, "shopping")
    pairs = [
        ((add_row(connection, cards["p1"], APRIL, 10000), None), (purchase, None))
        for _ in range(2)
    ]
    codes = [refund_links.preview_link(connection, *p).fingerprint for p in pairs]
    refund_links.link_as_shown(connection, *pairs[0], codes[0])
    with pytest.raises(RefundLinkError, match="changed meanwhile"):
        refund_links.link_as_shown(connection, *pairs[1], codes[1])
    # After seeing the warning it can still be linked.
    seen = refund_links.preview_link(connection, *pairs[1])
    assert seen.more_than_left_cents == 10000
    refund_links.link_as_shown(connection, *pairs[1], seen.fingerprint)


def test_a_save_between_the_check_and_the_link_is_noticed(
    tmp_path, monkeypatch
) -> None:
    """Check: another connection saves in the instant between the two steps."""
    path = tmp_path / "two.db"
    first = db.connect(path)
    db.create_schema(first)
    start_people(first)
    seed_test_categories(first)
    card = records.add_account(
        first, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    pair = (
        (add_row(first, card, APRIL, 500), None),
        (add_row(first, card, MARCH, -500, "misc"), None),
    )
    real_preview = refund_links.preview_link
    code = real_preview(first, *pair).fingerprint

    def preview_then_other_save(*arguments: object) -> object:
        """Helper: preview, and let a second connection save a row right after it."""
        shown_now = real_preview(*arguments)
        second = db.connect(path)
        add_row(second, card, MARCH, -100)
        second.close()
        return shown_now

    monkeypatch.setattr(refund_links, "preview_link", preview_then_other_save)
    with pytest.raises(RefundLinkError, match="changed meanwhile"):
        refund_links.link_as_shown(first, *pair, code)
    assert first.execute("SELECT COUNT(*) FROM refund_links").fetchone()[0] == 0
    first.close()


def test_editing_the_parts_keeps_the_remembered_category(connection, cards) -> None:
    """Check: share, jobs run, amounts of the parts change, then unlink."""
    bank = cards["checking"]
    connection.execute("INSERT INTO refund_categories VALUES ('gifts')")
    add_row(connection, bank, MARCH, -500, "gifts", "MEMORY SHOP")
    receipt, _pieces = make_receipt(
        connection, bank, (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, bank, APRIL, 3333, None, "MEMORY SHOP")
    category_jobs.run_jobs(connection)
    before = view_dump(connection)
    link_id, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)

    # Unlinked, the refund is what it was: no income, also before the next jobs run.
    assert read_with_and_without_links(connection).was_income == {}
    category_jobs.run_jobs(connection)
    first, second = (row["split_id"] for row in pieces_of(connection, refund))
    pieces = [
        splits.SplitPiece(3000, replaces_split_id=first),
        splits.SplitPiece(333, replaces_split_id=second),
    ]
    splits.split_transaction(connection, refund, pieces)
    refund_links.unlink(connection, link_id)
    assert view_dump(connection) == before


@dataclass(frozen=True)
class Reading:
    """The figures with links, and as if nothing were linked.

    Attributes:
        linked: How many refunds (rows or pieces) have a link that works.
        on_hold: How many have a link that does nothing.
        with_links: `{(month, currency): (income cents, spending cents)}`.
        without_links: The same, after every refund was unlinked.
        was_income: `{currency: cents}` of linked money that counted as income.
    """

    linked: int
    on_hold: int
    with_links: dict[tuple[str, str], tuple[int, int]]
    without_links: dict[tuple[str, str], tuple[int, int]]
    was_income: dict[str, int]

    @property
    def is_good(self) -> bool:
        """True when nothing was lost or counted twice."""
        return overall(self.with_links) == overall(self.without_links)


def month_totals(rows: list[dict]) -> dict[tuple[str, str], tuple[int, int]]:
    """Helper: income and spending per month and currency. A refund lowers spending."""
    totals: dict[tuple[str, str], tuple[int, int]] = {}
    for row in rows:
        key = (row["counts_on"][:7], row["currency"])
        income, spending = totals.get(key, (0, 0))
        if queries.counts_as_income(row):
            income += row["amount_cents"]
        elif queries.counts_as_spending(row):
            # Money out is stored as a negative amount, so the sign is turned round.
            spending -= row["amount_cents"]
        totals[key] = (income, spending)
    return totals


def overall(totals: dict[tuple[str, str], tuple[int, int]]) -> dict[str, int]:
    """Helper: income minus spending over all months, per currency."""
    found: dict[str, int] = {}
    for (_month, currency), (income, spending) in totals.items():
        found[currency] = found.get(currency, 0) + income - spending
    return found


def read_with_and_without_links(connection: sqlite3.Connection) -> Reading:
    """Helper: read the figures, unlink every refund in a copy, and read again."""
    copy = db.connect(":memory:")
    connection.backup(copy)
    rows = view_rows(copy)
    # Unlinked the way the button does it: that joins a refund shared over a receipt
    # again. One Unlink can remove several links, so each round asks what is left.
    next_link = "SELECT refund_link_id FROM refund_links LIMIT 1"
    while (found := copy.execute(next_link).fetchone()) is not None:
        refund_links.unlink(copy, found["refund_link_id"])
    before = view_rows(copy)
    copy.close()

    links = [row for row in rows if row["refund_link_id"] is not None]
    working = [row for row in links if not row["refund_link_on_hold"]]
    unlinked = {(row["transaction_id"], row["split_id"]): row for row in before}
    was_income: dict[str, int] = {}
    for row in working:
        whole = unlinked.get((row["transaction_id"], None))
        same_row = unlinked.get((row["transaction_id"], row["split_id"])) or whole
        if queries.counts_as_income(same_row):
            earned = was_income.get(row["currency"], 0) + row["amount_cents"]
            was_income[row["currency"]] = earned
    return Reading(
        linked=len(working),
        on_hold=len(links) - len(working),
        with_links=month_totals(rows),
        without_links=month_totals(before),
        was_income=was_income,
    )


def view_rows(connection: sqlite3.Connection) -> list[dict]:
    """Helper: every row that every report reads."""
    rows = connection.execute("SELECT * FROM v_effective_transactions")
    return [dict(row) for row in rows]


def test_links_move_money_between_months_and_lose_none(connection, cards) -> None:
    """Check: every month with and without links, worked out by hand.

    One refund came back to the card, one to the checking account (there it was income),
    and a rule makes the third a transfer afterwards, so its link is on hold.
    """
    purchase = add_row(connection, cards["p1"], MARCH, -12000)
    for account, cents, text in (
        ("p1", 4000, "REFUND"),
        ("checking", 1000, "REFUND"),
        ("p1", 500, "SECRET MOVE"),
    ):
        refund = records.add_transaction(
            connection, cards[account], APRIL, cents, "USD", text
        )
        refund_links.link(connection, (refund, None), (purchase, None))
    rules.add_rule(connection, "SECRET MOVE", "transfer")
    add_row(connection, cards["p1"], APRIL, 333)

    reading = read_with_and_without_links(connection)

    march, april = MARCH.isoformat()[:7], APRIL.isoformat()[:7]
    assert (reading.linked, reading.on_hold) == (2, 1)
    assert reading.with_links == {
        (march, "USD"): (0, 7000),
        (april, "USD"): (0, -333),
    }
    assert reading.without_links == {
        (march, "USD"): (0, 12000),
        (april, "USD"): (1000, -4333),
    }
    assert reading.was_income == {"USD": 1000}
    assert reading.is_good
    # Unlinking happened in the copy only.
    assert connection.execute("SELECT COUNT(*) FROM refund_links").fetchone()[0] == 3


def shared_with_one_part_on_hold(
    connection: sqlite3.Connection, bank: int
) -> tuple[int, int, int]:
    """Helper: 33.33 shared as 20.00 and 13.33, the second piece now a transfer.

    Returns the refund, its second part, and the first link.
    """
    receipt, pieces = make_receipt(
        connection, bank, (-6000, "groceries"), (-4000, "household")
    )
    refund = add_row(connection, bank, APRIL, 3333)
    link_id, _ = refund_links.link_to_receipt(connection, (refund, None), receipt)
    records.save_correction(connection, receipt, pieces[1], "category", "transfer")
    return refund, pieces_of(connection, refund)[1]["split_id"], link_id


def test_only_working_parts_count(connection, cards) -> None:
    """Check: the part on hold is income with and without links, so it is not named."""
    shared_with_one_part_on_hold(connection, cards["checking"])
    reading = read_with_and_without_links(connection)
    assert (reading.linked, reading.on_hold) == (1, 1)
    assert reading.was_income == {"USD": 2000}
    assert reading.is_good


def test_a_part_changed_by_hand_keeps_the_refund_apart(connection, cards) -> None:
    """Check: a category given to a part on hold survives, and no money is lost."""
    refund, part, link_id = shared_with_one_part_on_hold(connection, cards["checking"])
    insert_remembered(connection, refund, "misc")
    (link,) = refund_links.list_links_of(connection, (refund, part))
    assert (link.made_by_sharing, link.stays_apart) == (True, False)

    records.save_correction(connection, refund, part, "category", "transfer")
    (link,) = refund_links.list_links_of(connection, (refund, part))
    assert link.stays_apart
    assert read_with_and_without_links(connection).is_good

    refund_links.unlink(connection, link_id)
    first, second = (
        view_row(connection, refund, row["split_id"])
        for row in pieces_of(connection, refund)
    )
    assert (second["category"], second["amount_cents"]) == ("transfer", 1333)
    # The other part has what shop memory said about the whole row.
    assert (first["category"], first["category_source"]) == ("misc", "remembered")
    assert connection.execute("SELECT COUNT(*) FROM refund_links").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["extras", "flight"])
def test_anything_put_on_a_part_keeps_the_refund_apart(
    connection, cards, change
) -> None:
    """Check: every kind of thing a piece can hold is still there after unlinking."""
    refund, part, link_id = shared_with_one_part_on_hold(connection, cards["checking"])
    if change == "extras":
        connection.execute(
            "UPDATE transaction_splits SET extras_by_hand = 1 WHERE split_id = ?",
            (part,),
        )
    elif change == "flight":
        flights.save_airport(connection, "AAA", "Airport A", 10.0, 20.0)
        flights.save_airport(connection, "BBB", "Airport B", -30.0, 150.0)
        flight = flights.add_flight(connection, "AAA", "BBB", flights.ONE_WAY, MARCH)
        connection.execute(
            "INSERT INTO flight_links (flight_id, transaction_id, split_id)"
            " VALUES (?, ?, ?)",
            (flight, refund, part),
        )
    refund_links.unlink(connection, link_id)
    assert part in [row["split_id"] for row in pieces_of(connection, refund)]


def test_parts_that_stay_apart_keep_claudes_category(connection, cards) -> None:
    """Check: the parts are not uncategorized income after unlinking."""
    refund, part, link_id = shared_with_one_part_on_hold(connection, cards["checking"])
    insert_claude_suggestion(connection, refund, "misc")
    connection.execute(
        "UPDATE category_suggestions SET how_decided = 'By the name.'"
        " WHERE source = 'claude'"
    )
    category = view_row(connection, refund, part)["category"]
    assert category == "uncategorized"
    connection.execute(
        "UPDATE transaction_splits SET for_whom = 'personal' WHERE split_id = ?",
        (part,),
    )
    refund_links.unlink(connection, link_id)
    for row in pieces_of(connection, refund):
        shown_row = view_row(connection, refund, row["split_id"])
        assert (shown_row["category"], shown_row["category_source"]) == (
            "misc",
            "claude",
        )
        # Its second text goes along.
        assert shown_row["claude_how_decided"] == "By the name."
