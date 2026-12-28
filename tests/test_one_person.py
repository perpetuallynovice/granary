"""Tests that the app for one person asks and says nothing about people.

Three questions are asked here about whole households:

- Does any page still show the name, or a part that only compares people? The person in
  `compared_households.py` has a name that stands nowhere else, so it can be searched.
- Does a second person bring everything back, and change no figure and no stored row?
- Does somebody who has moved out still count as somebody to compare with?

Single forms, lists and charts have their tests beside their other tests.
"""

import dataclasses
import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import compared_households
import dash
import pytest
import whole_answers
from compared_households import ONLY_ID, ONLY_NAME
from everything_before import differences, main_figures, tables
from household import IDS

from app import database
from app.components.investment_visuals import INVESTMENT_VISUALS
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.visuals import catalog, page
from app.visuals.visual import PlaceSettings
from finance import break_up, credentials, db, people, queries, settings, splits

# Whole pieces of text that only make sense with two people. A longer sentence may use
# these words, such as "the account's owner" on Connections.
GONE_WORDS = {
    "Person",
    "People",
    "Everyone",
    "Paid by",
    "Funded by",
    "For",
    "Gift for",
    "Sent to",
    "Owner",
    "Owners",
    "Who flew",
    "Change who it is for",
    "Who paid",
    "Who carried what",
    "Earned and paid, by person",
    "Transfers between you",
}
# Settings is where the name and the second person belong.
PAGES_WITH_THE_NAME = {"/settings"}
SETTINGS_OF_THE_BAR = {
    "start_date": "2025-01-01",
    "end_date": "2026-12-31",
    "person": "everyone",
    "currency": "USD",
}


@pytest.fixture
def alone(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[sqlite3.Connection]:
    """One person with every kind of row, as the database of the app's pages."""
    path = tmp_path / "alone.db"
    connection = db.connect(path)
    db.create_schema(connection)
    compared_households.one_with_everything(connection)
    monkeypatch.setattr(database, "_database_path", path)
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    yield connection
    connection.close()


# --- What a page shows ------------------------------------------------------------


def shown_words(value: object) -> list[str]:
    """Collect the pieces of text of a drawn page's JSON that can be seen.

    Left out: a part with the class "d-none", a column out of sight, a Store, and the
    names a list carries for its columns ("context"). None of them is drawn.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [word for one in value for word in shown_words(one)]
    if not isinstance(value, dict):
        return []
    look = value.get("props", {}).get("className") if "props" in value else None
    if "d-none" in str(look).split() or value.get("type") == "Store":
        return []
    if value.get("hide") is True:
        return []
    return [
        word
        for name, one in value.items()
        if name != "context"
        for word in shown_words(one)
    ]


def words_of(component: object) -> list[str]:
    """Draw a component as the browser gets it and collect its visible words."""
    return shown_words(json.loads(whole_answers.drawn_text(component)))


def every_page(connection: sqlite3.Connection) -> dict[str, list[str]]:
    """Give the visible words of every page, of an opened account and every chart."""
    found = {}
    for entry in dash.page_registry.values():
        layout = entry["layout"]
        found[entry["path"]] = words_of(layout() if callable(layout) else layout)
    accounts_page = sys.modules[dash.page_registry["pages.data_accounts"]["module"]]
    for (account,) in connection.execute("SELECT account_id FROM accounts").fetchall():
        found[f"account {account}"] = words_of(accounts_page.layout(open=str(account)))
    for placed in (*OVERVIEW_VISUALS, *INVESTMENT_VISUALS):
        visual = catalog.find(placed.visual)
        if visual.can_show is not None and not visual.can_show(connection):
            continue
        chosen = PlaceSettings.usual(visual)
        drawn = page.draw_visual(visual, "one", chosen, "with_purchase")
        found[f"chart {visual.key}"] = words_of(drawn)
    return found


def test_no_page_asks_or_says_who(alone: sqlite3.Connection) -> None:
    """Check: for every page, account and chart."""
    wrong = []
    for name, words in every_page(alone).items():
        if name in PAGES_WITH_THE_NAME:
            assert ONLY_NAME in words
            continue
        wrong += [(name, word) for word in words if ONLY_NAME in word]
        wrong += [(name, word) for word in words if word in GONE_WORDS]
    assert wrong == []


def transactions_page() -> object:
    """Helper: the Transactions page, as Dash imported it."""
    return sys.modules[dash.page_registry["pages.transactions"]["module"]]


def test_no_row_and_no_window_says_who(alone: sqlite3.Connection) -> None:
    """Check: for every opened row and for Break up."""
    rows, _warning = transactions_page().show_transactions(
        SETTINGS_OF_THE_BAR, None, "all", None, None
    )
    lines = {line for row in rows for line in row["opened_lines"].split(",")}
    assert {"own_gift", "counts_as", "place"} <= lines
    assert not lines & {"paid_by", "funded_by", "for", "gift"}
    # A row keeps who paid as an id, which is not drawn. The name is in no field.
    assert ONLY_NAME not in json.dumps(rows, default=str)
    broken_up = next(row for row in rows if "break_up" in row["opened_lines"])
    click = {"rowId": str(broken_up["transaction_id"]), "value": "break_up"}
    words = words_of(list(transactions_page().open_break_up(click)[1]))
    assert ONLY_NAME not in " ".join(words)


# --- A second person joins and leaves ----------------------------------------------


def without_the_newcomer(found: dict[str, str], person_id: str) -> dict[str, str]:
    """Take the newcomer's own line out of the two answers with a line per person.

    Every amount in it has to be zero, because nothing is theirs yet.
    """
    answers = dict(found)
    for name, text in found.items():
        if name.startswith("person totals: "):
            totals = json.loads(text)
            [theirs] = [one for one in totals["rows"] if one["person"] == person_id]
            assert {one for one in theirs.values() if isinstance(one, int)} == {0}
            totals["rows"].remove(theirs)
            answers[name] = whole_answers.as_text(totals)
        elif name.startswith("who paid: "):
            paid = json.loads(text)
            assert set(paid["cents"].pop(person_id).values()) == {0}
            paid["payers"].remove(person_id)
            answers[name] = whole_answers.as_text(paid)
    return answers


def carried_lines(connection: sqlite3.Connection) -> dict[str, tuple]:
    """Helper: every figure of "Who carried what", person by person.

    `main_figures` does not hold this chart, because it needs a starting day.
    """
    found = queries.get_who_carried_what(
        connection, "USD", queries.WITH_PURCHASE, compared_households.TODAY
    )
    return {line.person: dataclasses.astuple(line)[1:] for line in found.lines}


def test_a_second_person_changes_no_figure_and_no_row(
    alone: sqlite3.Connection,
) -> None:
    """Check: before, between and after."""
    compared_households.add_estimate(alone, ONLY_ID)
    figures, stored = main_figures(alone, (ONLY_ID,)), tables(alone)
    carried = carried_lines(alone)
    assert any(carried[ONLY_ID])

    added = people.add_person(alone, "Newcomer", "pink")
    between = main_figures(alone, (ONLY_ID,))
    between = without_the_newcomer(between, added.person_id)
    assert differences(figures, between) == []
    # Every older cost is still for the first person alone, also an ordinary one.
    carried_between = carried_lines(alone)
    assert set(carried_between.pop(added.person_id)) == {0}
    assert carried_between == carried
    changed = differences(stored, tables(alone))
    assert set(changed) <= {
        "people",
        "person_sets",
        "person_set_members",
        "everybody_since",
    }

    people.remove_person(alone, added.person_id)
    assert differences(figures, main_figures(alone, (ONLY_ID,))) == []
    assert carried_lines(alone) == carried
    assert differences(stored, tables(alone)) == []


def test_a_second_person_brings_the_comparisons_back(alone: sqlite3.Connection) -> None:
    """Check: what was stored alone counts, and stays theirs."""
    estimate = compared_households.add_estimate(alone, ONLY_ID)
    added = people.add_person(alone, "Newcomer", "pink")
    shown = str(page.build(OVERVIEW_VISUALS))
    for key in ("overview-who-paid", "overview-carried", "overview-people"):
        assert key in shown, key
    assert settings.read_starting_day(alone) == compared_households.STARTING_DAY
    old = people.read_belongings(alone, added.person_id)
    assert not old, "nothing older may belong to somebody who came later"
    mine = people.read_belongings(alone, ONLY_ID)
    assert (mine.estimates, mine.marks) == (1, 2)
    assert estimate


def test_breaking_up_again_keeps_whom_each_piece_is_for(
    alone: sqlite3.Connection,
) -> None:
    """Check: the column is gone, and what it held is saved as it was."""
    from app.components import break_up_view

    [parent] = alone.execute(
        "SELECT MIN(parent_transaction_id) FROM transaction_splits"
    ).fetchone()
    alone.execute(
        "UPDATE transaction_splits SET for_people = ? WHERE parent_transaction_id = ?",
        (ONLY_ID, parent),
    )
    lines = list(break_up.open_break_up(alone, parent).lines)
    assert {line.for_people for line in lines} == {(ONLY_ID,)}
    rows = break_up_view.rows_from_lines(lines)
    assert break_up_view.lines_from_rows(rows) == lines
    assert splits.find_split_mismatches(alone) == []


# --- Somebody has moved out ---------------------------------------------------------


@pytest.fixture
def moved_out(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[sqlite3.Connection]:
    """Two people, one of whom has moved out, as the database of the app's pages."""
    path = tmp_path / "moved.db"
    connection = db.connect(path)
    db.create_schema(connection)
    compared_households.two_one_moved_out(connection)
    monkeypatch.setattr(database, "_database_path", path)
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    yield connection
    connection.close()


def test_somebody_who_moved_out_is_still_compared(
    moved_out: sqlite3.Connection,
) -> None:
    """Check: every comparison, "For" and the starting day are there."""
    household = people.read_household(moved_out)
    assert people.can_compare_people(household)
    shown = every_page(moved_out)
    overview = " ".join(shown["/"])
    for title in ("Who paid", "Who carried what", "Earned and paid, by person"):
        assert title in overview, title
    # "Paid by" waits out of sight until the window is wide enough.
    listed = whole_answers.drawn_text(transactions_page().layout())
    for header in ("Paid by", "Funded by", "For", "Gift for"):
        assert f'"headerName": "{header}"' in listed, header
    assert "Who carried what" in shown["/settings"]
    names = [person.name for person in household.people]
    for name in names:
        assert name in " ".join(shown["chart person-totals"])


def test_moving_out_changes_no_figure(moved_out: sqlite3.Connection) -> None:
    """Check: the mark is only a color and who new costs are for."""
    after, carried = main_figures(moved_out, IDS), carried_lines(moved_out)
    people.save_person(moved_out, IDS[1], "Lennox", "pink")
    assert people.read_household(moved_out).starting_ids == IDS
    assert differences(main_figures(moved_out, IDS), after) == []
    assert carried_lines(moved_out) == carried
    filters = queries.Filters.for_year(2026)
    assert not queries.get_person_totals(moved_out, filters).empty
