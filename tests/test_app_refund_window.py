"""Tests for the refund windows on Transactions, through its callbacks.

No browser: a test calls the page's functions with what the browser would send. All data
is invented.
"""

import datetime
import functools
import sqlite3
import sys
from types import SimpleNamespace

import dash
import pytest
from conftest import effective_row, seed_test_categories, store_rates
from dash.exceptions import PreventUpdate
from household import TWO
from stored_marks import store_mark

from app.components import link_picker_view, refund_callbacks
from app.components import refund_window as view
from app.components.filter_bar import default_settings
from app.components.transactions_grid import GRID_ID, transaction_rows
from app.database import open_connection
from finance import (
    items,
    queries,
    records,
    refund_links,
    refund_suggestions,
    rules,
    splits,
)

MARCH = datetime.date(2025, 3, 12)
APRIL = datetime.date(2025, 4, 2)
NOVEMBER = datetime.date(2026, 11, 5)
SETTINGS = default_settings([2025, 2026], NOVEMBER)
# The filters that every "read the list again" gets: search, Show, narrowing, group.
LIST_STATE = (SETTINGS, None, "all", None, None)
SHOP = "EXAMPLE SHOES"


@pytest.fixture
def accounts(data_page: object, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """A credit card and a checking account in the pages' own database.

    The window's "an earlier year" depends on today, so today is always in 2026 here.
    """
    in_2026 = functools.partial(refund_links.preview_link, today=NOVEMBER)
    monkeypatch.setattr(refund_links, "preview_link", in_2026)
    with open_connection() as connection:
        seed_test_categories(connection)
        return {
            name: records.add_account(
                connection, name, "Test Bank", "p1", "USD", account_type=kind
            )
            for name, kind in (("Card", "credit_card"), ("Checking", "checking"))
        }


def add(
    account: int,
    when: datetime.date,
    cents: int,
    category: str | None = None,
    text: str = SHOP,
) -> int:
    """Helper: one invented row in the pages' own database."""
    with open_connection() as connection:
        row_id = records.add_transaction(connection, account, when, cents, "USD", text)
        if category is not None:
            records.set_override(connection, row_id, category=category)
        return row_id


def page() -> object:
    """Helper: the Transactions page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.transactions"]["module"]]


def cell(row_key: object, line: str = "refund") -> dict:
    """Helper: a click on the Refund line (or the Item line) of an opened row."""
    return {"rowId": str(row_key), "colId": "arrow", "value": line}


def pressed(monkeypatch: pytest.MonkeyPatch, component_id: object) -> None:
    """Helper: say which component started the next callback."""
    context = SimpleNamespace(triggered_id=component_id)
    monkeypatch.setattr(page(), "ctx", context)


def open_window(monkeypatch: pytest.MonkeyPatch, row_key: object) -> dict:
    """Helper: click a row's cell; gives what the refund window opens with."""
    pressed(monkeypatch, GRID_ID)
    names = ("is_open", "title", "options", "chosen", "choice", "picker", "search")
    names += ("results", "selected", "link_off", "refund", "currency")
    values = page().open_refund_window(cell(row_key), None, SETTINGS)
    return dict(zip(names, values, strict=True))


def shown(row_key: object, chosen: str | None, options: list[dict]) -> tuple:
    """Helper: the lines of a purchase as text, and whether Link can be pressed."""
    values = refund_callbacks.show_purchase(
        chosen, options, True, str(row_key), SETTINGS["currency"]
    )
    purchase, changes, link_off, link_value, message = values
    return texts(purchase), texts(changes), link_off, link_value, texts(message)


def texts(node: object) -> list[str]:
    """Helper: every piece of text inside a component, in order."""
    if node is None:
        return []
    if isinstance(node, list | tuple):
        return [text for child in node for text in texts(child)]
    if isinstance(node, str):
        return [node]
    return texts(getattr(node, "children", None))


def label_of(row_id: int, split_id: int | None = None) -> str:
    """Helper: what the Refund line says, or the Item line on a row without one."""
    with open_connection() as connection:
        frame = queries.get_effective_row(connection, row_id, split_id)
        likely = refund_suggestions.find_for_rows(connection, frame.to_dict("records"))
    row = transaction_rows(frame, suggestions=likely, household=TWO)[0]
    return row["refund_line"] or row["item_line"]


def test_two_clicks_accept_a_suggestion(accounts, monkeypatch) -> None:
    """Check: the whole way, from the cell to the linked rows."""
    purchase = add(accounts["Card"], MARCH, -12000, "shopping")
    earlier = add(accounts["Card"], APRIL, 4000)
    with open_connection() as connection:
        refund_links.link(connection, (earlier, None), (purchase, None))
    refund = add(accounts["Card"], datetime.date(2026, 3, 5), 4000, "misc")
    assert label_of(refund) == "Refund of 2025-03-12?"

    # Click one: the window shows everything, and has stored nothing.
    window = open_window(monkeypatch, refund)
    assert window["is_open"]
    assert window["title"] == f"Refund 40.00 USD · 5 Mar 2026 · {SHOP}"
    assert (window["chosen"], window["link_off"]) == (str(purchase), True)
    assert window["choice"] == window["picker"] == view.HIDDEN_CLASS
    bought, changes, link_off, link_value, message = shown(
        refund, window["chosen"], window["options"]
    )
    assert bought == [
        "Likely purchase",
        f"12 Mar 2025 · Card · {SHOP} · -120.00 USD",
        "Same shop, bigger amount. Left after earlier refunds: 80.00 USD.",
    ]
    assert changes == [
        "If you link them, an earlier year changes (2025):",
        *("March 2025", "shopping", "spending", "-40.00 USD"),
        *("March 2026", "misc", "spending", "+40.00 USD"),
    ]
    assert (link_off, message) == (False, [])
    assert view.read_link_value(link_value)[0] == str(purchase)

    # Click two: Link.
    pressed(monkeypatch, view.LINK_ID)
    is_open, _refusal, note, rows = page().save_refund_window(
        1, None, link_value, str(refund), "USD", *LIST_STATE
    )
    assert (is_open, texts(note)) == (False, [view.LINKED_MESSAGE])
    assert rows is not dash.no_update
    assert label_of(refund) == "Refund of 2025-03-12"
    assert label_of(purchase) == "2 refunds"


def test_without_a_suggestion_the_window_opens_on_the_list(
    accounts, monkeypatch
) -> None:
    """Check: the nearest amount first; a pick shows its own lines before Link."""
    far = add(accounts["Card"], MARCH, -9000, "shopping", "OTHER SHOP")
    near = add(accounts["Card"], MARCH, -4100, "shopping", "THIRD SHOP")
    refund = add(accounts["Card"], NOVEMBER, 4000, "misc")
    assert label_of(refund) == "Link to Purchase"

    window = open_window(monkeypatch, refund)
    assert (window["options"], window["chosen"]) == ([], None)
    assert [row["row_key"] for row in window["results"]] == [
        f"row-{near}",
        f"row-{far}",
    ]
    assert shown(refund, None, [])[2] is True

    options, chosen, question = refund_callbacks.pick_purchase(
        [{"row_key": f"row-{far}"}], str(refund)
    )
    assert (chosen, question) == (str(far), view.HIDDEN_CLASS)
    bought, changes, link_off, _value, _message = shown(refund, chosen, options)
    assert bought[0] == "Purchase"
    assert bought[2] == view.NOTHING_BACK_YET
    assert "-40.00 USD" in changes
    assert link_off is False


def test_pick_another_empties_the_window(accounts, monkeypatch) -> None:
    """Check: the suggestion goes, the list comes, and Link is off again."""
    purchase = add(accounts["Card"], MARCH, -4000)
    refund = add(accounts["Card"], APRIL, 4000)
    picker, rows, options, chosen, _question = refund_callbacks.pick_another(
        1, None, str(refund)
    )
    assert picker != view.HIDDEN_CLASS
    assert [row["row_key"] for row in rows] == [f"row-{purchase}"]
    assert shown(refund, chosen, options)[2:4] == (True, None)
    # Typing filters the list; while the list is hidden nothing is searched.
    assert refund_callbacks.search_purchases("no such words", "mb-3", str(refund)) == []
    with pytest.raises(PreventUpdate):
        refund_callbacks.search_purchases("", view.HIDDEN_CLASS, str(refund))


def test_no_purchase_is_remembered(accounts, monkeypatch) -> None:
    """Check: the cell stops asking and the click opens the list."""
    add(accounts["Card"], MARCH, -4000)
    refund = add(accounts["Card"], APRIL, 4000)
    pressed(monkeypatch, view.NO_PURCHASE_ID)
    result = page().save_refund_window(None, 1, None, str(refund), "USD", *LIST_STATE)
    assert result[0] is False
    assert texts(result[2]) == [view.NO_PURCHASE_MESSAGE]
    assert label_of(refund) == "Link to Purchase"
    assert open_window(monkeypatch, refund)["chosen"] is None


def test_a_refund_that_is_too_big_is_warned_about(accounts, monkeypatch) -> None:
    """Check: the warning shows, and Link still works."""
    purchase = add(accounts["Card"], MARCH, -10000, "shopping")
    refund = add(accounts["Card"], APRIL, 10500, "shopping")
    window = open_window(monkeypatch, refund)
    assert window["chosen"] == str(purchase)
    _bought, changes, link_off, _value, _message = shown(
        refund, window["chosen"], window["options"]
    )
    assert changes[0] == "This is 5.00 USD more than what is left."
    assert link_off is False


def test_the_window_names_the_other_person(accounts, monkeypatch) -> None:
    """Check: said before Link, and with each kind of change."""
    purchase = add(accounts["Card"], MARCH, -4000, "shopping")
    refund = add(accounts["Card"], datetime.date(2025, 3, 20), 4000, "shopping")
    options = [{"label": "", "value": str(purchase)}]

    def lines(field: str, person: str) -> list[str]:
        """Helper: change the refund's person, and read the window again."""
        with open_connection() as connection:
            records.save_correction(connection, refund, None, field, person)
        return shown(refund, str(purchase), options)[1]

    assert shown(refund, str(purchase), options)[1] == [view.NO_FIGURE_CHANGES]
    nothing_moves = "If you link them, no month and no category changes."
    assert lines("paid_by", "p2") == [
        nothing_moves,
        "Counts under Kira instead of Lennox.",
    ]
    assert lines("funded_by", "p1") == [
        nothing_moves,
        "Paid by: counts under Kira instead of Lennox.",
    ]
    lines("paid_by", "p1")
    assert lines("funded_by", "p2") == [
        nothing_moves,
        "Funded by: counts under Kira instead of Lennox.",
    ]

    # With another category as well, the heading does not say "only the category".
    with open_connection() as connection:
        records.set_override(connection, refund, category="misc")
    both = shown(refund, str(purchase), options)[1]
    assert both[0] == "If you link them, an earlier year changes (2025):"
    assert both[-1] == "Funded by: counts under Kira instead of Lennox."


def test_only_the_category_is_not_said_when_the_person_changes(accounts) -> None:
    """Check: a heading that would contradict the line about the person."""
    purchase = add(accounts["Card"], datetime.date(2026, 10, 1), -4000, "shopping")
    refund = add(accounts["Card"], datetime.date(2026, 10, 9), 4000, "misc")
    options = [{"label": "", "value": str(purchase)}]
    heading = shown(refund, str(purchase), options)[1][0]
    assert heading == "If you link them, only the category changes:"
    with open_connection() as connection:
        records.save_correction(connection, refund, None, "paid_by", "p2")
    assert shown(refund, str(purchase), options)[1][0] == "If you link them:"


@pytest.mark.parametrize("more", ["income", "personal"])
def test_only_the_category_is_not_said_when_more_changes(accounts, more) -> None:
    """Check: income that goes down, or a shared purchase that is personal."""
    october = datetime.date(2026, 10, 1)
    purchase = add(accounts["Card"], october, -4000, "shopping")
    account = accounts["Checking" if more == "income" else "Card"]
    refund = add(account, october, 4000)
    if more == "personal":
        with open_connection() as connection:
            store_mark(connection, purchase, None, "personal")
    options = [{"label": "", "value": str(purchase)}]
    assert shown(refund, str(purchase), options)[1][0] == "If you link them:"


def test_nothing_left_is_never_below_zero(accounts) -> None:
    """Check: 45.00 came back of 40.00; the sentence and the warning agree."""
    purchase = add(accounts["Card"], MARCH, -4000)
    first = add(accounts["Card"], APRIL, 4500)
    with open_connection() as connection:
        refund_links.link(connection, (first, None), (purchase, None))
    refund = add(accounts["Card"], APRIL, 1000)
    options = [{"label": "", "value": str(purchase)}]
    bought, changes, *_ = shown(refund, str(purchase), options)
    assert bought[2].endswith("Left after earlier refunds: 0.00 USD.")
    assert changes[0] == "This is 10.00 USD more than what is left."


def test_cancel_is_white_in_both_windows() -> None:
    """Check: only Link is a filled button; Cancel is an outlined one."""
    windows = {
        view.CANCEL_ID: view.build_refund_window(),
        link_picker_view.CANCEL_ID: link_picker_view.build_link_window(),
    }
    for cancel_id, window in windows.items():
        buttons = {button.id: button for button in window.children[-1].children[:4]}
        assert buttons[cancel_id].outline is True


def test_what_came_back_of_a_receipt(accounts, monkeypatch) -> None:
    """Check: the whole receipt and each piece, and the lines follow the choice."""
    receipt = add(accounts["Card"], MARCH, -10000)
    with open_connection() as connection:
        first, second = splits.split_transaction(
            connection,
            receipt,
            [
                splits.SplitPiece(-6000, "groceries"),
                splits.SplitPiece(-4000, "household", notes="lamp"),
            ],
        )
    refund = add(accounts["Card"], APRIL, 3333, "misc")
    window = open_window(monkeypatch, refund)
    assert window["choice"] != view.HIDDEN_CLASS
    assert window["options"] == [
        {"label": "The whole receipt · -100.00 USD", "value": str(receipt)},
        {"label": "groceries · -60.00 USD", "value": f"{receipt}-{first}"},
        {"label": "household · -40.00 USD · lamp", "value": f"{receipt}-{second}"},
    ]
    whole = shown(refund, str(receipt), window["options"])
    assert {"-20.00 USD", "-13.33 USD"} <= set(whole[1])
    lamp = shown(refund, f"{receipt}-{second}", window["options"])
    assert "-33.33 USD" in lamp[1]

    pressed(monkeypatch, view.LINK_ID)
    page().save_refund_window(1, None, whole[3], str(refund), "USD", *LIST_STATE)
    with open_connection() as connection:
        parts = [
            row
            for row in queries.get_effective_transactions(connection)
            if row["transaction_id"] == refund
        ]
    assert [part["amount_cents"] for part in parts] == [2000, 1333]
    body = page().open_linked_refund_window(cell(f"{refund}-{parts[0]['split_id']}"))[2]
    assert view.SHARED_TEXT in texts(body)
    assert view.SHARED_APART_TEXT not in texts(body)

    # A part with something set by hand: the window says that it stays broken up.
    part_id = parts[0]["split_id"]
    with open_connection() as connection:
        connection.execute(
            "UPDATE transaction_splits SET for_whom = 'personal' WHERE split_id = ?",
            (part_id,),
        )
    body = page().open_linked_refund_window(cell(f"{refund}-{part_id}"))[2]
    assert view.SHARED_APART_TEXT in texts(body)
    assert view.SHARED_TEXT not in texts(body)


def test_cash_back_on_a_receipt_is_not_what_was_bought(accounts, monkeypatch) -> None:
    """Check: a transfer piece is left out of the cost, so nothing seems refunded."""
    receipt = add(accounts["Card"], MARCH, -10000)
    with open_connection() as connection:
        pieces = [splits.SplitPiece(-8000), splits.SplitPiece(-2000, "transfer")]
        splits.split_transaction(connection, receipt, pieces)
    refund = add(accounts["Card"], APRIL, 3000)
    window = open_window(monkeypatch, refund)
    assert window["options"][0]["label"] == "The whole receipt · -80.00 USD"
    bought = shown(refund, window["chosen"], window["options"])[0]
    assert bought[2] == f"Same shop, bigger amount. {view.NOTHING_BACK_YET}"


def test_a_refund_that_is_a_piece_must_choose_a_piece(accounts, monkeypatch) -> None:
    """Check: the whole receipt is not offered, and Link waits for the choice."""
    receipt = add(accounts["Card"], MARCH, -10000)
    refund = add(accounts["Card"], APRIL, 11000)
    with open_connection() as connection:
        splits.split_transaction(
            connection, receipt, [splits.SplitPiece(-6000), splits.SplitPiece(-4000)]
        )
        piece, _rest = splits.split_transaction(
            connection, refund, [splits.SplitPiece(10000), splits.SplitPiece(1000)]
        )
    key = f"{refund}-{piece}"
    window = open_window(monkeypatch, key)
    assert (len(window["options"]), window["chosen"]) == (2, None)
    bought, changes, link_off, value, _message = shown(key, None, window["options"])
    assert bought[0] == "Likely purchase"
    assert (changes, link_off, value) == ([], True, None)


def test_a_refusal_stays_in_the_window(accounts, monkeypatch) -> None:
    """Check: two windows were open: the second Link changes nothing and says why."""
    purchase = add(accounts["Card"], MARCH, -4000)
    other = add(accounts["Card"], MARCH, -4000)
    refund = add(accounts["Card"], APRIL, 4000)
    with open_connection() as connection:
        refund_links.link(connection, (refund, None), (other, None))
    pressed(monkeypatch, view.LINK_ID)
    is_open, refusal, note, rows = page().save_refund_window(
        1, None, str(purchase), str(refund), "USD", *LIST_STATE
    )
    assert is_open is True
    assert texts(refusal) == [refund_links.ALREADY_LINKED_MESSAGE]
    assert note is rows is dash.no_update
    assert label_of(purchase) == "Link to Income"

    # The lines say it as well, before anybody presses Link.
    options = [{"label": "", "value": str(purchase)}]
    assert shown(refund, str(purchase), options)[2:] == (
        True,
        None,
        [refund_links.ALREADY_LINKED_MESSAGE],
    )
    # Link without anything chosen does nothing.
    with pytest.raises(PreventUpdate):
        page().save_refund_window(1, None, None, str(refund), "USD", *LIST_STATE)
    with pytest.raises(PreventUpdate):
        open_window(monkeypatch, 999)


def test_which_window_a_cell_opens(accounts, monkeypatch) -> None:
    """Check: money in that may or may not have a purchase."""
    wages = add(accounts["Checking"], NOVEMBER, 500000, None, "EXAMPLE WAGES")
    bought = add(accounts["Checking"], MARCH, -5000, None, "OTHER SHOP")
    likely = add(accounts["Checking"], APRIL, 5000, None, "OTHER SHOP")
    pressed(monkeypatch, GRID_ID)
    assert label_of(wages) == "Link to Purchase"
    assert label_of(likely) == "Refund of 2025-03-12?"

    with pytest.raises(PreventUpdate):
        page().open_refund_window(cell(wages), None, SETTINGS)
    resale = page().open_link_window(cell(wages, "item"), None, None, None)
    assert (resale[0], resale[1]) == (True, "Link to Purchase")
    assert resale[-1] != link_picker_view.HIDDEN_CLASS
    # From money out, "This is a refund instead" is not there.
    out = page().open_link_window(cell(bought, "item"), None, None, None)
    assert out[-1] == link_picker_view.HIDDEN_CLASS

    assert page().open_refund_window(cell(likely), None, SETTINGS)[0] is True
    with pytest.raises(PreventUpdate):
        page().open_link_window(cell(likely), None, None, None)

    # The two small links go from one window to the other.
    pressed(monkeypatch, link_picker_view.REFUND_INSTEAD_ID)
    instead = page().open_refund_window(cell(wages), 1, SETTINGS)
    assert (instead[0], len(instead[7])) == (True, 1)
    pressed(monkeypatch, view.SOLD_ID)
    assert page().open_link_window(cell(likely), None, 1, None)[0] is True
    assert page().close_refund_windows(None, 1, None) == (False, False)
    assert page().close_link_windows(None, None, 1) == (False, False)


def test_the_linked_window_from_both_sides(accounts, monkeypatch) -> None:
    """Check: what a linked refund shows, and Unlink from the purchase."""
    purchase = add(accounts["Card"], MARCH, -12000, "shopping")
    first = add(accounts["Card"], APRIL, 4000)
    second = add(accounts["Card"], NOVEMBER, 4000)
    with open_connection() as connection:
        refund_links.link(connection, (first, None), (purchase, None))
        link_id = refund_links.link(connection, (second, None), (purchase, None))

    is_open, title, body, income, _ = page().open_linked_refund_window(cell(purchase))
    assert (is_open, title) == (True, f"Purchase -120.00 USD · 12 Mar 2025 · {SHOP}")
    assert texts(body) == [
        *("40.00 USD came back on 2 Apr 2025", "Unlink"),
        *("40.00 USD came back on 5 Nov 2026", "Unlink"),
        "Counts as 40.00 USD in shopping, March 2025.",
    ]
    assert income != view.HIDDEN_CLASS
    _, title, body, income, _ = page().open_linked_refund_window(cell(second))
    assert title.startswith("Refund 40.00 USD")
    assert texts(body)[0] == f"12 Mar 2025 · Card · {SHOP} · -120.00 USD"
    assert income == view.HIDDEN_CLASS

    pressed(monkeypatch, {"type": view.UNLINK_BUTTON_TYPE, "link": link_id})
    # The buttons were only just drawn: nobody clicked.
    with pytest.raises(PreventUpdate):
        page().unlink_refund([None, None], *LIST_STATE)
    is_open, _refusal, note, _rows = page().unlink_refund([None, 1], *LIST_STATE)
    assert (is_open, texts(note)) == (False, [view.UNLINKED_MESSAGE])
    assert label_of(purchase) == "Refunded 2025-04-02"
    # Pressed again in a second window: refused there.
    again = page().unlink_refund([None, 1], *LIST_STATE)
    assert (again[0], texts(again[1])) == (True, [refund_links.LINK_GONE_MESSAGE])


def test_a_link_on_hold_says_why(accounts, monkeypatch) -> None:
    """Check: the first table, a row that became a transfer later."""
    purchase = add(accounts["Card"], MARCH, -4000, "shopping")
    refund = add(accounts["Card"], APRIL, 4000, None, "BACK AGAIN")
    with open_connection() as connection:
        refund_links.link(connection, (refund, None), (purchase, None))
        rules.add_rule(connection, "BACK AGAIN", "transfer")
    assert label_of(refund) == "Refund of 2025-03-12 (on hold)"
    body = page().open_linked_refund_window(cell(refund))[2]
    assert texts(body)[-1] == view.ON_HOLD_TEXT


def test_an_items_refunded_purchase_keeps_its_item_window(
    accounts, monkeypatch
) -> None:
    """Check: the Item line still opens the item window after a refund."""
    purchase = add(accounts["Card"], MARCH, -4000)
    refund = add(accounts["Card"], APRIL, 1000)
    with open_connection() as connection:
        van = items.add_item(connection, "Van")
        items.link_transaction(connection, purchase, van, items.PURCHASE)
        refund_links.link(connection, (refund, None), (purchase, None))
    assert label_of(purchase) == "Refunded 2025-04-02"
    pressed(monkeypatch, GRID_ID)
    assert page().open_link_window(cell(purchase, "item"), None, None, None)[7] is True


def test_editing_an_inherited_cell_puts_it_back(accounts) -> None:
    """Check: on the screen, and that a purchase's edit reloads the list."""
    purchase = add(accounts["Card"], MARCH, -4000, "shopping")
    refund = add(accounts["Card"], APRIL, 4000)
    with open_connection() as connection:
        refund_links.link(connection, (refund, None), (purchase, None))

    def edit(row_id: int, value: str) -> tuple:
        """Send what the grid sends after a category was chosen."""
        data = {"transaction_id": row_id, "split_id": None, "category": value}
        change = {"colId": "category", "oldValue": "shopping", "value": value}
        return page().save_cell_edit([{**change, "data": data}], *LIST_STATE)

    update, messages, rows = edit(refund, "misc")
    assert update["update"][0]["category"] == "shopping"
    assert "follows its purchase" in str(messages[0].children)
    assert rows is dash.no_update

    _update, messages, rows = edit(purchase, "misc")
    assert messages == []
    assert rows is not dash.no_update
    with open_connection() as connection:
        assert effective_row(connection, refund)["category"] == "misc"


def euro_pair(connection: sqlite3.Connection, card: int, cents: int) -> tuple[int, int]:
    """Helper: a euro purchase of 100.00 and a dollar refund."""
    bought = records.add_transaction(connection, card, MARCH, -10000, "EUR", SHOP)
    back = records.add_transaction(connection, card, APRIL, cents, "USD", SHOP)
    return bought, back


def test_amounts_that_were_converted_say_about(accounts) -> None:
    """Check: the first table's "marked about", and a missing rate."""
    with open_connection() as connection:
        bought, back = euro_pair(connection, accounts["Card"], 12000)
    options = [{"label": "", "value": str(bought)}]
    _bought, changes, link_off, *_ = shown(back, str(bought), options)
    # No rate yet: the purchase's own euros cannot be compared with the dollars.
    assert not any("more than what is left" in text for text in changes)
    assert link_off is False

    with open_connection() as connection:
        store_rates(connection, {("2025-04-02", "USD"): 1_100_000})
    changes = shown(back, str(bought), options)[1]
    assert changes[0] == "This is about 9.09 EUR more than what is left."
    with open_connection() as connection:
        refund_links.link(connection, (back, None), (bought, None))
    body = page().open_linked_refund_window(cell(bought))[2]
    assert texts(body)[-1] == (
        "About 9.09 EUR more came back than was paid, in uncategorized, March 2025."
    )


def marked(row_id: int) -> bool:
    """Helper: whether the list would show "Refund?" on this row."""
    with open_connection() as connection:
        frame = queries.get_effective_row(connection, row_id, None)
        likely = refund_suggestions.find_for_rows(connection, frame.to_dict("records"))
    return transaction_rows(frame, suggestions=likely, household=TWO)[0][
        "likely_refund"
    ]


@pytest.mark.parametrize("answer", ["link", "no purchase"])
def test_the_refund_mark_goes_once_it_is_answered(
    accounts, monkeypatch, answer
) -> None:
    """Check: gone after Link and after "No purchase"."""
    purchase = add(accounts["Card"], MARCH, -4000, "shopping")
    refund = add(accounts["Card"], APRIL, 4000)
    assert marked(refund) is True

    if answer == "link":
        with open_connection() as connection:
            refund_links.link(connection, (refund, None), (purchase, None))
    else:
        pressed(monkeypatch, view.NO_PURCHASE_ID)
        page().save_refund_window(None, 1, None, str(refund), "USD", *LIST_STATE)

    assert marked(refund) is False
