"""Tests for the Duplicates page helpers (invented data; no browser).

The page file itself needs a running Dash app to import, so the drawing and the
button actions live in `app/components/duplicates_view.py` and are tested here
with a real temporary database. The page's registration is checked in
`test_app_startup.py`, and its callbacks' handling of clicks below.
"""

import ast
import datetime
import sqlite3
from pathlib import Path

import pytest
from conftest import insert_cross_source_pair

from app import theme
from app.components import duplicates_view as view
from finance import duplicates, queries

APP_FOLDER = Path(__file__).resolve().parent.parent / "app"
PAGE = APP_FOLDER / "pages" / "duplicates.py"
TODAY = datetime.date(2026, 10, 30)


def add_mark(
    connection: sqlite3.Connection,
    account_id: int,
    cents: int = -450,
    *,
    csv_date: str = "2026-10-01",
    sync_date: str = "2026-10-03",
    sync_text: str = "Test Shop",
    status: str = duplicates.WAITING,
    currency: str = "USD",
) -> int:
    """Helper: a CSV row and a synced row joined by a mark; returns the mark."""
    csv_row, synced_row = insert_cross_source_pair(
        connection, account_id, cents, csv_date, sync_date, currency, sync_text
    )
    cursor = connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at)"
        " VALUES (?, ?, '2026-10-30T09:00:00', ?, '2026-10-30T09:00:00')",
        (synced_row, csv_row, status),
    )
    return int(cursor.lastrowid)


def add_third_charge(
    connection: sqlite3.Connection, account_id: int, cents: int, date: str
) -> None:
    """Helper: one more bank row of the same amount (it makes a warning)."""
    _, extra = insert_cross_source_pair(
        connection, account_id, cents, "2025-01-01", date
    )
    assert extra


def walk(component: object) -> list:
    """Helper: a component and everything inside it."""
    parts = [component]
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str | int):
        return parts
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        parts.extend(walk(child))
    return parts


def words(component: object) -> str:
    """Helper: every piece of text inside a component, joined by spaces."""
    texts = []
    for part in walk(component):
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(getattr(part, "children", None), str):
            texts.append(part.children)
    return " | ".join(texts)


def with_class(component: object, class_name: str) -> list:
    """Helper: the parts whose `className` includes this class."""
    found = []
    for part in walk(component):
        if class_name in str(getattr(part, "className", "")).split():
            found.append(part)
    return found


def buttons(component: object, kind: str) -> list:
    """Helper: the buttons whose dictionary id has this `type`."""
    return [
        part
        for part in walk(component)
        if isinstance(getattr(part, "id", None), dict) and part.id["type"] == kind
    ]


def body(
    connection: sqlite3.Connection, name: str, mark_id: int | None = None, done: int = 0
) -> object:
    """Helper: the page body for one view."""
    return view.page_body(connection, name, mark_id, done, TODAY)


def monthly(connection: sqlite3.Connection) -> list[dict]:
    """Helper: the monthly figures of 2026."""
    frame = queries.get_monthly_figures(connection, queries.Filters.for_year(2026))
    return frame.to_dict(orient="records")


# --- the address --------------------------------------------------------------


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        (None, "waiting"),
        ("", "waiting"),
        ("?view=decided", "decided"),
        ("?view=review&pair=7", "review"),
        ("?view=nonsense", "waiting"),
    ],
)
def test_the_view_comes_from_the_address(search: str | None, expected: str) -> None:
    """Check: every address, and a wrong one."""
    assert view.view_from_search(search) == expected


@pytest.mark.parametrize(
    ("pair", "expected"), [(None, None), ("7", 7), ("x", None), ("-1", None)]
)
def test_the_pair_comes_from_the_address(
    pair: str | None, expected: int | None
) -> None:
    """Check: only whole numbers are used."""
    assert view.chosen_pair(pair) == expected


def test_dates_show_the_year_only_when_it_is_not_this_year() -> None:
    """Check: `Oct 1` and `Oct 1, 2025`."""
    assert view.date_text(datetime.date(2026, 10, 1), TODAY) == "Oct 1"
    assert view.date_text(datetime.date(2025, 10, 1), TODAY) == "Oct 1, 2025"


# --- the card -----------------------------------------------------------------


def test_the_card_shows_both_sides_and_what_they_are(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: titles, counted or left out, amounts, dates and texts."""
    add_mark(connection, account_id)

    page = body(connection, view.REVIEW_VIEW)

    left, right = with_class(page, theme.DUPLICATES_SIDE_CLASS)
    assert "From your CSV" in words(left) and "Counted" in words(left)
    assert "From bank sync" in words(right)
    assert "Left out for now" in words(right)
    assert "TEST SHOP #1 CITY" in words(left)
    assert "Thu, Oct 1" in words(left) and "Sat, Oct 3" in words(right)
    assert "\u2212$4.50" in words(left) and "\u2212$4.50" in words(right)


def test_the_card_says_what_it_found(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the sentence, the account and score, and pairs left."""
    add_mark(connection, account_id)

    text = words(body(connection, view.REVIEW_VIEW))

    assert "Same purchase?" in text
    assert "Same amount, different text, 2 days apart." in text
    assert "\u00b7 75% match" in text
    assert text.count("2 days apart") == 1
    assert "1 pair left" in text


def test_only_differing_values_are_highlighted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: a date and a text that differ are marked on both sides."""
    add_mark(connection, account_id)

    marked = with_class(
        body(connection, view.REVIEW_VIEW), theme.DUPLICATES_DIFFERENT_CLASS
    )

    assert len(marked) == 4


def test_text_differing_only_in_capitals_or_spacing_is_not_highlighted(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the same text, the same day: nothing is highlighted."""
    add_mark(
        connection,
        account_id,
        sync_date="2026-10-01",
        sync_text="test shop  #1 city",
    )

    page = body(connection, view.REVIEW_VIEW)

    assert with_class(page, theme.DUPLICATES_DIFFERENT_CLASS) == []
    assert "Same amount and text, same day." in words(page)


def test_a_third_charge_is_warned_about_with_its_date(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the sentence under the two sides."""
    add_mark(connection, account_id)
    add_third_charge(connection, account_id, -450, "2026-10-05")

    text = words(body(connection, view.REVIEW_VIEW))

    assert "There is a third identical charge on Oct 5" in text


def test_a_euro_pair_shows_euros(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: nothing is converted."""
    add_mark(connection, account_id, currency="EUR")

    assert "\u2212\u20ac4.50" in words(body(connection, view.REVIEW_VIEW))


def test_the_progress_bar_remembers_how_many_were_decided(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the bar is done out of done plus left."""
    add_mark(connection, account_id)

    (bar,) = buttons(body(connection, view.REVIEW_VIEW, done=3), view.PROGRESS_TYPE)

    assert (bar.value, bar.max) == ("3", "4")


def test_the_asked_for_pair_is_shown_and_else_the_first_waiting_one(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: `?pair=` falls back when that pair is not waiting."""
    older = add_mark(connection, account_id, -450)
    newer = add_mark(connection, account_id, -900)

    for asked, shown in [(older, older), (999, newer), (None, newer)]:
        page = body(connection, view.REVIEW_VIEW, asked)
        (confirm,) = buttons(page, view.CONFIRM_TYPE)
        assert confirm.id["mark"] == shown


def test_nothing_waiting_shows_all_done(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: no card and no buttons."""
    page = body(connection, view.REVIEW_VIEW, done=2)

    assert "All done" in words(page)
    assert buttons(page, view.CONFIRM_TYPE) == []


# --- the buttons --------------------------------------------------------------


def test_confirm_names_the_shop_and_offers_undo(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the message, the Undo button and no total moving."""
    mark_id = add_mark(connection, account_id)
    before = monthly(connection)

    outcome = view.confirm(connection, mark_id)

    assert outcome.changed
    assert "TEST SHOP #1 CITY: duplicate, counted once." in words(outcome.message)
    assert buttons(outcome.message, view.UNDO_TYPE)[0].id["mark"] == mark_id
    assert monthly(connection) == before


def test_keep_says_both_count_and_undo_brings_the_pair_back(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: choose, undo, and the totals are as before."""
    mark_id = add_mark(connection, account_id)
    before = monthly(connection)

    kept = view.keep(connection, mark_id)
    assert "TEST SHOP #1 CITY: both kept and counted." in words(kept.message)
    assert monthly(connection) != before

    undone = view.undo(connection, mark_id)

    assert undone.changed
    assert "TEST SHOP #1 CITY: waiting again." in words(undone.message)
    assert monthly(connection) == before


@pytest.mark.parametrize("press", [view.confirm, view.keep])
def test_a_choice_made_in_another_tab_is_reported_and_changes_nothing(
    connection: sqlite3.Connection, account_id: int, press: object
) -> None:
    """Check: a stale card."""
    mark_id = add_mark(connection, account_id, status=duplicates.CONFIRMED)

    outcome = press(connection, mark_id)

    assert not outcome.changed
    assert outcome.message.color == theme.ERROR_COLOR
    (row,) = connection.execute("SELECT status FROM possible_duplicates").fetchall()
    assert row[0] == duplicates.CONFIRMED


@pytest.mark.parametrize("press", [view.confirm, view.keep, view.undo])
def test_a_mark_that_is_gone_says_so(
    connection: sqlite3.Connection, press: object
) -> None:
    """Check: an unknown mark."""
    outcome = press(connection, 99)

    assert str(outcome.message.children) == duplicates.GONE_MESSAGE


def test_a_refused_undo_shows_the_reason(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: undoing a waiting pair."""
    mark_id = add_mark(connection, account_id)

    outcome = view.undo(connection, mark_id)

    assert not outcome.changed
    assert "already waiting" in str(outcome.message.children)


# --- the list -----------------------------------------------------------------


def test_the_waiting_list_has_its_columns_and_row_links(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: heading, count, columns, values, and a link to the card."""
    mark_id = add_mark(connection, account_id)

    page = body(connection, view.WAITING_VIEW)

    text = words(page)
    assert "1 pair might be the same purchase" in text
    headings = [words(part) for part in walk(page) if type(part).__name__ == "Th"]
    assert headings == ["Shop", "Amount", "CSV date", "Sync date", "Match"]
    for value in ("\u2212$4.50", "Oct 1", "Oct 3", "75%"):
        assert value in text
    (link,) = with_class(page, theme.DUPLICATES_ROW_LINK_CLASS)
    assert link.href == f"/possible-duplicates?view=review&pair={mark_id}"
    assert with_class(page, theme.DUPLICATES_WARNING_MARK_CLASS) == []
    assert len(with_class(page, "fern-dup-review-button")) == 1


def test_the_decided_list_has_choice_and_undo(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: both kinds of choice, each with its Undo."""
    add_mark(connection, account_id, -450, status=duplicates.CONFIRMED)
    add_mark(connection, account_id, -900, status=duplicates.KEPT_BOTH)

    page = body(connection, view.DECIDED_VIEW)

    text = words(page)
    assert "Choice" in text
    assert "Duplicate" in text and "Not a duplicate" in text
    assert len(buttons(page, view.UNDO_TYPE)) == 2
    assert with_class(page, theme.DUPLICATES_ROW_LINK_CLASS) == []


@pytest.mark.parametrize(
    ("name", "sentence"),
    [
        (view.WAITING_VIEW, view.NONE_WAITING_MESSAGE),
        (view.DECIDED_VIEW, view.NONE_DECIDED_MESSAGE),
    ],
)
def test_an_empty_list_says_so_and_offers_no_review_mode(
    connection: sqlite3.Connection, name: str, sentence: str
) -> None:
    """Check: nothing waiting, no button."""
    page = body(connection, name)

    assert sentence in words(page)
    assert with_class(page, "fern-dup-review-button") == []


def test_only_warned_rows_carry_the_mark_and_the_button_counts_the_others(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the mark, its hidden words, the number and the left-over line."""
    add_mark(connection, account_id, -450)
    add_mark(connection, account_id, -900)
    add_third_charge(connection, account_id, -450, "2026-10-05")

    page = body(connection, view.WAITING_VIEW)

    assert len(with_class(page, theme.DUPLICATES_WARNING_MARK_CLASS)) == 1
    assert view.WARNING_WORDS in words(page)
    (button,) = buttons(page, view.CONFIRM_ALL_TYPE)
    assert button.children == "Confirm 1 without a warning"
    assert "1 has a warning: check it one by one." in words(page)


def test_there_is_no_confirm_all_button_when_every_pair_is_warned(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: only the sentence."""
    add_mark(connection, account_id, -450)
    add_third_charge(connection, account_id, -450, "2026-10-05")

    page = body(connection, view.WAITING_VIEW)

    assert buttons(page, view.CONFIRM_ALL_TYPE) == []
    assert "1 has a warning: check it one by one." in words(page)


def test_confirm_all_leaves_the_warned_pairs_waiting(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the pairs are worked out again when pressed; no total moves."""
    warned = add_mark(connection, account_id, -450)
    add_mark(connection, account_id, -900)
    # The warning appears after the page was drawn.
    add_third_charge(connection, account_id, -450, "2026-10-05")
    before = monthly(connection)

    outcome = view.confirm_without_warning(connection, newest_shown=warned + 1)

    text = str(outcome.message.children)
    assert text == "Confirmed 1. 1 has a warning: check it one by one."
    waiting = duplicates.list_marks(connection)
    assert list(waiting["mark_id"]) == [warned]
    assert monthly(connection) == before


def test_the_left_over_sentence_in_the_plural() -> None:
    """Check: one, several, and silence for none."""
    assert view.left_over_sentence(0) == ""
    assert view.left_over_sentence(3) == "3 have a warning: check them one by one."


# --- the page file ------------------------------------------------------------


def test_the_page_does_not_contain_sql_or_import_the_database_layer() -> None:
    """Check: callbacks are thin (constitution ARCHITECTURE)."""
    for path in (PAGE, APP_FOLDER / "components" / "duplicates_view.py"):
        tree = ast.parse(path.read_text())
        strings = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        assert not [text for text in strings if "SELECT " in text or "UPDATE " in text]
        imported = [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "finance"
            for alias in node.names
        ]
        assert "db" not in imported


def test_confirm_all_leaves_a_pair_found_after_the_page_was_drawn(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: the button's number is what it confirms."""
    add_mark(connection, account_id, -450)
    (button,) = buttons(body(connection, view.WAITING_VIEW), view.CONFIRM_ALL_TYPE)
    later = add_mark(connection, account_id, -900)

    outcome = view.confirm_without_warning(connection, button.id["index"])

    assert str(outcome.message.children) == "Confirmed 1."
    assert list(duplicates.list_marks(connection)["mark_id"]) == [later]


def test_a_pair_from_two_bank_services_names_each_date(
    connection: sqlite3.Connection, account_id: int
) -> None:
    """Check: there is no CSV date to head the column."""
    add_mark(connection, account_id)
    connection.execute(
        "UPDATE uploads SET method = 'enable_banking' WHERE method = 'csv'"
    )

    text = words(body(connection, view.WAITING_VIEW))

    assert "Oct 1 (Enable Banking)" in text
    assert "Oct 3 (SimpleFIN)" in text
