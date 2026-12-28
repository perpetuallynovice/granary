"""Tests for deleting on the screen: the window, the messages, the page.

What deleting does to the figures is tested in `test_deleted.py`. Here it is about what
the app says and which button does what. No browser: a test calls the page's functions
with what the browser would send. Everything is invented.
"""

import datetime
import sqlite3
import sys
from collections.abc import Iterator

import dash
import dash_bootstrap_components as dbc
import everything_before
import pytest
from conftest import (
    capital_one_card_file,
    copy_of,
    insert_cross_source_pair,
    seed_test_categories,
)
from everything_before import NOW, Household

from app import theme
from app.components import (
    bulk_category_window,
    delete_window,
    deleted_view,
    duplicates_view,
    opened_row,
    refund_window,
    sync_area,
    upload_area,
)
from app.components.filter_bar import default_settings
from app.database import open_connection
from finance import (
    deleted,
    deleted_list,
    duplicate_pairs,
    records,
    refund_links,
    splits,
    uploads,
)
from finance.deleted_list import DeletedGroup, LeftOutRow
from finance.sync import runner, status

TODAY = datetime.date(2026, 12, 26)
SETTINGS = default_settings([TODAY.year], TODAY)
# The filters every "read the list again" gets: search, Show, narrowing, group.
LIST_STATE = (SETTINGS, None, "all", None, None)
LAST_FOR_ONE = "You can restore it at any time."
LAST_FOR_MORE = "You can restore them at any time."


@pytest.fixture(scope="module")
def household_template(
    dash_app: object,
    new_app_template: sqlite3.Connection,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[sqlite3.Connection, Household]]:
    """Build the household with one row of every kind once for this file."""
    from household import start_people

    template = copy_of(new_app_template, tmp_path_factory.mktemp("screens") / "home.db")
    start_people(template)
    seed_test_categories(template)
    yield template, everything_before.build_every_kind(template)
    template.close()


@pytest.fixture
def rows(
    data_page: object, household_template: tuple[sqlite3.Connection, Household]
) -> Household:
    """Put a copy of that household in the pages' own database; give its numbers."""
    template, numbers = household_template
    with open_connection() as connection:
        template.backup(connection)
    return numbers


def page(name: str = "transactions") -> object:
    """Helper: a page's module, as Dash imported it."""
    return sys.modules[dash.page_registry[f"pages.{name}"]["module"]]


def text_of(part: object) -> str:
    """Helper: all words in a component, in order."""
    if part is None:
        return ""
    if isinstance(part, str | int):
        return str(part)
    if isinstance(part, list | tuple):
        return "".join(text_of(one) for one in part)
    return text_of(getattr(part, "children", None))


def parts_of(part: object) -> list:
    """Helper: a component and everything inside it."""
    if isinstance(part, list | tuple):
        return [found for one in part for found in parts_of(one)]
    if part is None or isinstance(part, str | int):
        return []
    return [part, *parts_of(getattr(part, "children", None))]


def click_on(row: int, line: str = "delete") -> dict:
    """Helper: what the grid sends for a click on a line of an opened row."""
    return {"rowId": records.format_row_id(row, None), "value": line}


def ticked(*row_ids: int) -> list[dict]:
    """Helper: the grid's `selectedRows` for whole rows."""
    return [{"transaction_id": row, "split_id": None} for row in row_ids]


def confirm(asked_rows: str) -> tuple:
    """Helper: press "Delete" in the window."""
    return page().confirm_delete(1, asked_rows, *LIST_STATE)


def left_out() -> set[int]:
    """Helper: the rows that are left out now."""
    with open_connection() as connection:
        found = connection.execute("SELECT transaction_id FROM deleted_transactions")
        return {row[0] for row in found}


# --- The window -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "wanted"),
    [
        ("plain", ["Mar 2 · CORNER BAKERY · −$84.20", LAST_FOR_ONE]),
        (
            "sent",
            [
                "Mar 1 · SENT TO SECOND · −$300.00",
                "This is half of a transfer. The other half (Mar 3, Second Checking)"
                " is deleted too.",
                "Who paid no longer counts this $300.00 as sent.",
                "Past balances of First Checking are worked out without them.",
                LAST_FOR_MORE,
            ],
        ),
        (
            "purchase",
            [
                "Mar 28 · BOOT ROOM · −$100.00",
                "Its refund of $40.00 (Apr 9) stays, and counts by itself in April.",
                LAST_FOR_ONE,
            ],
        ),
        (
            "refund",
            [
                "Apr 9 · BOOT ROOM REFUND · $40.00",
                "The purchase it belongs to (Mar 28) counts in full again.",
                LAST_FOR_ONE,
            ],
        ),
        (
            "receipt",
            [
                "May 4 · GENERAL STORE · −$90.01",
                "Its refund of $10.00 (May 20) stays, and counts by itself in May.",
                "This receipt is broken up. All 3 pieces are deleted.",
                "The item Desk stays, without this cost.",
                "The flight AKL to PDX stays, without this cost.",
                LAST_FOR_ONE,
            ],
        ),
        (
            "item_cost",
            [
                "Jun 1 · DESK MAKER · −$250.00",
                "The item Desk stays, without this cost.",
                LAST_FOR_ONE,
            ],
        ),
        (
            "ticket",
            [
                "Jun 11 · SAMPLE AIR · −$420.50",
                "The flight AKL to PDX stays, without this cost.",
                LAST_FOR_ONE,
            ],
        ),
        (
            "invested",
            [
                "Apr 1 · TO THE BROKER · −$700.00",
                "Past balances of First Checking are worked out without it.",
                LAST_FOR_ONE,
            ],
        ),
    ],
)
def test_the_window_says_what_applies_and_nothing_else(
    rows: Household, kind: str, wanted: list[str]
) -> None:
    """Check: every sentence that can apply to one row."""
    with open_connection() as connection:
        plan = deleted.what_goes_along(connection, [getattr(rows, kind)])
    content = delete_window.build_content(plan, TODAY)
    assert delete_window.title_text(plan) == "Delete this transaction?"
    assert [text_of(one) for one in content] == wanted


def test_a_receipt_in_two_pieces(rows: Household) -> None:
    """Check: "All 2 pieces" is not something anybody says."""
    with open_connection() as connection:
        pieces = [splits.SplitPiece(-8000, "dining"), splits.SplitPiece(-420, "misc")]
        splits.split_transaction(connection, rows.plain, pieces, NOW)
        plan = deleted.what_goes_along(connection, [rows.plain])
    said = "This receipt is broken up. Both pieces are deleted."
    assert said in delete_window.sentences(plan, TODAY)


def test_a_row_of_another_year_says_so(rows: Household) -> None:
    """Check: "Apr 9" alone would be read as this year's."""
    with open_connection() as connection:
        plan = deleted.what_goes_along(connection, [rows.purchase])
    content = delete_window.build_content(plan, datetime.date(2027, 2, 1))
    assert text_of(content[0]).startswith("Mar 28, 2026 · ")
    assert text_of(content[1]) == (
        "Its refund of $40.00 (Apr 9, 2026) stays, and counts by itself in April 2026."
    )


def test_the_window_gives_numbers_for_several_rows(rows: Household) -> None:
    """Check: with rows of different kinds."""
    asked = [rows.plain, rows.sent, rows.purchase, rows.receipt]
    with open_connection() as connection:
        plan = deleted.what_goes_along(connection, asked)
    assert delete_window.title_text(plan) == "Delete 5 transactions?"
    assert [text_of(one) for one in delete_window.build_content(plan, TODAY)] == [
        "The 4 you ticked and the other half of 1 transfer.",
        "Who paid no longer counts $300.00 as sent.",
        "2 refunds stay, and count by themselves.",
        "1 receipt is broken up. All 3 pieces are deleted.",
        "1 item stays, without these amounts.",
        "1 flight stays, without these amounts.",
        "Past balances of First Checking are worked out without them.",
        LAST_FOR_MORE,
    ]


def test_ordinary_rows_together_need_one_sentence(rows: Household) -> None:
    """Check: nothing to say but that they can come back."""
    with open_connection() as connection:
        plan = deleted.what_goes_along(connection, [rows.plain, rows.monthly])
    assert delete_window.title_text(plan) == "Delete 2 transactions?"
    content = delete_window.build_content(plan, TODAY)
    assert [text_of(one) for one in content] == [LAST_FOR_MORE]


def test_deleting_is_never_the_inviting_button() -> None:
    """Check: two outlined buttons, and Cancel has the focus."""
    parts = parts_of(delete_window.build_window())
    colors = {getattr(part, "color", None) for part in parts}
    assert colors <= {None, theme.SECONDARY_BUTTON_COLOR}
    by_id = {getattr(part, "id", None): part for part in parts}
    confirm_button = by_id[delete_window.DELETE_ID]
    assert confirm_button.color == theme.SECONDARY_BUTTON_COLOR
    assert confirm_button.outline is True
    cancel = by_id[delete_window.CANCEL_ID]
    assert cancel.autoFocus is True
    assert cancel.className == f"btn btn-outline-{theme.SECONDARY_BUTTON_COLOR}"


def test_delete_is_the_last_line_of_every_opened_row(rows: Household) -> None:
    """Check: whatever kind of row it is."""
    listed = page()._read_grid_rows(*LIST_STATE)
    assert len(listed) > 15
    for row in listed:
        assert opened_row.lines_for(row)[-1] == "delete"


# --- Opening, deleting, Undo ------------------------------------------------------


def test_delete_one_row_and_undo(rows: Household) -> None:
    """Check: through the page."""
    is_open, title, _, asked, problem, message = page().open_delete_for_row(
        click_on(rows.plain)
    )
    assert (is_open, title) == (True, "Delete this transaction?")
    assert (problem, message) == (None, None)
    assert left_out() == set()

    is_open, *_, message, code, undo_class, selected, listed = confirm(asked)
    assert (is_open, message, undo_class, selected) == (False, "Deleted.", "", [])
    assert left_out() == {rows.plain}
    assert rows.plain not in {row["transaction_id"] for row in listed}
    assert text_of(page().refresh_deleted_link(listed)) == "Deleted (1)"

    message, undo_class, listed = page().undo_bulk_category(1, code, *LIST_STATE)
    assert message == "Undone. The transaction is back."
    assert undo_class != "" and left_out() == set()
    assert rows.plain in {row["transaction_id"] for row in listed}
    assert page().refresh_deleted_link(listed) is None
    # Once is enough.
    again = page().undo_bulk_category(1, code, *LIST_STATE)
    assert again[0] == bulk_category_window.NO_UNDO_MESSAGE


def test_delete_ticked_rows_and_undo_exactly_these(rows: Household) -> None:
    """Check: what was deleted before stays deleted."""
    with open_connection() as connection:
        deleted.delete(connection, [rows.monthly], NOW)
    chosen = ticked(rows.plain, rows.sent, rows.refund)
    _, title, _, asked, _, _ = page().open_delete_for_ticked(1, chosen)
    assert title == "Delete 4 transactions?"

    _, *_, message, code, _, _, _ = confirm(asked)
    assert message == "4 transactions deleted."
    gone = {rows.plain, rows.sent, rows.received, rows.refund}
    assert left_out() == gone | {rows.monthly}
    message = page().undo_bulk_category(1, code, *LIST_STATE)[0]
    assert message == "Undone. 4 transactions are back."
    assert left_out() == {rows.monthly}


def test_two_ticked_pieces_are_one_transaction(rows: Household) -> None:
    """Check: a receipt is deleted as a whole, however many pieces are ticked."""
    pieces = [{"transaction_id": rows.receipt, "split_id": one} for one in (1, 2)]
    _, title, _, asked, _, _ = page().open_delete_for_ticked(1, pieces)
    assert title == "Delete this transaction?"
    assert delete_window.read_question(asked)[0] == [rows.receipt]


def test_one_refused_row_deletes_none(rows: Household) -> None:
    """Check: whether it was gone before the window opened or after."""
    chosen = ticked(rows.plain, rows.monthly)
    asked = page().open_delete_for_ticked(1, chosen)[3]
    with open_connection() as connection:
        deleted.delete(connection, [rows.monthly], NOW)

    is_open, _, _, _, problem, *others = confirm(asked)
    assert is_open is True
    assert text_of(problem) != ""
    assert all(one is dash.no_update for one in others)
    assert left_out() == {rows.monthly}

    opened = page().open_delete_for_ticked(1, chosen)
    assert opened[0] is False and text_of(opened[-1]) == text_of(problem)


def test_the_window_asks_again_when_more_would_go(rows: Household) -> None:
    """Check: a transfer that was paired after the window opened is named first."""
    with open_connection() as connection:
        stored = connection.execute("SELECT * FROM transfer_pairs").fetchall()
        # As if the pair were found only later.
        connection.execute("DELETE FROM transfer_pairs")
    asked = page().open_delete_for_row(click_on(rows.sent))[3]
    with open_connection() as connection:
        marks = ",".join("?" * len(stored[0]))
        for pair in stored:
            connection.execute(
                f"INSERT INTO transfer_pairs VALUES ({marks})", tuple(pair)
            )

    is_open, _, content, asked_again, problem, *_ = confirm(asked)
    assert is_open is True and left_out() == set()
    assert "The other half" in text_of(content)
    assert text_of(problem) == deleted.PLAN_CHANGED_MESSAGE
    assert confirm(asked_again)[0] is False
    assert left_out() == {rows.sent, rows.received}


def test_undo_after_restoring_on_the_other_page(rows: Household) -> None:
    """Check: nothing breaks, and the app says that it is back already."""
    code = confirm(page().open_delete_for_row(click_on(rows.plain))[3])[6]
    with open_connection() as connection:
        deleted.restore(connection, [rows.plain], NOW)
    message, undo_class, _ = page().undo_bulk_category(1, code, *LIST_STATE)
    assert message == deleted.NOT_DELETED_MESSAGE
    assert undo_class != ""


def test_undo_restores_what_is_still_deleted(rows: Household) -> None:
    """Check: one of two was restored elsewhere; Undo brings back the other."""
    chosen = ticked(rows.plain, rows.monthly)
    code = confirm(page().open_delete_for_ticked(1, chosen)[3])[6]
    with open_connection() as connection:
        deleted.restore(connection, [rows.plain], NOW)
    message, _, _ = page().undo_bulk_category(1, code, *LIST_STATE)
    assert left_out() == set()
    assert message == "Undone. The transaction is back. 1 was restored before."


def test_the_window_asks_again_when_an_effect_changed(rows: Household) -> None:
    """Check: the same row goes, but its refund was unlinked since."""
    asked = page().open_delete_for_row(click_on(rows.purchase))[3]
    with open_connection() as connection:
        connection.execute(
            "DELETE FROM refund_links WHERE refund_transaction_id = ?", (rows.refund,)
        )
    is_open, _, content, _, problem, *_ = confirm(asked)
    assert is_open is True and left_out() == set()
    assert "refund" not in text_of(content)
    assert text_of(problem) == deleted.PLAN_CHANGED_MESSAGE


def test_a_purchase_with_a_second_refund_is_worded_so(rows: Household) -> None:
    """Check: "in full again" is only said when no refund is left."""
    with open_connection() as connection:
        second = records.add_transaction(
            connection, rows.card, datetime.date(2026, 4, 12), 1000, "USD", "BACK"
        )
        refund_links.link(connection, (second, None), (rows.purchase, None), NOW)
    one = page().open_delete_for_row(click_on(rows.refund))[2]
    assert "(Mar 28) counts without this refund." in text_of(one)
    both = page().open_delete_for_ticked(1, ticked(rows.refund, rows.plain))[2]
    assert "1 purchase counts with fewer refunds." in text_of(both)


def test_the_linked_window_says_that_the_purchase_is_deleted(rows: Household) -> None:
    """Check: no empty window for a refund whose purchase is deleted."""
    with open_connection() as connection:
        deleted.delete(connection, [rows.purchase], NOW)
    click = click_on(rows.refund, "refund")
    is_open, title, body, _, _ = page().open_linked_refund_window(click)
    assert is_open is True and title.startswith("Refund")
    assert text_of(body) == refund_window.DELETED_LINK_TEXT


def test_a_failure_while_saving_is_said(
    rows: Household, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the window stays open with a plain sentence."""
    asked = page().open_delete_for_row(click_on(rows.plain))[3]

    def fail(*_arguments: object, **_named: object) -> None:
        raise sqlite3.OperationalError("invented")

    monkeypatch.setattr(deleted, "delete", fail)
    is_open, _, _, _, problem, *_ = confirm(asked)
    assert is_open is True
    assert text_of(problem) == delete_window.NOT_DELETED_MESSAGE


def test_clicks_elsewhere_and_no_ticks_open_nothing(rows: Household) -> None:
    """Check: the other lines of an opened row are not "Delete"."""
    with pytest.raises(dash.exceptions.PreventUpdate):
        page().open_delete_for_row(click_on(rows.plain, "refund"))
    with pytest.raises(dash.exceptions.PreventUpdate):
        page().open_delete_for_ticked(1, [])
    # The buttons are made anew when the window opens, which is no click.
    with pytest.raises(dash.exceptions.PreventUpdate):
        page().cancel_delete(None)
    assert page().cancel_delete(1) is False


def test_only_transactions_offers_delete_for_ticked_rows() -> None:
    """Check: on Review the line stays as it is."""

    def labels(parts: list) -> list[tuple[str, str]]:
        buttons = [one for one in parts_of(parts) if isinstance(one, dbc.Button)]
        return [(text_of(one), getattr(one, "className", "")) for one in buttons]

    quiet = theme.QUIET_TEXT_BUTTON_CLASS
    with_delete = bulk_category_window.build_line_parts(
        bulk_category_window.TRANSACTIONS, [delete_window.build_ticked_button()]
    )
    assert labels(with_delete)[1:3] == [("Delete", quiet), ("Untick all", quiet)]
    review = bulk_category_window.build_line_parts(bulk_category_window.REVIEW)
    assert [name for name, _ in labels(review)] == [
        "Change category",
        "Untick all",
        "Undo",
    ]


# --- The link and the page --------------------------------------------------------


@pytest.mark.parametrize(
    ("numbers", "wanted"),
    [
        ((0, 0), ""),
        ((3, 0), "Deleted (3)"),
        ((3, 1), "Deleted (3) · 1 left out by itself"),
        ((3, 2), "Deleted (3) · 2 left out by themselves"),
    ],
)
def test_the_link_is_there_only_when_it_is_needed(
    numbers: tuple[int, int], wanted: str
) -> None:
    """Check: the link is there only when it is needed."""
    link = deleted_view.build_link(numbers)
    assert text_of(link) == wanted
    assert link is None or link.href == "/deleted"


def lines_of(body: object) -> list[list[str]]:
    """Helper: the words of each line of the table, without its headings."""
    lines = [one for one in parts_of(body) if type(one).__name__ == "Tr"][1:]
    return [[text_of(cell) for cell in line.children] for line in lines]


def left(number: int, text: str, cents: int, **more: object) -> LeftOutRow:
    """Helper: an invented row that is left out."""
    values = {
        "txn_date": "2026-03-03",
        "account_name": "Ana Card",
        "currency": "USD",
        "left_out_at": "2026-03-06T10:00:00",
        "method_label": "CSV",
        "copy_of": None,
    }
    return LeftOutRow(number, description=text, amount_cents=cents, **values | more)


def test_the_page_draws_the_groups_of_the_approved_picture() -> None:
    """Check: picture 4 line by line."""
    copy = {"left_out_at": "2026-03-05T10:00:00", "method_label": "SimpleFIN"}
    groups = [
        DeletedGroup(
            (left(1, "Invented Grocer", -8420),),
            (left(2, "INVENTED GROCER", -8420, copy_of=1, **copy),),
        ),
        DeletedGroup(
            (
                left(3, "To Ben", -30000, account_name="Ana Checking"),
                left(4, "From Ana", 30000, account_name="Ben Checking"),
            ),
            (),
        ),
        DeletedGroup(
            (), (left(5, "Tram Tickets", -450, copy_of=9),), counts_again=True
        ),
    ]
    body = deleted_view.build_body(groups, TODAY)
    # The account stands under the text too, for a narrow window (`fern.css`).
    assert lines_of(body) == [
        [
            "Mar 3",
            "Invented GrocerAna Card",
            "Ana Card",
            "−$84.20",
            "Mar 6",
            "Restore",
        ],
        [
            "",
            "Came again on Mar 5 by SimpleFIN, left out",
            "",
            "",
            "Count this one",
        ],
        [
            "Mar 3",
            "To BenAna Checking",
            "Ana Checking",
            "−$300.00",
            "Mar 6",
            "Restore both",
        ],
        ["Mar 3", "From AnaBen Checking", "Ben Checking", "$300.00", "Mar 6", ""],
        [
            "Mar 3",
            "Tram Tickets · Copy of a row that countsAna Card",
            "Ana Card",
            "−$4.50",
            "Mar 6",
            "Count this one",
        ],
    ]


def test_the_page_restores_and_says_when_nothing_is_left(rows: Household) -> None:
    """Check: with a transfer; one press brings both halves back."""
    with open_connection() as connection:
        deleted.delete(connection, [rows.sent], NOW)
    assert len(lines_of(page("deleted").layout())) == 2

    with open_connection() as connection:
        message = page("deleted")._do(connection, deleted_view.RESTORE_TYPE, rows.sent)
    assert text_of(message) == "Restored."
    assert left_out() == set()
    assert "Nothing is deleted." in text_of(page("deleted").layout())

    # A second window that still shows the old list.
    with open_connection() as connection:
        message = page("deleted")._do(connection, deleted_view.RESTORE_TYPE, rows.sent)
    assert text_of(message) == deleted.NOT_DELETED_MESSAGE


def test_the_page_counts_a_copy(rows: Household) -> None:
    """Check: through the page's button."""
    with open_connection() as connection:
        deleted.delete(connection, [rows.known_shop], NOW)
        # The bank exports the same purchase again, two days later.
        again = capital_one_card_file([("2026-07-17", "TILE WORKSHOP", "33.00", "")])
        result = uploads.load_upload(connection, rows.card, "again.csv", again, NOW)
        assert result.left_out_as_deleted == 1
        (group,) = deleted_list.list_deleted(connection)
        (copy,) = group.copies
        assert "Came again on Dec 26 by CSV" in text_of(page("deleted").layout())
        message = page("deleted")._do(
            connection, deleted_view.COUNT_TYPE, copy.transaction_id
        )
        (group,) = deleted_list.list_deleted(connection)
    assert text_of(message) == "It counts now."
    assert group.copies == () and left_out() == {rows.known_shop}


# --- Upload, sync and Duplicates --------------------------------------------------


def loaded(count: int) -> uploads.LoadResult:
    """Helper: a load that left this many rows out as deleted."""
    return uploads.LoadResult(
        upload_id=1,
        first_date=TODAY,
        last_date=TODAY,
        rows_added=4,
        duplicates_skipped=0,
        pending_skipped=0,
        gap_warning=None,
        left_out_as_deleted=count,
    )


ONE_LEFT_OUT = "1 row left out: it looks like one you deleted. See it"
TWO_LEFT_OUT = "2 rows left out: they look like ones you deleted. See them"


@pytest.mark.parametrize(("count", "said"), [(1, ONE_LEFT_OUT), (2, TWO_LEFT_OUT)])
def test_an_upload_and_a_sync_say_what_they_left_out(count: int, said: str) -> None:
    """Check: with a link to the page."""
    alert = upload_area.loaded_alert(loaded(count))
    assert text_of(alert).startswith("Added 4 rows.") and text_of(alert).endswith(said)

    results = [
        runner.AccountSyncResult(
            1, "Card one", "simplefin", "done", None, loaded(count), None
        ),
        runner.AccountSyncResult(2, "Card two", "simplefin", "skipped", "", None, None),
    ]
    report = runner.SyncReport(1, None, results, {})
    box = sync_area.build_result(
        status.describe_report(report), status.count_left_out(report)
    )
    assert text_of(box) == said
    for shown in (alert, box):
        (link,) = [one for one in parts_of(shown) if hasattr(one, "href")]
        assert link.href == "/deleted"


def test_nothing_left_out_says_nothing_more() -> None:
    """Check: the messages stay as they were."""
    said = text_of(upload_area.loaded_alert(loaded(0)))
    assert said == upload_area.upload_summary(loaded(0))
    assert sync_area.build_result([], 0) is None


def test_a_decided_pair_shows_which_side_is_deleted(rows: Household) -> None:
    """Check: the word on that side and no Undo; after Restore, Undo is back."""
    with open_connection() as connection:
        kept, synced = insert_cross_source_pair(
            connection, rows.card, -450, "2026-10-01", "2026-10-03"
        )
        connection.execute(
            "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
            " found_at, status, status_changed_at)"
            " VALUES (?, ?, '2026-10-30T09:00:00', 'confirmed', '2026-10-30T09:00:00')",
            (synced, kept),
        )
        deleted.delete(connection, [kept], NOW)
        (pair,) = duplicate_pairs.list_pairs(connection, ("confirmed",))
        (line,) = lines_of(duplicates_view.pair_table([pair], False, TODAY))
        assert line[2:4] == ["Oct 1Deleted", "Oct 3"]
        assert line[-1] == ""

        deleted.restore(connection, [kept], NOW)
        (pair,) = duplicate_pairs.list_pairs(connection, ("confirmed",))
        (line,) = lines_of(duplicates_view.pair_table([pair], False, TODAY))
        assert line[2:4] == ["Oct 1", "Oct 3"] and line[-1] == "Undo"
