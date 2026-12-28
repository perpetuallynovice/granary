"""Tests for the first steps of an empty app.

They call the page's functions with what the browser would send. The walk from nothing
to the first chart in Chrome is in `test_app_start_page_browser.py`.
All names and amounts are invented.
"""

import datetime
import sys

import dash
import pytest
from household import start_people
from test_app_people_card import with_id, words

from app import theme
from app.components import accounts as account_form
from app.components import job_warnings, start_page
from app.database import open_connection
from finance import category_jobs, people, records

FORMAT_AND_TYPE = (account_form.FORMAT_ID, account_form.TYPE_ID)


def page(name: str = "dashboard") -> object:
    """Helper: a page's module, as Dash imported it."""
    return sys.modules[dash.page_registry[f"pages.{name}"]["module"]]


def add_account(name: str, export_format: str | None = None) -> None:
    """Helper: add an account as another page would."""
    with open_connection() as connection:
        household = people.read_household(connection)
        records.add_account_for(
            connection, name, "Bank", household.person_ids[:1], "USD", export_format
        )


@pytest.fixture
def new_app(data_page: object) -> object:
    """The Overview page of a new database, with its one person called "Me"."""
    with open_connection() as connection:
        start_people(connection, ("p1",), (people.STARTING_NAME,))
    return page()


def test_a_new_app_shows_three_steps(new_app: object) -> None:
    """Check: the starting name is not shown."""
    shown = new_app.layout()
    text = words(shown)
    assert "Welcome" in text
    assert people.STARTING_NAME not in text.split()
    assert "Your data is stored on this computer." in text
    for title in (
        start_page.NAME_TITLE,
        start_page.ACCOUNT_TITLE,
        start_page.MONEY_TITLE,
    ):
        assert title in text
    assert start_page.AFTER_STEP_TWO in text
    assert "Connect a bank" not in text
    assert with_id(shown, start_page.NAME_ID).value == ""
    assert "Living with somebody?" in text


def test_a_name_is_saved_and_can_be_changed(new_app: object) -> None:
    """Check: with Enter and with the button."""
    steps, problem = new_app.save_name(None, 1, "  Quillonde ")
    assert problem is None
    assert "Welcome, Quillonde" in words(steps)
    assert with_id(steps, start_page.NAME_ID) is None
    again = new_app.change_name(1)
    assert with_id(again, start_page.NAME_ID).value == "Quillonde"
    steps, _problem = new_app.save_name(1, None, "Tamsin")
    assert "Welcome, Tamsin" in words(steps)
    with open_connection() as connection:
        assert [one.name for one in people.read_household(connection).people] == [
            "Tamsin"
        ]


@pytest.mark.parametrize("name", ["", "   ", None, "x" * 200])
def test_a_refused_name_changes_nothing(new_app: object, name: str | None) -> None:
    """Check: the steps are not drawn again, so what was typed stays."""
    steps, problem = new_app.save_name(1, None, name)
    assert steps is dash.no_update
    assert problem.color == theme.ERROR_COLOR
    with open_connection() as connection:
        assert people.has_starting_name(people.read_household(connection))


def test_the_starting_name_typed_by_hand_gets_an_answer(new_app: object) -> None:
    """Check: it is allowed, but the step cannot count as done with it."""
    steps, note = new_app.save_name(1, None, people.STARTING_NAME)
    assert steps is dash.no_update
    assert note.children == start_page.STARTING_NAME_KEPT


def test_a_name_is_never_read_as_html(new_app: object) -> None:
    """Check: it stands in the page as plain text, exactly as it was typed."""
    steps, _problem = new_app.save_name(1, None, "<b>Q</b>")
    assert steps[0].children == "Welcome, <b>Q</b>"
    assert not any("dangerously" in str(part) for part in steps)


def test_the_steps_can_be_done_in_any_order(new_app: object) -> None:
    """Check: an account first, and no name at all."""
    add_account("Everyday account", "schwab_checking")
    text = words(new_app.layout())
    assert "Everyday account" in text
    assert start_page.AFTER_STEP_TWO not in text
    for words_of_button in ("Upload a file", "Connect a bank", "Add another"):
        assert words_of_button in text
    assert start_page.ACCOUNT_TEXT not in text
    assert "Welcome," not in text


def test_a_failed_job_is_still_named(
    new_app: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the warning stands above the steps."""
    monkeypatch.setattr(category_jobs, "warnings", lambda _connection: ["It failed."])
    shown = new_app.layout()
    assert words(shown.children[0]) == words(job_warnings.build(["It failed."]))


def test_the_first_row_brings_the_charts(new_app: object) -> None:
    """Check: that a second person takes the last line away."""
    with open_connection() as connection:
        people.add_person(connection, "Newcomer", "pink")
    assert "Living with somebody?" not in words(new_app.layout())
    add_account("Everyday account")
    with open_connection() as connection:
        records.add_transaction(
            connection, 1, datetime.date(2026, 3, 1), -999, "USD", "SHOP"
        )
    assert with_id(new_app.layout(), start_page.HOLDER_ID) is None


# --- The pages the steps lead to -----------------------------------------------------


def test_accounts_opens_its_form_and_says_what_is_next(new_app: object) -> None:
    """Check: only the first account brings the two buttons."""
    accounts = page("data_accounts")
    fold = [part for part in _walk(accounts.layout(add="1")) if _is_fold(part)]
    assert [part.open for part in fold] == [True]
    [fold] = [part for part in _walk(accounts.layout()) if _is_fold(part)]
    assert not getattr(fold, "open", False)

    boxes = ("Bank", None, "USD", "schwab_checking", None)
    message = accounts.add_account(1, "Everyday account", *boxes)[0]
    assert "Upload a file" in words(message)
    assert "Connect a bank" in words(message)
    message = accounts.add_account(1, "Another", *boxes)[0]
    assert "Upload a file" not in words(message)


def test_an_account_for_typed_entries_does_not_lead_nowhere(new_app: object) -> None:
    """Check: the form starts without a file format, so this happens easily."""
    accounts = page("data_accounts")
    form = accounts.layout(add="1")
    starting = [with_id(form, one).value for one in FORMAT_AND_TYPE]
    message = accounts.add_account(1, "Wallet", "Home", None, "USD", *starting)[0]
    for shown in (message, new_app.layout(), page("upload").layout()):
        assert "typed entries only" in words(shown)
        assert "Connect a bank" not in words(shown)
    # A second account that takes files brings the two buttons after all.
    file_boxes = ("Bank", None, "USD", "schwab_checking", None)
    message = accounts.add_account(1, "Everyday account", *file_boxes)[0]
    assert "Connect a bank" in words(message)
    assert "Connect a bank" in words(new_app.layout())


def _walk(component: object) -> list:
    """Helper: a component and everything inside it."""
    if isinstance(component, list | tuple):
        return [part for one in component for part in _walk(one)]
    children = getattr(component, "children", None)
    return [component] if children is None else [component, *_walk(children)]


def _is_fold(part: object) -> bool:
    """Helper: whether this is a part that unfolds."""
    return type(part).__name__ == "Details"


def test_pages_that_need_an_account_say_so(new_app: object) -> None:
    """Check: what an account without a file format gets."""
    upload, cash = page("upload"), page("cash_entry")
    for shown in (upload.layout(), cash.layout()):
        assert "Add an account  first." in words(shown)
    assert "Choose an account" not in words(upload.layout())
    add_account("Everyday account")
    assert "Add an account  first." not in words(cash.layout())
    assert "typed entries only" in words(upload.layout())
    add_account("Bank account", "schwab_checking")
    assert "typed entries only" not in words(upload.layout())
