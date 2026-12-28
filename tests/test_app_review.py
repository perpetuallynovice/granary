"""Tests for the list on the Review page (invented data only; no browser).

A test calls the page's functions with what the browser would send. What the browser
itself does is checked in `test_app_review_browser.py`.
"""

import ast
import datetime
import sys
from dataclasses import asdict, replace
from pathlib import Path

import dash
import pytest
from conftest import TEST_DATE, effective_row, seed_test_categories
from dash.exceptions import PreventUpdate

from app.components import review_actions, review_session, review_text, review_view
from app.components.review_view import ReviewView
from app.database import open_connection
from finance import category_jobs, claude_suggestions, records, rules
from finance.category_jobs import JobRun
from finance.review_queue import LikelyPurchase, ReviewRow, Suggestion

REVIEW_PAGE = Path(__file__).resolve().parent.parent / "app" / "pages" / "review.py"
TAB = "invented tab"
THE_LIST = ReviewView()

CLAUDE_ROW = ReviewRow(
    row=(7, None),
    row_key="7",
    piece_number=None,
    piece_count=None,
    txn_date="2026-12-16",
    description="KUESTENMARKT 4471",
    amount_cents=-3820,
    currency="EUR",
    converted_cents=-4100,
    place_name="Lisbon",
    account_name="L Town Giro",
    notes=None,
    category="uncategorized",
    extra_categories=(),
    is_own_decision=False,
    is_delayed=False,
    suggestion=Suggestion("Groceries", "claude"),
    reason="none",
    rule_pattern=None,
    claude_note="Probably a supermarket",
    how_decided="Same shop as two rows filed as Groceries.",
    claude_clue="name",
)


def draw(view: ReviewView = THE_LIST, tab: str | None = TAB) -> object:
    """Helper: the page's body, as the browser gets it for this tab."""
    return page().draw_page(tab, asdict(view))


def page() -> object:
    """Helper: the Review page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.review"]["module"]]


def find(component: object, component_id: str) -> object:
    """Helper: the one component with this ID, or None."""
    if isinstance(component, list | tuple):
        found = [find(child, component_id) for child in component]
        return next((one for one in found if one is not None), None)
    if getattr(component, "id", None) == component_id:
        return component
    children = getattr(component, "children", None)
    return None if children is None else find(children, component_id)


def text_of(component: object) -> str:
    """Helper: every word in a component, one space apart."""
    if component is None:
        return ""
    if isinstance(component, list | tuple):
        return " ".join(filter(None, (text_of(child) for child in component)))
    if hasattr(component, "to_plotly_json"):
        own = [getattr(component, "label", None), getattr(component, "children", None)]
        return " ".join(filter(None, (text_of(part) for part in own)))
    return str(component)


@pytest.fixture
def household(data_page: object) -> dict[str, int]:
    """Three waiting rows: Claude's suggestion, a rule's, and none at all."""
    review_session._tabs.clear()
    with open_connection() as connection:
        seed_test_categories(connection)
        account = records.add_account(connection, "Card", "Test Bank", "p1", "USD")
        rules.add_rule(connection, "HARBOUR", "gifts", needs_review=True)
        ids = {}
        for number, name in enumerate(("ODD CAFE", "HARBOUR SHOP", "NOBODY KNOWS")):
            day = TEST_DATE - datetime.timedelta(days=number)
            ids[name] = records.add_transaction(
                connection, account, day, -1000 - number, "USD", name
            )
        claude_suggestions.save_claude_suggestion(
            connection,
            str(ids["ODD CAFE"]),
            "dining",
            "Invented cafe",
            False,
            "name",
            "Invented reason",
        )
    return ids


def rows_now(view: ReviewView = THE_LIST) -> list[dict]:
    """Helper: the rows the list shows."""
    return find(draw(view), review_view.GRID_ID).rowData


def answer(result: tuple) -> dict:
    """Helper: the answers of `list_again`, by name."""
    names = "heading own rows ticks refusal done undo undo_class".split()
    return dict(zip(names, result[: len(names)], strict=True))


def category_of(row_id: int) -> tuple[str, str]:
    """Helper: a row's category now and what decided it."""
    with open_connection() as connection:
        row = effective_row(connection, row_id)
    return row["category"], row["category_source"]


# --- The address ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "view"),
    [
        ({}, ReviewView()),
        ({"show": "money-in", "own": "1"}, ReviewView("money-in", True)),
        ({"show": "refunds", "view": "cards"}, ReviewView("refunds", False, True)),
        # The box does not exist on Refunds.
        ({"show": "refunds", "own": "1"}, ReviewView("refunds")),
        # The address of the old Claude list.
        ({"show": "claude"}, ReviewView("all", True)),
        ({"order": "oldest"}, ReviewView(oldest_first=True)),
        ({"order": "newest"}, ReviewView()),
        ({"show": "other", "own": "yes", "view": "x"}, ReviewView()),
    ],
)
def test_the_address_is_read(asked: dict, view: ReviewView) -> None:
    """Check: every value, and an unknown one means the usual choice."""
    assert review_view.view_from_address(**asked) == view


def test_the_address_is_written() -> None:
    """Check: the usual choices are left out."""
    assert ReviewView().address == "/review"
    every = ReviewView("money-in", True, True)
    assert every.address == "/review?show=money-in&own=1&view=cards"
    turned = ReviewView(is_cards=True, oldest_first=True)
    assert turned.address == "/review?view=cards&order=oldest"


# --- When something shows -------------------------------------------------------


def test_each_condition() -> None:
    """Check: each condition for showing something is one named function."""
    assert review_view.can_open_review_mode([CLAUDE_ROW])
    assert not review_view.can_open_review_mode([])
    for show in ("all", "money-in"):
        assert review_view.can_show_own_decisions_box(show)
        assert review_view.can_choose_category(show)
    assert not review_view.can_show_own_decisions_box("refunds")
    assert not review_view.can_choose_category("refunds")
    assert review_view.can_accept_all([{}, {"suggested_category": "misc"}])
    for ticked in (None, [], [{"suggested_category": None}]):
        assert not review_view.can_accept_all(ticked)


# --- Wording --------------------------------------------------------------------


def test_count_text() -> None:
    """Check: the line under the heading, without Claude's own decisions."""
    own = replace(CLAUDE_ROW, is_own_decision=True)
    assert review_view.count_text("all", []) == "Nothing is waiting"
    assert review_view.count_text("all", [CLAUDE_ROW, own]) == (
        "1 waiting for a category"
    )
    assert review_view.count_text("all", [CLAUDE_ROW] * 8) == (
        "8 waiting for a category"
    )
    assert review_view.count_text("refunds", [CLAUDE_ROW] * 3) == (
        "3 refunds have a likely purchase"
    )


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        (
            {},
            "Probably a supermarket. Same shop as two rows filed as Groceries.",
        ),
        (
            {"how_decided": None, "claude_clue": "surrounding_rows"},
            "Probably a supermarket. Claude went by the rows around it.",
        ),
        ({"how_decided": None}, "Probably a supermarket. Claude went by the name."),
        (
            {"how_decided": None, "claude_clue": "note"},
            "Probably a supermarket. Claude went by your note.",
        ),
        (
            {"how_decided": None, "claude_clue": "place"},
            "Probably a supermarket. Claude went by the place and date.",
        ),
        ({"claude_note": None, "how_decided": None, "claude_clue": None}, ""),
    ],
)
def test_claudes_note(changes: dict, text: str) -> None:
    """Check: both texts, or a sentence from the older clue."""
    assert review_text.claude_text(replace(CLAUDE_ROW, **changes)) == text


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({}, "No category"),
        ({"reason": "monthly"}, "Monthly charge"),
        (
            {
                "reason": "rule",
                "rule_pattern": "HARBOUR",
                "suggestion": Suggestion("Home goods", "rule"),
            },
            "Your rule HARBOUR asks for review",
        ),
        (
            {
                "reason": "rule",
                "rule_pattern": "HARBOUR",
                "suggestion": Suggestion("Groceries", "claude", other="Home goods"),
            },
            "Your rule HARBOUR asks for review and says Home goods",
        ),
        ({"reason": None}, ""),
    ],
)
def test_why_a_row_waits(changes: dict, text: str) -> None:
    """Check: each reason, and the rule's category when Claude's differs."""
    assert review_text.why_text(replace(CLAUDE_ROW, **changes)) == text


# --- The columns and rows -------------------------------------------------------


def test_the_list_has_the_columns_of_the_spec() -> None:
    """Check: in this order; the chosen category goes through a hidden one."""
    columns = review_view.grid_columns("all", ["food"])
    shown = [column["headerName"] for column in columns if not column.get("hide")]
    assert shown == ["Description", "Amount", "Suggestion", "Date", "Location", ""]
    [hidden] = [column for column in columns if column.get("hide")]
    assert hidden["field"] == "chosen_category"
    fields = [column["field"] for column in review_view.grid_columns("refunds", [])]
    assert "chosen_category" not in fields


def test_a_row_has_every_text_ready() -> None:
    """Check: what the browser draws, and the names of the opened row's lines."""
    [row] = review_view.grid_rows([CLAUDE_ROW])
    assert row["amount_cents_display"] == "-38.20 EUR"
    assert row["suggestion"] == row["suggested_category"] == "Groceries"
    assert row["opened_lines"] == "full_text,claude,category,why,account,place,date"
    assert (row["delayed_mark"], row["is_own_decision"]) == ("", False)

    bare = replace(
        CLAUDE_ROW,
        suggestion=None,
        claude_note=None,
        how_decided=None,
        claude_clue=None,
        place_name=None,
        notes="my own words",
        is_delayed=True,
    )
    [row] = review_view.grid_rows([bare])
    assert (row["suggestion"], row["suggested_category"]) == ("No suggestion", None)
    assert row["opened_lines"] == "full_text,category,why,note,account,date"
    assert row["delayed_mark"] == "delayed"


def test_the_plus_one_belongs_to_the_category_shown() -> None:
    """Check: a rule's extras show beside its category, not beside Claude's."""
    ruled = replace(
        CLAUDE_ROW,
        category="gifts",
        extra_categories=("dining",),
        suggestion=Suggestion("gifts", "rule"),
    )
    [row] = review_view.grid_rows([ruled])
    assert (row["extras_count"], row["extras_note"]) == (1, "Also: dining")
    other = replace(ruled, suggestion=Suggestion("misc", "claude", other="gifts"))
    assert review_view.grid_rows([other])[0]["extras_count"] == 0


def test_a_refund_names_its_likely_purchase() -> None:
    """Check: the Suggestion cell on Refunds, and no category line."""
    purchase = LikelyPurchase((3, None), "HARBOUR HARDWARE", "2026-12-03", "x")
    refund = replace(CLAUDE_ROW, suggestion=None, likely_purchase=purchase)
    [row] = review_view.grid_rows([refund])
    assert row["suggestion"] == "HARBOUR HARDWARE, 2026-12-03?"
    assert row["is_purchase"] and "category" not in row["opened_lines"].split(",")


def test_every_part_of_the_old_page_has_its_new_place(household: dict) -> None:
    """Check: nothing the old page showed is lost, line by line."""
    body = draw()
    [row] = [one for one in rows_now() if one["description"] == "ODD CAFE"]
    lines = row["opened_lines"].split(",")
    headings = [c["headerName"] for c in find(body, review_view.GRID_ID).columnDefs]
    # Date, Amount and Description are in the list; Currency is with the amount.
    assert {"Date", "Amount", "Description"} <= set(headings)
    assert row["amount_cents_display"].endswith(" USD")
    # Account, Claude's note, Why and the Category box are in the opened row.
    assert {"account", "claude", "why", "category"} <= set(lines)
    # Suggested and Claude are one column; Group is gone.
    assert "Suggestion" in headings
    assert not {"Suggested", "Claude", "Group", "Why", "Currency"} & set(headings)
    # Accept suggestion, Waiting / Claude, shop memory and its button.
    assert find(body, review_view.ACCEPT_ID).children == "Accept ticked suggestions"
    assert find(body, review_view.OWN_ID).label == (
        "Show what Claude decided on its own"
    )
    assert find(body, review_view.RUN_AGAIN_ID).children == "Run shop memory again"
    assert find(body, review_view.MEMORY_LINE_ID).children
    # The warnings are at the top and stay there in Review Mode.
    for view in (None, "cards"):
        assert find(page().layout(view=view), review_view.WARNINGS_ID) is not None
    # The long explanation is gone.
    assert "These rows wait for a decision" not in text_of(body)
    # "+ add another" is the last choice of the box in the opened row.
    arrow = find(body, review_view.GRID_ID).columnDefs[-1]
    assert arrow["cellRendererParams"]["choices"][-1] == "+ add another"
    # A filter button in each heading, no row of boxes.
    settings = find(body, review_view.GRID_ID).defaultColDef
    assert settings["filter"] and not settings["floatingFilter"]


# --- The page's callbacks -------------------------------------------------------


def test_the_heading_and_the_filters(household: dict) -> None:
    """Check: what Refunds leaves out."""
    body = draw()
    heading = find(body, review_view.HEADING_ID)
    assert text_of(heading.children[0]) == "Review 3 waiting for a category"
    assert heading.children[1].href == "/review?view=cards"
    refunds = draw(ReviewView("refunds"))
    assert "Nothing is waiting" in text_of(refunds)
    # Nothing to review: no way to Review Mode.
    assert len(find(refunds, review_view.HEADING_ID).children) == 1
    assert "rowSelection" not in find(refunds, review_view.GRID_ID).dashGridOptions


def test_the_box_changes_the_address(household: dict) -> None:
    """Check: ticking goes to `own=1`; drawing the page alone goes nowhere."""
    assert page().show_own_decisions(True, asdict(ReviewView())) == "/review?own=1"
    ticked = asdict(ReviewView("money-in", True))
    assert page().show_own_decisions(False, ticked) == "/review?show=money-in"
    with pytest.raises(PreventUpdate):
        page().show_own_decisions(True, ticked)


def test_the_line_and_the_button_follow_the_ticks() -> None:
    """Check: the line and the button follow the ticks."""
    show = page().show_line_above_the_list
    assert show([], "") == (True, "", True, True)
    assert show([], "Undone.") == (True, "", False, True)
    assert show([{"suggested_category": None}], "Undone.") == (
        False,
        "1 ticked",
        True,
        True,
    )
    assert show([{"suggested_category": "misc"}] * 2, None) == (
        False,
        "2 ticked",
        True,
        False,
    )


def test_accept_saves_what_was_shown_and_undo_restores(household: dict) -> None:
    """Check: accept saves what was shown and undo restores."""
    before = rows_now()
    given = answer(page().accept_ticked(1, before, asdict(ReviewView()), TAB))

    assert given["done"] == (
        "Accepted 2 suggestions. 1 ticked row has no suggestion and stays."
    )
    assert category_of(household["ODD CAFE"]) == ("dining", "hand")
    assert category_of(household["HARBOUR SHOP"]) == ("gifts", "hand")
    assert [row["description"] for row in given["rows"]] == ["NOBODY KNOWS"]
    assert (given["ticks"], given["refusal"], given["undo_class"]) == ([], None, "")
    assert "1 waiting for a category" in text_of(given["heading"])

    undone = page().undo_in_the_list(1, given["undo"], asdict(ReviewView()), TAB)
    undone = answer(undone)
    assert (undone["done"], undone["rows"]) == ("Undone.", before)
    assert (undone["undo"], undone["undo_class"]) == ("", "d-none")

    # The same code a second time: nothing left to undo, said as an error.
    again = page().undo_in_the_list(1, given["undo"], asdict(ReviewView()), TAB)
    assert "can no longer be undone" in text_of(answer(again)["refusal"])


def test_a_row_decided_meanwhile_is_left_alone(household: dict) -> None:
    """Check: a row decided meanwhile is left alone."""
    shown = rows_now()
    with open_connection() as connection:
        records.save_correction(
            connection, household["ODD CAFE"], None, "category", "misc"
        )
    given = answer(page().accept_ticked(1, shown[:2], asdict(ReviewView()), TAB))
    assert given["done"] == (
        "Accepted 1 suggestion. 1 was decided meanwhile and stays."
    )
    assert category_of(household["ODD CAFE"]) == ("misc", "hand")


def chosen_in_the_row(row: dict, value: str) -> list[dict]:
    """Helper: what the grid sends when the opened row's box is used."""
    return [{"colId": "chosen_category", "value": value, "data": row}]


def test_a_category_chosen_in_the_opened_row(household: dict) -> None:
    """Check: saved at once, with Undo."""
    [row] = [one for one in rows_now() if one["description"] == "NOBODY KNOWS"]
    view = asdict(ReviewView())
    given = answer(page().save_choice(chosen_in_the_row(row, "misc"), view, TAB))
    assert given["done"] == "NOBODY KNOWS saved as misc."
    assert category_of(household["NOBODY KNOWS"]) == ("misc", "hand")

    page().undo_in_the_list(1, given["undo"], view, TAB)
    assert category_of(household["NOBODY KNOWS"])[0] == "uncategorized"

    refused = page().save_choice(chosen_in_the_row(row, "not listed"), view, TAB)
    assert answer(refused)["undo_class"] is dash.no_update
    assert "not listed" in text_of(answer(refused)["refusal"])
    for change in (None, [], [{"colId": "other", "value": "x", "data": row}]):
        with pytest.raises(PreventUpdate):
            page().save_choice(change, view, TAB)


@pytest.fixture
def decided(household: dict) -> dict[str, int]:
    """The household with one more row, which Claude decided by itself."""
    with open_connection() as connection:
        account = records.add_account(connection, "Other", "Test Bank", "p2", "EUR")
        day = TEST_DATE - datetime.timedelta(days=1)
        row = records.add_transaction(
            connection, account, day, -700, "EUR", "OLD TEA ROOM"
        )
        # Claude knows this shop by its name, so the row does not wait.
        claude_suggestions.save_claude_suggestion(
            connection,
            str(row),
            "dining",
            "Invented tea room",
            True,
            "name",
            "Invented reason",
        )
    return {**household, "OLD TEA ROOM": row}


def test_the_box_adds_what_claude_decided(decided: dict) -> None:
    """Check: the count, the tint, the order."""
    closed = draw()
    assert find(closed, review_view.OWN_ID).value is False
    assert find(closed, review_view.OWN_COUNT_ID).children == 1
    assert "OLD TEA ROOM" not in [row["description"] for row in rows_now()]

    # The address of the old Claude list opens the same thing.
    view = review_view.view_from_address(show="claude")
    opened = draw(view)
    assert find(opened, review_view.OWN_ID).value is True
    rows = {row["description"]: row for row in rows_now(view)}
    assert [row["txn_date"] for row in rows.values()] == sorted(
        (row["txn_date"] for row in rows.values()), reverse=True
    )
    tinted = [name for name, row in rows.items() if row["is_own_decision"]]
    assert tinted == ["OLD TEA ROOM"]
    options = find(opened, review_view.GRID_ID).dashGridOptions
    assert "fern-review-own-row" in options["rowClassRules"]
    # The heading counts the same rows either way.
    for body in (closed, opened):
        heading = find(body, review_view.HEADING_ID)
        assert "3 waiting for a category" in text_of(heading)


def test_changing_what_claude_decided(decided: dict) -> None:
    """Check: it becomes a hand choice, and Undo gives it back to Claude."""
    row_id = decided["OLD TEA ROOM"]
    view = ReviewView(with_own=True)
    assert category_of(row_id) == ("dining", "claude")
    [row] = [one for one in rows_now(view) if one["description"] == "OLD TEA ROOM"]
    change = {
        "colId": review_view.CATEGORY_FIELD,
        "value": "gifts",
        "data": {**row, review_view.CATEGORY_FIELD: "gifts"},
    }
    saved = answer(page().save_choice([change], asdict(view), TAB))
    assert category_of(row_id) == ("gifts", "hand")
    assert saved["own"] == 0

    page().undo_in_the_list(1, saved["undo"], asdict(view), TAB)
    assert category_of(row_id) == ("dining", "claude")


def test_change_category_for_the_ticked_rows(household: dict) -> None:
    """Check: the window of Transactions works here, with this page's Undo."""
    shown = rows_now()
    view = asdict(ReviewView())
    is_open, problem, *rest = page().save_bulk_category(1, "misc", shown, view, TAB)
    given = answer(tuple(rest))
    assert (is_open, problem) == (False, None)
    assert given["done"] == "Changed 3 rows to misc."
    assert given["rows"] == []
    undone = answer(page().undo_in_the_list(1, given["undo"], view, TAB))
    assert undone["rows"] == shown

    is_open, problem, *rest = page().save_bulk_category(1, None, shown, view, TAB)
    assert is_open and "Choose a category." in text_of(problem)
    assert all(part is dash.no_update for part in rest)


def test_a_failed_undo_can_be_tried_again(household: dict, monkeypatch) -> None:
    """Check: the code stays usable when the database could not be written."""
    import sqlite3

    view = asdict(ReviewView())
    given = answer(page().accept_ticked(1, rows_now(), view, TAB))

    def fail(*_: object) -> None:
        """Stand in for a database that cannot be written."""
        raise sqlite3.OperationalError("invented failure text")

    with monkeypatch.context() as patch:
        patch.setattr(review_actions.bulk_categories, "undo_change", fail)
        failed = answer(page().undo_in_the_list(1, given["undo"], view, TAB))
    assert "invented" not in text_of(failed["refusal"])
    # The line above the list, with its Undo button, stays as it was.
    kept = (failed["done"], failed["undo"], failed["undo_class"])
    assert kept == (dash.no_update,) * 3
    done = answer(page().undo_in_the_list(1, given["undo"], view, TAB))
    assert done["done"] == "Undone."

    # An Undo that can never work any more takes its button away.
    used = answer(page().undo_in_the_list(1, given["undo"], view, TAB))
    assert (used["done"], used["undo"]) == ("", "") and used["undo_class"]


def test_a_refusal_in_the_list_keeps_the_undo_before(household: dict) -> None:
    """Check: nothing was stored, so the last choice can still be undone."""
    [row] = [one for one in rows_now() if one["description"] == "ODD CAFE"]
    change = {"colId": review_view.CATEGORY_FIELD, "value": "gone meanwhile"}
    change["data"] = {**row, review_view.CATEGORY_FIELD: "gone meanwhile"}
    refused = answer(page().save_choice([change], asdict(ReviewView()), TAB))
    assert "gone meanwhile" in text_of(refused["refusal"])
    assert refused["done"] is dash.no_update and refused["undo"] is dash.no_update


def test_a_row_decided_meanwhile_keeps_the_undo_before(household: dict) -> None:
    """Check: nothing was stored for it, so the last choice keeps its Undo."""
    [row] = [one for one in rows_now() if one["description"] == "ODD CAFE"]
    with open_connection() as connection:
        records.save_correction(
            connection, household["ODD CAFE"], None, "category", "gifts"
        )
    change = {"colId": review_view.CATEGORY_FIELD, "value": "misc"}
    change["data"] = {**row, review_view.CATEGORY_FIELD: "misc"}
    given = answer(page().save_choice([change], asdict(ReviewView()), TAB))
    assert "1 was decided meanwhile and stays." in text_of(given["refusal"])
    assert given["undo"] is dash.no_update
    assert category_of(household["ODD CAFE"]) == ("gifts", "hand")


def test_use_the_rules_again_leaves_a_row_decided_meanwhile(household: dict) -> None:
    """Check: a row filed in another tab keeps what it was given there."""
    row = (household["HARBOUR SHOP"], None)
    with open_connection() as connection:
        records.save_correction(connection, *row, "category", "gifts")
        outcome = review_actions.follow_rule_again(connection, row, "HARBOUR SHOP")
    assert outcome.is_unchanged and outcome.undo_code is None
    assert category_of(row[0]) == ("gifts", "hand")


def test_change_category_leaves_a_row_decided_meanwhile(household: dict) -> None:
    """Check: a row filed in another tab is not overwritten, and that is said."""
    shown = rows_now()
    with open_connection() as connection:
        records.save_correction(
            connection, household["ODD CAFE"], None, "category", "gifts"
        )
    view = asdict(ReviewView())
    _open, _problem, *rest = page().save_bulk_category(1, "misc", shown, view, TAB)
    done = answer(tuple(rest))["done"]
    assert done == "Changed 2 rows to misc. 1 was decided meanwhile and stays."
    assert category_of(household["ODD CAFE"]) == ("gifts", "hand")


def test_the_page_registers_under_the_transactions_tab() -> None:
    """Check: path /review, name Review, under the Transactions menu tab."""
    tree = ast.parse(REVIEW_PAGE.read_text())
    settings = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", "") == "register_page"
        ):
            for keyword in node.keywords:
                settings[keyword.arg] = ast.literal_eval(keyword.value)
    assert settings["path"] == "/review"
    assert settings["name"] == "Review"
    assert settings["menu_tab"] == "/transactions"
    assert 3 < settings["order"] < 4


def test_the_page_never_reads_the_filter_store() -> None:
    """Check: the Review page does not use the dates/person filters."""
    source = REVIEW_PAGE.read_text()
    assert "SETTINGS_ID" not in source
    assert "filters_from_settings" not in source


# --- The line about shop memory -------------------------------------------------


def make_run(row_count: int = 0, failed: bool = False) -> JobRun:
    """Helper: a job's last run, with invented values."""
    return JobRun(
        failed=failed,
        finished_at="2026-12-18T06:31:00",
        row_count=row_count,
        last_good_upload_id=4,
    )


@pytest.mark.parametrize(
    ("memory", "monthly", "text"),
    [
        (None, None, review_view.MEMORY_NOT_RUN_MESSAGE),
        (
            make_run(12),
            make_run(9),
            "Shop memory last ran 18 Dec 2026, 06:31: 12 rows remembered, "
            "9 monthly charges found.",
        ),
        (
            make_run(1),
            make_run(1),
            "Shop memory last ran 18 Dec 2026, 06:31: 1 row remembered, "
            "1 monthly charge found.",
        ),
        (
            make_run(12, failed=True),
            make_run(9),
            "Shop memory last ran 18 Dec 2026, 06:31 and failed.",
        ),
        (
            make_run(12),
            make_run(9, failed=True),
            "Shop memory last ran 18 Dec 2026, 06:31: 12 rows remembered.",
        ),
    ],
)
def test_memory_line_text(
    memory: JobRun | None, monthly: JobRun | None, text: str
) -> None:
    """Check: the line says when shop memory ran and what it did, or that it failed."""
    assert review_view.memory_line_text(memory, monthly) == text


def test_the_memory_line_reads_the_stored_runs(connection) -> None:
    """Check: the page's line comes from the stored runs."""
    assert review_view.memory_line(connection) == review_view.MEMORY_NOT_RUN_MESSAGE
    category_jobs.run_jobs(connection, datetime.datetime(2026, 12, 18, 6, 31))
    assert review_view.memory_line(connection) == (
        "Shop memory last ran 18 Dec 2026, 06:31: 0 rows remembered, "
        "0 monthly charges found."
    )


def test_nothing_of_the_model_is_left_on_the_page() -> None:
    """No guess, learning or approval wording in the page or its helpers."""
    for path in (REVIEW_PAGE, Path(review_view.__file__), Path(review_text.__file__)):
        source = path.read_text().lower()
        for word in ("guess", "learned", "unsure", "approval"):
            assert word not in source, (path.name, word)


def test_the_filters_keep_the_order_of_the_cards(household: dict) -> None:
    """Check: 057, changing the filter does not forget "Oldest first"."""
    body = draw(ReviewView(oldest_first=True))
    for address in ("/review?order=oldest", "/review?show=money-in&order=oldest"):
        assert address in str(body)
