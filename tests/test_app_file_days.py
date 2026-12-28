"""Tests for the field "This file runs through", in both places it stands.

The callbacks are called directly, as Dash would call them, on the pages' own empty
test database. All files are invented: a quiet account has a last row on
Sep 28 and was loaded on Nov 17.
"""

import base64
import datetime
from collections.abc import Iterator

import dash
import dash_bootstrap_components as dbc
import pytest
from conftest import capital_one_card_file, schwab_brokerage_file
from dash import dcc, html
from dash.development.base_component import Component
from dash.exceptions import PreventUpdate

from app import database
from app.components import file_days
from finance import queries, records, schwab_files, uploads

LOADED_AT = datetime.datetime(2026, 11, 17, 9, 0)
TODAY = datetime.date(2026, 12, 25)
REFUSED_WORDS = (
    "Choose a day from Sep 28 to Nov 16."
    " The day the file was loaded may not be complete."
)


def parts_of(component: object) -> Iterator[Component]:
    """Give a component and everything inside it."""
    if isinstance(component, list | tuple):
        for item in component:
            yield from parts_of(item)
    elif isinstance(component, Component):
        yield component
        yield from parts_of(getattr(component, "children", None))


def pickers_in(component: object) -> list[dcc.DatePickerSingle]:
    """Find the date pickers inside a component."""
    return [
        part for part in parts_of(component) if isinstance(part, dcc.DatePickerSingle)
    ]


def words_in(component: object) -> str:
    """Join all text inside a component."""
    texts = []
    for part in parts_of(component):
        children = getattr(part, "children", None)
        children = children if isinstance(children, list | tuple) else [children]
        texts += [text for text in children if isinstance(text, str)]
    return " ".join(texts)


def dividend_file(day: str = "09/28/2026") -> bytes:
    """An invented Schwab file with one dividend."""
    row = [day, "Cash Dividend", "AAA1", "INVENTED FUND", "", "", "", "$36.00"]
    return schwab_brokerage_file([row])


@pytest.fixture
def roth(data_page: object) -> int:
    """An invented brokerage account on the pages' database."""
    with database.open_connection() as connection:
        return records.add_account(
            connection, "K Roth", "Schwab", "p1", "USD", "schwab_brokerage"
        )


def load(account_id: int, name: str = "quiet.csv") -> int:
    """Load the quiet account's file; give its number."""
    with database.open_connection() as connection:
        result = uploads.load_upload(
            connection, account_id, name, dividend_file(), LOADED_AT
        )
    return result.upload_id


def stored_file(upload_id: int) -> schwab_files.FileDays:
    """Read a stored file."""
    with database.open_connection() as connection:
        return schwab_files.read_file(connection, upload_id)


# --- The field -------------------------------------------------------------------


def test_the_field_offers_only_the_allowed_days(roth: int) -> None:
    """It starts on the last row's date and ends the day before loading."""
    file = stored_file(load(roth))

    field = file_days.field(file)

    [picker] = pickers_in(field)
    assert "This file runs through" in words_in(field)
    assert str(picker.date) == "2026-09-28"
    assert str(picker.min_date_allowed) == "2026-09-28"
    assert str(picker.max_date_allowed) == "2026-11-16"


def test_a_picked_day_is_saved_and_said(roth: int) -> None:
    """The message names how far the account's files reach now."""
    upload_id = load(roth)

    message = file_days.save_day(upload_id, "2026-11-16", TODAY)

    assert message == "Saved. Known up to Nov 16."
    assert stored_file(upload_id).runs_through == datetime.date(2026, 11, 16)


def test_the_stored_day_says_nothing(roth: int) -> None:
    """Dash also calls when the field is first drawn: that is no change."""
    upload_id = load(roth)

    assert file_days.save_day(upload_id, "2026-09-28", TODAY) == ""


@pytest.mark.parametrize("day", ["2026-09-27", "2026-11-17", "2026-12-25"])
def test_a_day_outside_the_limits_is_refused(roth: int, day: str) -> None:
    """Whatever the browser sends, `finance/` decides."""
    upload_id = load(roth)

    message = file_days.save_day(upload_id, day, TODAY)

    assert isinstance(message, dbc.Alert)
    assert message.children == REFUSED_WORDS
    assert stored_file(upload_id).runs_through == datetime.date(2026, 9, 28)


@pytest.mark.parametrize("damaged", [None, 5, ["2026-11-16"], {}])
def test_damaged_input_changes_nothing(roth: int, damaged: object) -> None:
    """A box that was never filled, or something that is not text, is ignored."""
    upload_id = load(roth)

    with pytest.raises(PreventUpdate):
        file_days.save_day(upload_id, damaged, TODAY)

    assert stored_file(upload_id).runs_through == datetime.date(2026, 9, 28)


@pytest.mark.parametrize("shown", ["", "soon", "2026-11-1x"])
def test_an_empty_or_unreadable_box_is_said(roth: int, shown: str) -> None:
    """The box must not seem saved when nothing was."""
    upload_id = load(roth)

    message = file_days.save_day(upload_id, shown, TODAY)

    assert isinstance(message, dbc.Alert)
    assert message.children.endswith(file_days.UNCHANGED_TEXT)
    assert stored_file(upload_id).runs_through == datetime.date(2026, 9, 28)


def test_a_file_that_is_gone_is_said(roth: int) -> None:
    """A number without a file gives a message, not an error."""
    message = file_days.save_day(999, "2026-11-16", TODAY)

    assert isinstance(message, dbc.Alert)


# --- In the opened account -----------------------------------------------------------


def test_an_opened_account_lists_its_files_newest_first(
    roth: int, accounts_page: object
) -> None:
    """Four files stand open; the fifth is under "Show all files"."""
    ids = [load(roth, f"file-{number}.csv") for number in range(5)]

    page = accounts_page.layout(open=str(roth))

    words = words_in(page)
    assert "Schwab files" in words
    assert "from Sep 28, 2026" in words
    assert "Show all files" in words
    pickers = [
        picker.id["upload"]
        for picker in pickers_in(page)
        if isinstance(picker.id, dict)
    ]
    assert pickers == ids[::-1]
    [fold] = [
        part
        for part in parts_of(page)
        if isinstance(part, html.Details) and "Show all files" in words_in(part)
    ]
    assert [picker.id["upload"] for picker in pickers_in(fold)] == ids[:1]


def test_other_accounts_have_no_list(accounts_page: object, roth: int) -> None:
    """A bank account and a brokerage account without files show no heading."""
    with database.open_connection() as connection:
        card = records.add_account(
            connection, "K Card", "Bank", "p1", "USD", "capital_one_card"
        )

    for account_id in (roth, card):
        assert "Schwab files" not in words_in(
            accounts_page.layout(open=str(account_id))
        )


def test_the_facts_follow_a_saved_day(accounts_page: object, roth: int) -> None:
    """After a save the opened account's quiet line names the new day."""
    file_days.save_day(load(roth), "2026-11-16", TODAY)

    text = accounts_page.refresh_facts(["Saved. Known up to Nov 16."], str(roth))

    assert "current through 2026-11-16" in text
    # A field that was only drawn, or refused, changes nothing.
    assert accounts_page.refresh_facts(["", None, {}], str(roth)) is dash.no_update


# --- In the result of an upload --------------------------------------------------


def upload(page: object, account_id: int, content: bytes) -> list:
    """Drop a file on the page; give what stands under the drop area."""
    contents = "data:text/csv;base64," + base64.b64encode(content).decode()
    return page._load_file("invented.csv", contents, str(account_id), "USD")


def test_an_upload_shows_the_field_for_schwab_investments_only(
    data_page: object, roth: int
) -> None:
    """One field, right under the usual message; a card's file has none."""
    with database.open_connection() as connection:
        card = records.add_account(
            connection, "K Card", "Bank", "p1", "USD", "capital_one_card"
        )
    card_file = capital_one_card_file([("2026-03-11", "Invented Shop", "1.11", "")])

    shown = upload(data_page, roth, dividend_file("01/28/2026"))

    assert len(pickers_in(shown)) == 1
    assert pickers_in(shown[1])
    assert "The last day you asked Schwab for." in words_in(shown[1])
    assert pickers_in(upload(data_page, card, card_file)) == []


def test_the_status_card_follows_a_saved_day(data_page: object, roth: int) -> None:
    """The account list on Sync & upload uses the same day."""
    file_days.save_day(load(roth), "2026-11-16", TODAY)

    assert "16 Nov 2026" in words_in(data_page.refresh_status(["Saved."]))
    assert data_page.refresh_status([""]) is dash.no_update


def test_the_day_reaches_the_account_list(roth: int) -> None:
    """`list_account_statuses` gives the same day."""
    file_days.save_day(load(roth), "2026-11-16", TODAY)

    with database.open_connection() as connection:
        frame = queries.list_account_statuses(connection)

    assert list(frame["status_text"]) == ["current through 2026-11-16"]
