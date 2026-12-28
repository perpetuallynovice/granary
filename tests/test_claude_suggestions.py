"""Tests for `finance/claude_suggestions.py` (invented data only).

The module is the logic behind the MCP server: row ids, the waiting list,
context for one row, the category list, and saving Claude's suggestion. The
view's treatment of the stored suggestion is tested in `test_claude_view.py`.
"""

import dataclasses
import datetime
import sqlite3

import pytest
from conftest import (
    CARD_ONE_WORD,
    CARD_ONE_WORD_OTHER_TOWN,
    effective_row,
    insert_claude_suggestion,
    insert_remembered,
)

from finance import (
    categories,
    claude_suggestions,
    places,
    records,
    rules,
    splits,
    transfers,
)
from finance.claude_suggestions import (
    CategoryEntry,
    ClaudeSuggestionError,
    ContextRow,
    RowContext,
    SavedSuggestion,
    WaitingPage,
    WaitingRow,
    format_row_id,
    parse_row_id,
)
from finance.splits import SplitPiece

# --- Row ids ---------------------------------------------------------------------


def test_row_ids_round_trip() -> None:
    """A whole row is `123`, a piece is `123-45`, and both read back."""
    assert format_row_id(123, None) == "123"
    assert format_row_id(123, 45) == "123-45"
    assert parse_row_id("123") == (123, None)
    assert parse_row_id("123-45") == (123, 45)
    assert parse_row_id(format_row_id(7, 9)) == (7, 9)


@pytest.mark.parametrize(
    "bad_text", ["x", "1-2-3", "-4", "", " 12", "12-", "12 ", "1.5", "٣", "1--2"]
)
def test_malformed_row_ids_are_refused(bad_text: str) -> None:
    """Anything but digits and at most one dash is refused, with a clear message."""
    with pytest.raises(ClaudeSuggestionError, match="is not a row id from the list"):
        parse_row_id(bad_text)


@pytest.mark.parametrize(
    "dataclass_type, field",
    [
        (WaitingRow, "row_id"),
        (ContextRow, "category"),
        (RowContext, "same_day"),
        (WaitingPage, "page"),
        (CategoryEntry, "name"),
        (SavedSuggestion, "settled"),
    ],
)
def test_every_reply_dataclass_is_frozen(dataclass_type, field: str) -> None:
    """The records that may leave cannot be changed after they are made."""
    assert dataclasses.is_dataclass(dataclass_type)
    assert dataclass_type.__dataclass_params__.frozen
    blank = {item.name: None for item in dataclasses.fields(dataclass_type)}
    instance = dataclass_type(**blank)
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(instance, field, "changed")


def test_the_allowed_fields_are_exactly_these() -> None:
    """Privacy: the dataclass fields ARE the allowed fields."""
    eight = [
        "row_id",
        "description",
        "amount",
        "currency",
        "country",
        "notes",
        "place_name",
        "date",
    ]
    assert [f.name for f in dataclasses.fields(WaitingRow)] == eight
    assert [f.name for f in dataclasses.fields(ContextRow)] == [*eight, "category"]
    assert claude_suggestions.NOTE_MAX_CHARACTERS == 200


# --- Helpers for the tests below -------------------------------------------------

DAY = datetime.date(2026, 2, 3)
SAVE_TIME = datetime.datetime(2026, 11, 19, 10, 0, 0)


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "ZZ Card 4321", "Test Bank", "p1", "USD", account_type="credit_card"
    )


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    description: str,
    cents: int = -1450,
    day: datetime.date = DAY,
    currency: str = "USD",
) -> int:
    """Helper: add one manual row."""
    return records.add_transaction(
        connection, account_id, day, cents, currency, description
    )


def add_place_with_stay(
    connection: sqlite3.Connection,
    name: str,
    parent_id: int | None = None,
    start: datetime.date = datetime.date(2026, 1, 1),
    end: datetime.date | None = None,
) -> int:
    """Helper: add a place and a stay there for `p1`, so rows get that place."""
    place_id = places.add_place(connection, name, 10.0, 20.0, parent_id)
    places.add_stay(connection, place_id, "p1", start, end)
    return place_id


def row_ids_of(rows) -> list[str]:
    """Helper: the ids of listed rows, in order."""
    return [row.row_id for row in rows]


def claude_row_count(connection: sqlite3.Connection) -> int:
    """Helper: how many Claude rows are stored."""
    return connection.execute(
        "SELECT COUNT(*) FROM category_suggestions WHERE source = 'claude'"
    ).fetchone()[0]


# --- list_waiting_rows -----------------------------------------------------------


def test_waiting_rows_are_the_review_rows_in_review_order(connection, card) -> None:
    """The list is the view's waiting rows, newest date first, then by id."""
    older = add_row(connection, card, "OLDER", day=datetime.date(2026, 1, 5))
    newer_first = add_row(connection, card, "NEWER ONE", day=datetime.date(2026, 3, 1))
    newer_second = add_row(connection, card, "NEWER TWO", day=datetime.date(2026, 3, 1))
    done = add_row(connection, card, "DONE")
    records.save_correction(connection, done, None, "category", "gifts")

    page = claude_suggestions.list_waiting_rows(connection)

    assert row_ids_of(page.rows) == [
        str(newer_first),
        str(newer_second),
        str(older),
    ]
    assert (page.total_waiting, page.total_listed) == (3, 3)
    assert (page.page, page.page_count, page.message) == (1, 1, "")


def test_each_waiting_row_has_the_eight_fields_as_text(connection, card) -> None:
    """Amounts are exact text in the row's own currency; missing fields are empty."""
    euro = records.add_account(
        connection, "ZZ Euro 1", "Test Bank", "p1", "EUR", account_type="credit_card"
    )
    odd = add_row(connection, card, "ODD CENTS", -7)
    money_in = add_row(connection, card, "REFUND SHOP", 2501)
    foreign = add_row(connection, euro, "EURO SHOP", -123456, currency="EUR")

    page = claude_suggestions.list_waiting_rows(connection)
    by_id = {row.row_id: row for row in page.rows}

    assert by_id[str(odd)].amount == "-0.07"
    assert by_id[str(money_in)].amount == "25.01"
    assert by_id[str(foreign)].amount == "-1234.56"
    assert by_id[str(foreign)].currency == "EUR"
    assert by_id[str(odd)].notes == ""
    assert by_id[str(odd)].place_name == ""
    assert by_id[str(odd)].country == ""
    assert by_id[str(odd)].date == "2026-02-03"
    assert by_id[str(odd)].description == "ODD CENTS"


def test_country_is_the_parent_place_or_the_place_itself(connection, card) -> None:
    """With a parent the country is the parent; with none it is the place."""
    country_id = places.add_place(connection, "Testland", 1.0, 2.0)
    places.add_place(connection, "Test Harbour", 3.0, 4.0, country_id)
    harbour = places.find_place_id(connection, "Test Harbour")
    places.add_stay(
        connection, harbour, "p1", datetime.date(2026, 2, 1), datetime.date(2026, 2, 10)
    )
    in_city = add_row(connection, card, "CITY ROW")
    records.save_correction(connection, in_city, None, "notes", "lunch on the ferry")

    only_country = add_row(
        connection, card, "COUNTRY ROW", day=datetime.date(2026, 4, 4)
    )
    places.add_stay(
        connection,
        country_id,
        "p1",
        datetime.date(2026, 4, 1),
        datetime.date(2026, 4, 9),
    )

    rows = {r.row_id: r for r in claude_suggestions.list_waiting_rows(connection).rows}
    assert rows[str(in_city)].place_name == "Test Harbour"
    assert rows[str(in_city)].country == "Testland"
    assert rows[str(in_city)].notes == "lunch on the ferry"
    assert rows[str(only_country)].place_name == "Testland"
    assert rows[str(only_country)].country == "Testland"


def test_a_waiting_piece_is_listed_with_its_own_amount(connection, card) -> None:
    """A piece shows id `T-S`, its own amount and the receipt's date and text."""
    receipt = add_row(connection, card, "BIG STORE", -10000)
    first, second = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    page = claude_suggestions.list_waiting_rows(connection)
    by_id = {row.row_id: row for row in page.rows}
    assert set(by_id) == {f"{receipt}-{first}", f"{receipt}-{second}"}
    assert by_id[f"{receipt}-{first}"].amount == "-60.00"
    assert by_id[f"{receipt}-{second}"].description == "BIG STORE"
    assert str(receipt) not in by_id


def test_pages_hold_forty_rows(connection, card) -> None:
    """41 waiting rows make two pages; an out-of-range page lists nothing."""
    for number in range(41):
        add_row(connection, card, f"SHOP {number}")
    first = claude_suggestions.list_waiting_rows(connection, page=1)
    second = claude_suggestions.list_waiting_rows(connection, page=2)
    assert (len(first.rows), len(second.rows)) == (40, 1)
    assert first.page_count == second.page_count == 2
    for bad_page in (0, 3):
        empty = claude_suggestions.list_waiting_rows(connection, page=bad_page)
        assert empty.rows == ()
        assert "1 to 2" in empty.message


def test_only_new_leaves_out_rows_with_a_claude_suggestion(connection, card) -> None:
    """`only_new=True` skips rows Claude already looked at; False lists them."""
    looked_at = add_row(connection, card, "LOOKED AT")
    fresh = add_row(connection, card, "FRESH")
    insert_claude_suggestion(connection, looked_at, "dining", knows_merchant=False)

    new_only = claude_suggestions.list_waiting_rows(connection)
    everything = claude_suggestions.list_waiting_rows(connection, only_new=False)

    assert row_ids_of(new_only.rows) == [str(fresh)]
    assert (new_only.total_waiting, new_only.total_listed) == (2, 1)
    assert sorted(row_ids_of(everything.rows)) == sorted([str(fresh), str(looked_at)])
    assert everything.total_listed == 2


def test_the_two_empty_messages(connection, card) -> None:
    """Nothing waiting and everything already suggested each get a message."""
    nothing = claude_suggestions.list_waiting_rows(connection)
    assert nothing.message == "No rows are waiting for review."
    assert (nothing.rows, nothing.page_count) == ((), 1)

    row_id = add_row(connection, card, "LOOKED AT")
    insert_claude_suggestion(connection, row_id, "dining", knows_merchant=False)
    done = claude_suggestions.list_waiting_rows(connection)
    assert done.message == (
        "Every waiting row already has a Claude suggestion. "
        "Ask with only_new=false to see them."
    )
    assert done.total_waiting == 1


def test_transfers_and_investment_rows_are_never_listed(connection, card) -> None:
    """Confirmed transfers, split parents and brokerage rows never appear."""
    other = records.add_account(connection, "ZZ Chk", "Test Bank", "p1", "USD")
    add_row(connection, other, "CARD PAYMENT", -5000)
    add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    receipt = add_row(connection, card, "BIG STORE", -10000)
    splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    page = claude_suggestions.list_waiting_rows(connection)
    assert str(receipt) not in row_ids_of(page.rows)
    assert page.total_waiting == 2
    for row in page.rows:
        assert row.description == "BIG STORE"


# --- list_category_entries -------------------------------------------------------


def test_category_entries_have_group_and_meaning_in_order(connection) -> None:
    """Every listed category, by group then name; no built-in names."""
    categories.set_meaning(connection, "dining", "Restaurants and cafes")
    entries = claude_suggestions.list_category_entries(connection).categories
    names = [entry.name for entry in entries]
    assert "transfer" not in names
    assert "uncategorized" not in names
    assert names == [
        entry.name for entry in sorted(entries, key=lambda e: (e.group, e.name))
    ]
    by_name = {entry.name: entry for entry in entries}
    assert by_name["dining"].meaning == "Restaurants and cafes"
    assert by_name["dining"].group == "Test food"
    assert by_name["groceries"].meaning == ""


# --- save_claude_suggestion ------------------------------------------------------


def save(connection, row_id, category="dining", **overrides):
    """Helper: save with good defaults, so a test names only what differs."""
    arguments = {
        "note": "Invented cafe",
        "knows_merchant": True,
        "deciding_clue": "name",
        "how_decided": "The name says it",
        "now": SAVE_TIME,
    }
    arguments.update(overrides)
    return claude_suggestions.save_claude_suggestion(
        connection, row_id, category, **arguments
    )


def stored_claude_rows(connection: sqlite3.Connection) -> list[tuple]:
    """Helper: every stored Claude row, all columns but the id."""
    rows = connection.execute(
        "SELECT transaction_id, split_id, category, source, note,"
        " knows_merchant, deciding_clue, saved_at, how_decided"
        " FROM category_suggestions"
        " WHERE source = 'claude' ORDER BY suggestion_id"
    ).fetchall()
    return [tuple(row) for row in rows]


def test_saving_for_a_waiting_row_stores_one_claude_row(connection, card) -> None:
    """A save stores trimmed values, 1/0 knowledge, the clue and the time."""
    row_id = add_row(connection, card, "NEW CAFE")
    reply = save(
        connection,
        str(row_id),
        "  dining ",
        note="  Invented cafe  ",
        how_decided=" So. ",
    )

    assert stored_claude_rows(connection) == [
        (row_id, None, "dining", "claude",
         "Invented cafe", 1, "name", "2026-11-19T10:00:00", "So.")
    ]  # fmt: skip
    assert reply == SavedSuggestion(
        str(row_id), "dining", True, f"Saved dining for {row_id} (settled)."
    )


def test_a_row_claude_does_not_know_is_saved_but_not_settled(connection, card) -> None:
    """knows_merchant=False stores 0 and the row still waits."""
    row_id = add_row(connection, card, "ZZ UNCLEAR 4410")
    reply = save(connection, str(row_id), "dining", knows_merchant=False)
    assert reply.settled is False
    assert reply.message == (
        f"Saved dining for {row_id} (shown on the Review page for the user to choose)."
    )
    assert stored_claude_rows(connection)[0][5] == 0
    assert effective_row(connection, row_id)["needs_review"] == 1


def test_a_second_save_replaces_the_first(connection, card) -> None:
    """One Claude row per row: the new values replace the old, even when settled."""
    row_id = add_row(connection, card, "NEW CAFE")
    save(connection, str(row_id), "dining")
    save(connection, str(row_id), "groceries", note="Corner shop", deciding_clue="note")
    stored = stored_claude_rows(connection)
    assert len(stored) == 1
    assert (stored[0][2], stored[0][4], stored[0][6]) == (
        "groceries",
        "Corner shop",
        "note",
    )


def test_saving_for_a_waiting_piece_stores_its_split_id(connection, card) -> None:
    """A piece id `T-S` stores both ids; the other piece is untouched."""
    receipt = add_row(connection, card, "BIG STORE", -10000)
    first, second = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    save(connection, f"{receipt}-{first}", "groceries")
    stored = stored_claude_rows(connection)
    assert [(row[0], row[1]) for row in stored] == [(receipt, first)]
    assert effective_row(connection, receipt, second)["claude_category"] is None


# --- get_row_context -------------------------------------------------------------


def done(connection, card, description, category="groceries", **kwargs) -> int:
    """Helper: a row that already has a category by hand."""
    row_id = add_row(connection, card, description, **kwargs)
    records.save_correction(connection, row_id, None, "category", category)
    return row_id


def test_same_merchant_rows_match_by_merchant_key_newest_first(
    connection, card
) -> None:
    """`CORNER BAKERY 0423` matches `CORNER BAKERY 0815`; only the 10 newest."""
    asked = add_row(
        connection, card, "CORNER BAKERY 0423", day=datetime.date(2026, 6, 1)
    )
    made = []
    for month in range(1, 13):
        day = datetime.date(2025, month, 10)
        made.append(done(connection, card, "CORNER BAKERY 0815", "dining", day=day))
    done(connection, card, "OTHER SHOP 1", "dining")

    context = claude_suggestions.get_row_context(connection, str(asked))

    assert len(context.same_merchant) == claude_suggestions.SAME_MERCHANT_LIMIT
    assert context.same_merchant[0].row_id == str(made[-1])
    assert context.same_merchant[-1].row_id == str(made[2])
    assert all(row.category == "dining" for row in context.same_merchant)
    assert context.same_merchant[0].description == "CORNER BAKERY 0815"


def test_an_empty_merchant_key_gives_no_merchant_group(connection, card) -> None:
    """A description with no letters has no merchant; other groups still work."""
    asked = add_row(connection, card, "12345 6789")
    done(connection, card, "12345 6789")
    same_day = done(connection, card, "SOMETHING ELSE")
    context = claude_suggestions.get_row_context(connection, str(asked))
    assert context.same_merchant == ()
    assert str(same_day) in row_ids_of(context.same_day)


def test_same_day_rows_are_largest_amount_first_and_limited(connection, card) -> None:
    """Same date, by amount size, at most 20."""
    asked = add_row(connection, card, "UNCLEAR ONE")
    for amount in range(1, 23):
        done(connection, card, f"SHOP {amount} X", "dining", cents=-amount * 100)
    done(connection, card, "OTHER DAY", day=datetime.date(2026, 2, 4))
    context = claude_suggestions.get_row_context(connection, str(asked))
    assert len(context.same_day) == claude_suggestions.SAME_DAY_LIMIT
    assert context.same_day[0].amount == "-22.00"
    assert context.same_day[-1].amount == "-3.00"


def test_same_place_rows_are_within_a_week_nearest_first(connection, card) -> None:
    """Same place within 7 days either side; 8 days away is left out."""
    add_place_with_stay(connection, "Test Harbour")
    asked = add_row(connection, card, "UNCLEAR ONE")
    two_days = done(connection, card, "A", day=DAY + datetime.timedelta(days=2))
    one_day_before = done(connection, card, "B", day=DAY - datetime.timedelta(days=1))
    seven = done(connection, card, "C", day=DAY - datetime.timedelta(days=7))
    done(connection, card, "D", day=DAY + datetime.timedelta(days=8))
    context = claude_suggestions.get_row_context(connection, str(asked))
    assert row_ids_of(context.same_place) == [
        str(one_day_before),
        str(two_days),
        str(seven),
    ]


def test_a_row_with_no_place_has_no_same_place_group(connection, card) -> None:
    """No place means an empty `same_place`; the other groups still come back."""
    asked = add_row(connection, card, "UNCLEAR ONE")
    same_day = done(connection, card, "SOMETHING ELSE")
    context = claude_suggestions.get_row_context(connection, str(asked))
    assert context.same_place == ()
    assert row_ids_of(context.same_day) == [str(same_day)]


def test_context_never_holds_transfers_waiting_uncategorized_or_the_row(
    connection, card
) -> None:
    """Only categorized rows; a row can be in two groups; never the row itself."""
    other = records.add_account(connection, "ZZ Chk", "Test Bank", "p1", "USD")
    add_row(connection, other, "CARD PAYMENT", -5000)
    add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    add_row(connection, card, "STILL WAITING")
    done(connection, card, "LEFT ALONE", "uncategorized")
    good = done(connection, card, "UNCLEAR TWO", "dining")
    asked = add_row(connection, card, "UNCLEAR TWO")

    context = claude_suggestions.get_row_context(connection, str(asked))

    assert row_ids_of(context.same_merchant) == [str(good)]
    assert row_ids_of(context.same_day) == [str(good)]
    all_ids = row_ids_of(context.same_merchant + context.same_day + context.same_place)
    assert str(asked) not in all_ids


def test_context_works_for_a_row_claude_settled_and_refuses_others(
    connection, card
) -> None:
    """A row settled by Claude can be asked about; a hand-set row cannot."""
    settled = add_row(connection, card, "NEW CAFE")
    insert_claude_suggestion(connection, settled, "dining")
    assert claude_suggestions.get_row_context(connection, str(settled)).row_id == str(
        settled
    )
    by_hand = done(connection, card, "HAND ONE")
    with pytest.raises(ClaudeSuggestionError):
        claude_suggestions.get_row_context(connection, str(by_hand))


def test_note_and_surrounding_rows_scenarios_store_their_clue(connection, card) -> None:
    """A note-led and a surrounding-rows-led save show their clue in the view."""
    ferry = add_row(connection, card, "HARBOUR FERRY CO", -1850)
    records.save_correction(connection, ferry, None, "notes", "lunch on the ferry")
    save(connection, str(ferry), "dining", deciding_clue="note")
    assert effective_row(connection, ferry)["claude_clue"] == "note"

    add_place_with_stay(connection, "Test Harbour")
    unclear = add_row(connection, card, "ZZ UNCLEAR 4410", -21000)
    first = done(connection, card, "HOTEL ONE", "household")
    second = done(connection, card, "HOTEL TWO", "household")
    context = claude_suggestions.get_row_context(connection, str(unclear))
    assert {str(first), str(second)} <= set(row_ids_of(context.same_day))
    assert {str(first), str(second)} <= set(row_ids_of(context.same_place))
    save(connection, str(unclear), "household", deciding_clue="surrounding_rows")
    assert effective_row(connection, unclear)["claude_clue"] == "surrounding_rows"


# --- Refusals and "nothing else changed" ------------------------------------------


def refused(connection, row_id, category="dining", **overrides) -> str:
    """Helper: save, expect a refusal, check nothing changed; return the message."""
    before = connection.execute(
        "SELECT * FROM category_suggestions ORDER BY suggestion_id"
    ).fetchall()
    with pytest.raises(ClaudeSuggestionError) as caught:
        save(connection, row_id, category, **overrides)
    after = connection.execute(
        "SELECT * FROM category_suggestions ORDER BY suggestion_id"
    ).fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]
    message = str(caught.value)
    for private in ("ZZ Card", "4321", "p1+p2", "-14.50", "14.50"):
        assert private not in message
    return message


def test_malformed_and_unknown_ids_are_refused(connection, card) -> None:
    """A bad id and an id nobody has are both refused."""
    add_row(connection, card, "SOME SHOP")
    assert "is not a row id from the list" in refused(connection, "x")
    assert "No waiting row has the id 99999" in refused(connection, "99999")
    assert "No waiting row has the id 1-99999" in refused(connection, "1-99999")


def test_a_split_parent_is_refused_with_advice(connection, card) -> None:
    """The receipt itself is refused: suggest for its pieces."""
    receipt = add_row(connection, card, "BIG STORE", -10000)
    splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    assert "pieces" in refused(connection, str(receipt))


def test_a_hand_choice_is_refused_and_unchanged(connection, card) -> None:
    """A row somebody categorized by hand cannot take a suggestion."""
    row_id = done(connection, card, "HAND ONE", "gifts")
    message = refused(connection, str(row_id))
    assert "chosen by hand" in message
    assert effective_row(connection, row_id)["category"] == "gifts"


def test_a_confirmed_transfer_is_refused(connection, card) -> None:
    """A transfer never takes a category."""
    other = records.add_account(connection, "ZZ Chk", "Test Bank", "p1", "USD")
    out_id = add_row(connection, other, "CARD PAYMENT", -5000)
    add_row(connection, card, "PAYMENT THANK YOU", 5000)
    transfers.detect_transfers(connection)
    assert "Transfers never take a category" in refused(connection, str(out_id))


def test_rows_that_are_not_waiting_are_refused(connection, card) -> None:
    """Rows a rule (review off) or shop memory decided are not waiting."""
    rules.add_rule(connection, "QUIET", "groceries")
    by_rule = add_row(connection, card, "QUIET SHOP")
    remembered = add_row(connection, card, "REMEMBERED ONE")
    insert_remembered(connection, remembered, "groceries")
    for row_id in (by_rule, remembered):
        assert "not waiting for review" in refused(connection, str(row_id))


def test_a_bad_category_is_refused(connection, card) -> None:
    """Unlisted names, `transfer` and `uncategorized` are refused with advice."""
    row_id = add_row(connection, card, "NEW CAFE")
    message = refused(connection, str(row_id), "Pizza")
    assert categories.unlisted_message("Pizza") in message
    assert "list_categories" in message
    for built_in in ("transfer", "uncategorized"):
        assert "list_categories" in refused(connection, str(row_id), built_in)


def test_a_bad_note_is_refused(connection, card) -> None:
    """Empty, spaces-only and over-long notes are refused."""
    row_id = str(add_row(connection, card, "NEW CAFE"))
    assert "few words" in refused(connection, row_id, note="")
    assert "few words" in refused(connection, row_id, note="   ")
    too_long = "x" * (claude_suggestions.NOTE_MAX_CHARACTERS + 1)
    assert "200" in refused(connection, row_id, note=too_long)
    save(connection, row_id, note="x" * claude_suggestions.NOTE_MAX_CHARACTERS)


def test_a_bad_clue_is_refused_listing_the_four(connection, card) -> None:
    """A clue outside the set names the four allowed ones."""
    row_id = str(add_row(connection, card, "NEW CAFE"))
    message = refused(connection, row_id, deciding_clue="vibes")
    for clue in claude_suggestions.DECIDING_CLUES:
        assert clue in message


def test_how_it_decided_must_be_said(connection, card) -> None:
    """Empty and over-long texts are refused, 300 characters are fine."""
    row_id = str(add_row(connection, card, "NEW CAFE"))
    for empty in ("", "   "):
        assert refused(connection, row_id, how_decided=empty) == (
            "Say in a sentence how you decided, for how_decided."
        )
    limit = claude_suggestions.HOW_DECIDED_MAX_CHARACTERS
    assert refused(connection, row_id, how_decided="x" * (limit + 1)) == (
        "how_decided is too long. Use at most 300 characters."
    )
    save(connection, row_id, how_decided="x" * limit)


@pytest.mark.parametrize(
    "text",
    [
        "It cost 38.20 that day",
        "It cost 1.038,20 that day",
        "About €40",
        "$ 12 for lunch",
        "Some 40 euros",
        "EUR 38 is usual",
        "38 USD",
        "450 NOK",
        "About 450 kr",
    ],
)
def test_an_amount_in_either_text_is_refused(connection, card, text: str) -> None:
    """In the note and in how it decided."""
    row_id = str(add_row(connection, card, "NEW CAFE"))
    for field in ("note", "how_decided"):
        assert refused(connection, row_id, **{field: text}) == (
            "Leave amounts out of note and how_decided. Describe the row in words"
            " instead."
        )


def test_numbers_that_are_no_amount_are_fine(connection, card) -> None:
    """A count, a year or a shop's number may be named."""
    row_id = str(add_row(connection, card, "NEW CAFE"))
    for text in (
        "Same shop as 2 rows filed as Groceries.",
        "Shop 4471; I found it in a list from 2026.",
        "Three centimetres from the hotel, I guess.",
        "I had to try 2 searches for this name.",
    ):
        save(connection, row_id, how_decided=text)
        assert stored_claude_rows(connection)[0][-1] == text


# Fixed queries (never built with f-strings), one per table Claude must not touch.
UNTOUCHED_TABLE_QUERIES = {
    "transactions": "SELECT * FROM transactions ORDER BY 1",
    "transaction_splits": "SELECT * FROM transaction_splits ORDER BY 1",
    "overrides": "SELECT * FROM overrides ORDER BY 1",
    "rules": "SELECT * FROM rules ORDER BY 1",
    "categories": "SELECT * FROM categories ORDER BY 1",
    "category_job_runs": "SELECT * FROM category_job_runs ORDER BY 1",
    "category_jobs_due": "SELECT * FROM category_jobs_due ORDER BY 1",
    "memory": "SELECT * FROM category_suggestions WHERE source <> 'claude' ORDER BY 1",
}


def snapshot_of_other_tables(connection: sqlite3.Connection) -> dict:
    """Helper: every row of the tables Claude must never change."""
    snapshot = {}
    for name, query in UNTOUCHED_TABLE_QUERIES.items():
        snapshot[name] = [tuple(row) for row in connection.execute(query).fetchall()]
    return snapshot


def test_a_whole_session_changes_nothing_but_claude_rows(connection, card) -> None:
    """Listing, context, categories and saves touch only Claude rows."""
    add_place_with_stay(connection, "Test Harbour")
    waiting = [add_row(connection, card, f"UNCLEAR {n} ZZ") for n in range(3)]
    done(connection, card, "HAND ONE", "gifts")
    remembered = add_row(connection, card, "REMEMBERED ONE")
    insert_remembered(connection, remembered, "groceries")
    receipt = add_row(connection, card, "BIG STORE", -10000)
    first, _ = splits.split_transaction(
        connection, receipt, [SplitPiece(-6000), SplitPiece(-4000)]
    )
    before = snapshot_of_other_tables(connection)

    claude_suggestions.list_waiting_rows(connection)
    claude_suggestions.list_waiting_rows(connection, only_new=False)
    claude_suggestions.list_category_entries(connection)
    for row_id in waiting:
        claude_suggestions.get_row_context(connection, str(row_id))
    save(connection, str(waiting[0]), "dining")
    save(connection, str(waiting[0]), "groceries")
    save(connection, str(waiting[1]), "dining", knows_merchant=False)
    save(connection, f"{receipt}-{first}", "dining")
    for bad_id, bad_category in (("x", "dining"), (str(waiting[2]), "Pizza")):
        with pytest.raises(ClaudeSuggestionError):
            save(connection, bad_id, bad_category)

    assert snapshot_of_other_tables(connection) == before
    assert claude_row_count(connection) == 3


def test_same_merchant_context_groups_card_rows_from_different_towns(
    connection, card
) -> None:
    """One card merchant in two towns is one merchant for Claude."""
    asked = add_row(connection, card, CARD_ONE_WORD)
    same = done(connection, card, CARD_ONE_WORD_OTHER_TOWN, "groceries")

    context = claude_suggestions.get_row_context(connection, str(asked))

    assert row_ids_of(context.same_merchant) == [str(same)]
    # Still only the allowed fields: the allowed-fields test pins the dataclass.
    shown = dataclasses.asdict(context.same_merchant[0])
    assert set(shown) == {
        "row_id",
        "description",
        "amount",
        "currency",
        "country",
        "notes",
        "place_name",
        "date",
        "category",
    }
