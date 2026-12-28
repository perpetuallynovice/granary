"""Tests for the link picker's search (invented data only)."""

import datetime
import time

import pytest

from finance import (
    db,
    items,
    map_corrections,
    places,
    records,
    refund_links,
    search,
    splits,
)
from finance.linking import LinkTarget, source_target

MAX_SEARCH_SECONDS = 1
SPEED_ROW_COUNT = 10_000
MARCH_14 = datetime.date(2026, 3, 14)


# --- Forms and words -----------------------------------------------------------------


def test_amount_forms() -> None:
    """Check: whole amounts also match without cents; the sign is dropped."""
    assert search.amount_forms(84000) == ["840.00", "840"]
    assert search.amount_forms(-84000) == ["840.00", "840"]
    assert search.amount_forms(84050) == ["840.50"]
    assert search.amount_forms(5) == ["0.05"]


def test_the_eleven_date_forms() -> None:
    """Check: every form of 14 March 2026."""
    assert search.date_forms(MARCH_14) == [
        "2026-03-14",
        "14 mar 2026",
        "mar 14 2026",
        "14 march 2026",
        "march 14 2026",
        "3/14/2026",
        "03/14/2026",
        "14/3/2026",
        "14/03/2026",
        "march 2026",
        "mar 2026",
    ]


@pytest.mark.parametrize(
    "text",
    ["2026-03-14", "14 Mar 2026", "Mar 14 2026", "14 march 2026", "3/14/2026"],
)
def test_dates_meant_by_one_day(text: str) -> None:
    """Check: each written form means exactly 14 March 2026."""
    assert search.dates_meant_by(text) == {MARCH_14}


def test_dates_meant_by_ambiguous_and_whole_month() -> None:
    """Check: 3/4/2026 means two days; a month means every day; a word means none."""
    assert search.dates_meant_by("3/4/2026") == {
        datetime.date(2026, 3, 4),
        datetime.date(2026, 4, 3),
    }
    assert len(search.dates_meant_by("March 2026")) == 31
    assert search.dates_meant_by("van") == set()
    assert search.dates_meant_by("2026-02-30") == set()


def test_query_words() -> None:
    """Check: a leading minus goes from numbers only; case is ignored."""
    assert search.query_words("-840 Van") == ["840", "van"]
    assert search.query_words("  AND  - ") == ["and", "-"]
    assert search.query_words("") == []


# --- Searching ------------------------------------------------------------------


@pytest.fixture
def account(connection) -> int:
    """An invented USD account."""
    return records.add_account(connection, "Test card", "Test Bank", "p1", "USD")


def add(connection, account_id, day, cents, description="TEST ROW") -> int:
    """Helper: one invented row."""
    return records.add_transaction(
        connection, account_id, day, cents, "USD", description
    )


def keys(frame) -> list[str]:
    """Helper: the result keys, best first."""
    return list(frame["result_key"])


def sale_source(connection, account) -> LinkTarget:
    """Helper: an unlinked deposit on 2026-06-07 (a money-in source)."""
    sale = add(connection, account, datetime.date(2026, 6, 7), 690000, "TEST BUYER")
    return source_target(sale, None)


def test_money_in_source_finds_money_out_rows_and_items_only(
    connection, account
) -> None:
    """Check: right direction, never itself, never a row in a transfer."""
    source = sale_source(connection, account)
    out_row = add(connection, account, MARCH_14, -840000, "TEST VAN SHOP")
    add(connection, account, MARCH_14, 5000, "TEST OTHER DEPOSIT")
    item_id = items.add_item(connection, "Van")
    paired_out = add(connection, account, MARCH_14, -700, "TEST PAIRED")
    second = records.add_account(connection, "Other", "Test Bank", "p1", "USD")
    paired_in = add(connection, second, MARCH_14, 700, "TEST PAIRED IN")
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (paired_out, paired_in),
    )

    frame = search.search_link_candidates(connection, source, "")

    assert set(keys(frame)) == {f"row-{out_row}", f"item-{item_id}"}
    assert list(frame.columns) == search.RESULT_COLUMNS


@pytest.mark.parametrize(
    "text",
    ["2026-03-14", "14 Mar 2026", "Mar 14 2026", "3/14/2026", "14/03/2026", "march"],
)
def test_every_date_form_finds_the_row(connection, account, text: str) -> None:
    """Check: the edge-case date forms all find the 14 March row."""
    source = sale_source(connection, account)
    target = add(connection, account, MARCH_14, -840000)
    add(connection, account, datetime.date(2026, 5, 2), -100)

    frame = search.search_link_candidates(connection, source, text)

    assert f"row-{target}" in keys(frame)
    if text != "march":
        assert keys(frame)[0] == f"row-{target}"


def test_amount_searches(connection, account) -> None:
    """Check: 840, 840.00, and -840 find both signs' rows; 840.5 is exact."""
    source = sale_source(connection, account)
    out_840 = add(connection, account, MARCH_14, -84000)
    out_8405 = add(connection, account, MARCH_14, -84050)

    for text in ("840", "840.00", "-840"):
        found = keys(search.search_link_candidates(connection, source, text))
        assert f"row-{out_840}" in found
    found = keys(search.search_link_candidates(connection, source, "840.5"))
    assert f"row-{out_8405}" in found
    assert f"row-{out_840}" not in found

    deposit_source = source_target(add(connection, account, MARCH_14, 84000), None)
    found = keys(search.search_link_candidates(connection, deposit_source, "-840"))
    assert f"row-{out_840}" in found


@pytest.mark.parametrize(
    ("text", "expected"),
    [('"', 0), ("*", 0), ("-", 1), ("AND", 0), ("%", 0), ("'; --", 0), ("a b (", 0)],
)
def test_special_characters_are_plain_text(
    connection, account, text: str, expected: int
) -> None:
    """Check: no error and no wildcards; "-" just matches the dashes in dates."""
    source = sale_source(connection, account)
    add(connection, account, MARCH_14, -840000, "TEST ROW")

    frame = search.search_link_candidates(connection, source, text)

    assert len(frame) == expected


def test_empty_search_ranking(connection, account) -> None:
    """Check: held items, rows on the expected side, sold items, then others."""
    source = sale_source(connection, account)
    before_near = add(connection, account, datetime.date(2026, 6, 1), -100, "NEAR")
    before_far = add(connection, account, datetime.date(2026, 1, 1), -100, "FAR")
    after = add(connection, account, datetime.date(2026, 9, 1), -100, "AFTER")
    held = items.add_item(connection, "Held thing")
    sold = items.add_item(connection, "Sold thing")
    items.set_item_status(connection, sold, "sold")

    frame = search.search_link_candidates(connection, source, "")

    assert keys(frame) == [
        f"item-{held}",
        f"row-{before_near}",
        f"row-{before_far}",
        f"item-{sold}",
        f"row-{after}",
    ]


def test_an_exact_amount_beats_a_longer_amount(connection, account) -> None:
    """Check: 8400 outranks 18400.00 even when the longer one is closer in time."""
    source = sale_source(connection, account)
    longer = add(connection, account, datetime.date(2026, 6, 1), -1840000)
    exact = add(connection, account, datetime.date(2024, 1, 1), -840000)

    assert keys(search.search_link_candidates(connection, source, "8400")) == [
        f"row-{exact}",
        f"row-{longer}",
    ]


def test_split_receipts_give_a_receipt_and_piece_results(connection, account) -> None:
    """Check: one receipt plus one result per piece, matching on piece notes."""
    source = sale_source(connection, account)
    receipt = add(connection, account, MARCH_14, -10000, "TEST HARDWARE")
    first, second = splits.split_transaction(
        connection,
        receipt,
        [
            splits.SplitPiece(-6000, "vehicle", "brake pads"),
            splits.SplitPiece(-4000, "household"),
        ],
    )

    everything = search.search_link_candidates(connection, source, "")
    assert set(keys(everything)) == {
        f"receipt-{receipt}",
        f"piece-{receipt}-{first}",
        f"piece-{receipt}-{second}",
    }
    by_note = search.search_link_candidates(connection, source, "brake")
    assert set(keys(by_note)) == {f"receipt-{receipt}", f"piece-{receipt}-{first}"}
    by_description = search.search_link_candidates(connection, source, "hardware")
    assert len(by_description) == 3
    amount = search.search_link_candidates(connection, source, "60.00")
    assert f"piece-{receipt}-{first}" in keys(amount)
    assert f"receipt-{receipt}" not in keys(amount)


def test_linked_results_name_their_item(connection, account) -> None:
    """Check: a linked row shows its item's name (to be greyed)."""
    source = sale_source(connection, account)
    row = add(connection, account, MARCH_14, -500)
    van = items.add_item(connection, "Van")
    items.link_transaction(connection, row, van, "purchase")

    frame = search.search_link_candidates(connection, source, "")

    linked = frame[frame["kind"] == "row"].iloc[0]
    assert linked["linked_item_name"] == "Van"


def test_same_name_items_show_first_purchase_dates(connection, account) -> None:
    """Check: two couches are told apart by their first purchase date."""
    source = sale_source(connection, account)
    for day in ("2025-01-02", "2026-02-03"):
        couch = items.add_item(connection, "Couch")
        items.link_transaction(
            connection,
            add(connection, account, datetime.date.fromisoformat(day), -500),
            couch,
            "purchase",
        )

    frame = search.search_link_candidates(connection, source, "couch")

    labels = sorted(frame["label"])
    assert "2025-01-02" in labels[0] and "2026-02-03" in labels[1]


def test_results_are_limited(connection, account) -> None:
    """Check: at most RESULT_LIMIT rows."""
    source = sale_source(connection, account)
    with db.write_transaction(connection):
        for number in range(search.RESULT_LIMIT + 20):
            add(connection, account, MARCH_14, -100 - number)

    frame = search.search_link_candidates(connection, source, "")

    assert len(frame) == search.RESULT_LIMIT


# --- Omit link candidates ------------------------------------------------------


def deposit_source(connection, account) -> LinkTarget:
    """Helper: a money-out deposit row as the clicked source."""
    return source_target(
        add(connection, account, MARCH_14, -50000, "TEST DEPOSIT"), None
    )


# --- Flight ticket candidates --------------------------------------------------------


def make_flight(connection) -> int:
    """Helper: store two invented airports and one flight; return its id."""
    connection.execute(
        "INSERT OR IGNORE INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'Airport A', 1, 1), ('BBB', 'Airport B', 2, 2)"
    )
    cursor = connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " travelers)"
        " VALUES ('AAA', 'BBB', 'one_way', '2026-03-14', 'p1+p2')"
    )
    return cursor.lastrowid


def test_flight_search_offers_rows_and_pieces_in_both_directions(
    connection, account
) -> None:
    """Check: a refund is offered too; no items, whole receipts, or transfers."""
    flight_id = make_flight(connection)
    ticket = add(connection, account, MARCH_14, -84000, "TEST AIRLINE")
    refund = add(connection, account, MARCH_14, 20000, "TEST AIRLINE REFUND")
    items.add_item(connection, "Van")
    receipt = add(connection, account, MARCH_14, -9000, "TEST BIG RECEIPT")
    first, _ = splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-4500), splits.SplitPiece(-4500)],
    )
    second = records.add_account(connection, "Other", "Test Bank", "p1", "USD")
    paired_in = add(connection, second, MARCH_14, 700, "TEST PAIRED IN")
    paired_out = add(connection, account, MARCH_14, -700, "TEST PAIRED OUT")
    connection.execute(
        "INSERT INTO transfer_pairs (out_transaction_id, in_transaction_id,"
        " status, made_by, created_at) VALUES (?, ?, 'confirmed', 'user', 'now')",
        (paired_out, paired_in),
    )

    frame = search.search_flight_candidates(connection, flight_id, "")

    offered = set(keys(frame))
    assert {f"row-{ticket}", f"row-{refund}", f"piece-{receipt}-{first}"} <= offered
    assert not any(key.startswith(("item-", "receipt-")) for key in offered)
    assert f"row-{paired_in}" not in offered
    assert f"row-{paired_out}" not in offered
    assert list(frame.columns) == search.RESULT_COLUMNS


def test_flight_search_marks_rows_already_on_a_flight_unavailable(
    connection, account
) -> None:
    """Check: a linked row still comes back, flagged so the picker can grey it."""
    flight_id = make_flight(connection)
    free = add(connection, account, MARCH_14, -50000, "TEST FREE TICKET")
    taken = add(connection, account, MARCH_14, -40000, "TEST TAKEN TICKET")
    other_flight = make_flight(connection)
    connection.execute(
        "INSERT INTO flight_links (flight_id, transaction_id) VALUES (?, ?)",
        (other_flight, taken),
    )

    frame = search.search_flight_candidates(connection, flight_id, "")

    unavailable = dict(zip(keys(frame), frame["unavailable"], strict=True))
    assert unavailable[f"row-{free}"] is False
    assert unavailable[f"row-{taken}"] is True


def test_flight_search_matches_typed_words_and_prefers_nearby_dates(
    connection, account
) -> None:
    """Check: words filter, and the row nearest the departure comes first."""
    flight_id = make_flight(connection)
    far = add(connection, account, datetime.date(2025, 1, 1), -30000, "TEST AIRLINE")
    near = add(connection, account, MARCH_14, -30000, "TEST AIRLINE")
    add(connection, account, MARCH_14, -1200, "TEST GROCERIES")

    assert keys(search.search_flight_candidates(connection, flight_id, "airline")) == [
        f"row-{near}",
        f"row-{far}",
    ]


def test_flight_search_for_an_unknown_flight_is_an_error(connection, account) -> None:
    """Check: a flight that was deleted gives a clear error."""
    with pytest.raises(ValueError):
        search.search_flight_candidates(connection, 999, "")


def test_purchases_for_a_refund_come_nearest_amount_first(connection, account) -> None:
    """Check: rows, pieces and receipts; never money in or a transfer."""
    day = datetime.date(2026, 3, 14)
    far = add(connection, account, day, -90000)
    near = add(connection, account, day, -4100)
    receipt = add(connection, account, day, -6000)
    first, second = splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-3900), splits.SplitPiece(-2100)]
    )
    add(connection, account, day, 4000)
    paid = add(connection, account, day, -4000)
    records.set_override(connection, paid, category="transfer")
    euros = records.add_transaction(connection, account, day, -4000, "EUR", "TEST ROW")
    refund = add(connection, account, datetime.date(2026, 6, 7), 4001)

    found = search.search_purchases_for_refund(connection, (refund, None), "")
    assert keys(found) == [
        f"row-{near}",
        f"piece-{receipt}-{first}",
        f"piece-{receipt}-{second}",
        f"receipt-{receipt}",
        f"row-{far}",
        # Without an exchange rate its amount cannot be compared.
        f"row-{euros}",
    ]
    typed = search.search_purchases_for_refund(connection, (refund, None), "900")
    assert keys(typed) == [f"row-{far}"]
    with pytest.raises(ValueError, match="no such refund"):
        search.search_purchases_for_refund(connection, (999, None), "")


def test_a_piece_of_a_refund_is_not_offered_whole_receipts(connection, account) -> None:
    """Check: a piece cannot be shared again, and its own receipt is left out."""
    day = datetime.date(2026, 3, 14)
    receipt = add(connection, account, day, -6000)
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-3900), splits.SplitPiece(-2100)]
    )
    mixed = add(connection, account, day, 1000)
    back, _rest = splits.split_transaction(
        connection, mixed, [splits.SplitPiece(700), splits.SplitPiece(300)]
    )
    found = search.search_purchases_for_refund(connection, (mixed, back), "")
    assert {key.split("-")[0] for key in keys(found)} == {"piece"}
    assert all(key.startswith(f"piece-{receipt}-") for key in keys(found))


def test_the_resale_window_does_not_offer_linked_refunds(connection, account) -> None:
    """Check: a linked refund is no sale; its free sibling piece can be."""
    day = datetime.date(2026, 3, 14)
    bought = add(connection, account, day, -6000)
    whole = add(connection, account, day, 1000)
    mixed = add(connection, account, day, 1000)
    back, free = splits.split_transaction(
        connection, mixed, [splits.SplitPiece(700), splits.SplitPiece(300)]
    )
    refund_links.link(connection, (whole, None), (bought, None))
    refund_links.link(connection, (mixed, back), (bought, None))
    other = source_target(add(connection, account, day, -900), None)

    found = search.search_link_candidates(connection, other, "")
    assert keys(found) == [f"piece-{mixed}-{free}"]


@pytest.mark.stopwatch
def test_search_speed_10000_rows(connection, account) -> None:
    """Check: one search under a second, the right row in the first 5."""
    source = sale_source(connection, account)
    start = datetime.date(2020, 1, 1)
    with db.write_transaction(connection):
        for number in range(SPEED_ROW_COUNT):
            day = start + datetime.timedelta(days=number % 2000)
            add(connection, account, day, -(100 + number), f"TEST SHOP {number}")
        target = add(connection, account, MARCH_14, -123457, "ZZZ UNIQUE VAN SHOP")

    for text in ("unique van", "1234.57", "14 mar 2026", "2026-03-14"):
        started = time.perf_counter()
        frame = search.search_link_candidates(connection, source, text)
        elapsed = time.perf_counter() - started
        assert elapsed < MAX_SEARCH_SECONDS
        assert f"row-{target}" in keys(frame)[:5]


# --- Searching by place ----------------------------------------------------------


def make_place_with_stay(connection, name: str = "Queenstown") -> int:
    """Helper: an invented place where p1 stays for all of 2026."""
    place_id = places.add_place(connection, name, -45.0, 168.7)
    places.add_stay(
        connection,
        place_id,
        "p1",
        datetime.date(2026, 1, 1),
        datetime.date(2026, 12, 31),
    )
    return place_id


def test_search_texts_include_the_place_name() -> None:
    """Check: row, piece, and receipt text hold the place, lower-cased."""
    row = {
        "description": "TEST SHOP",
        "category": "food",
        "notes": None,
        "account_name": "Test card",
        "amount_cents": -1000,
        "original_amount_cents": -1000,
        "txn_date": "2026-03-14",
        "place_name": "Queenstown",
    }
    assert "queenstown" in search.row_search_text(row)
    assert "queenstown" in search.piece_search_text(row)
    assert "queenstown" in search.receipt_search_text(
        [row, {**row, "place_name": None}]
    )


def test_a_row_with_no_place_still_builds_its_text() -> None:
    """Check: a missing place adds nothing and raises nothing."""
    row = {
        "description": "TEST SHOP",
        "category": "food",
        "notes": None,
        "account_name": "Test card",
        "amount_cents": -1000,
        "original_amount_cents": -1000,
        "txn_date": "2026-03-14",
        "place_name": None,
    }
    assert "test shop" in search.row_search_text(row)
    assert "test shop" in search.receipt_search_text([row])


def test_a_place_name_finds_the_rows_at_that_place(connection, account) -> None:
    """Check: typing a place finds its rows, not rows elsewhere."""
    source = sale_source(connection, account)
    make_place_with_stay(connection)
    here = add(connection, account, datetime.date(2026, 3, 14), -1000, "TEST ONE")
    elsewhere = add(connection, account, datetime.date(2027, 3, 14), -1000, "TEST TWO")

    found = keys(search.search_link_candidates(connection, source, "queenstown"))

    assert found == [f"row-{here}"]
    assert f"row-{elsewhere}" not in found


def test_search_finds_a_row_through_a_place_correction(connection, account) -> None:
    """Check: a corrected place is searchable, and the stay's place no longer is."""
    source = sale_source(connection, account)
    make_place_with_stay(connection)
    wellington = places.add_place(connection, "Wellington", -41.3, 174.8)
    row = add(connection, account, datetime.date(2026, 3, 14), -1000, "TEST ONE")
    map_corrections.set_place(connection, row, None, wellington)

    assert keys(search.search_link_candidates(connection, source, "wellington")) == [
        f"row-{row}"
    ]
    assert keys(search.search_link_candidates(connection, source, "queenstown")) == []


def test_search_finds_pieces_and_receipts_by_place(connection, account) -> None:
    """Check: a place finds the receipt and each of its pieces."""
    source = sale_source(connection, account)
    make_place_with_stay(connection)
    receipt = add(connection, account, datetime.date(2026, 3, 14), -10000, "TEST SHOP")
    first, second = splits.split_transaction(
        connection,
        receipt,
        [splits.SplitPiece(-6000, "vehicle"), splits.SplitPiece(-4000, "household")],
    )

    found = set(keys(search.search_link_candidates(connection, source, "queenstown")))

    assert found == {
        f"receipt-{receipt}",
        f"piece-{receipt}-{first}",
        f"piece-{receipt}-{second}",
    }


# --- The same shop first ---------------------------------------------------------

SHOP_DAY = datetime.date(2026, 3, 14)
REFUND_DAY = datetime.date(2026, 6, 7)


def test_the_same_shop_comes_before_a_nearer_amount(connection, account) -> None:
    """Check: a far amount at the shop beats the exact one elsewhere."""
    exact_elsewhere = add(connection, account, SHOP_DAY, -4000, "OTHER PLACE")
    far = add(connection, account, SHOP_DAY, -90000, "EXAMPLE SHOES")
    near = add(connection, account, SHOP_DAY, -5000, "EXAMPLE SHOES")
    refund = add(connection, account, REFUND_DAY, 4000, "EXAMPLE SHOES")

    found = search.search_purchases_for_refund(connection, (refund, None), "")

    assert keys(found) == [f"row-{near}", f"row-{far}", f"row-{exact_elsewhere}"]


def test_a_typed_amount_still_comes_first(connection, account) -> None:
    """Check: what was typed outranks the shop."""
    elsewhere = add(connection, account, SHOP_DAY, -90000, "OTHER PLACE")
    add(connection, account, SHOP_DAY, -900000, "EXAMPLE SHOES")
    refund = add(connection, account, REFUND_DAY, 4000, "EXAMPLE SHOES")

    found = search.search_purchases_for_refund(connection, (refund, None), "900")

    assert keys(found)[0] == f"row-{elsewhere}"


def test_a_text_without_a_shop_matches_nothing(connection, account) -> None:
    """Check: two rows that name no shop are not "the same shop"."""
    near = add(connection, account, SHOP_DAY, -4100, "OTHER PLACE")
    add(connection, account, SHOP_DAY, -90000, "1234")
    refund = add(connection, account, REFUND_DAY, 4000, "5678")

    found = search.search_purchases_for_refund(connection, (refund, None), "")

    assert keys(found)[0] == f"row-{near}"


def test_the_shops_pieces_and_receipt_come_first(connection, account) -> None:
    """Check: a broken-up receipt of the shop, and its pieces, lead the list."""
    elsewhere = add(connection, account, SHOP_DAY, -4000, "OTHER PLACE")
    receipt = add(connection, account, SHOP_DAY, -60000, "EXAMPLE SHOES")
    splits.split_transaction(
        connection, receipt, [splits.SplitPiece(-39000), splits.SplitPiece(-21000)]
    )
    refund = add(connection, account, REFUND_DAY, 4000, "EXAMPLE SHOES")

    found = keys(search.search_purchases_for_refund(connection, (refund, None), ""))

    assert found[-1] == f"row-{elsewhere}"
    assert len(found) == 4


def test_the_shop_is_ranked_before_the_list_is_cut(connection, account) -> None:
    """Check: more than the limit of nearer amounts does not push the shop out."""
    for _number in range(search.RESULT_LIMIT + 1):
        add(connection, account, SHOP_DAY, -4000, "OTHER PLACE")
    shop = records.add_transaction(
        connection, account, SHOP_DAY, -90000, "EUR", "EXAMPLE SHOES"
    )
    refund = add(connection, account, REFUND_DAY, 4000, "EXAMPLE SHOES")

    found = search.search_purchases_for_refund(connection, (refund, None), "")

    assert keys(found)[0] == f"row-{shop}"
    assert len(found) == search.RESULT_LIMIT
