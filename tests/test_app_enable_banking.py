"""Tests for the Connections page's Enable Banking area.

The callbacks are called directly on the Connections page module (the shared
`connections_page` fixture), with a pretend service: no test touches the network, and
every bank, name, key and address is invented (tests/enable_banking_replies.py).
"""

import datetime
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import dash
import enable_banking_replies as replies
import pytest

from app import database, run_mode
from app.components import enable_banking_area as area
from app.components import link_cells, sync_area
from finance import credentials, records
from finance.sync import consents, enable_banking_setup, links

# Stands in for the one-time code; it must never be seen again after Finish.
MARKER_CODE = "MARKER-ONE-TIME-CODE"


def text_of(component: object) -> str:
    """Helper: everything inside a component (or a value), as one string."""
    if hasattr(component, "to_plotly_json"):
        return str(component.to_plotly_json())
    return str(component)


def walk(component: object) -> list:
    """Helper: a component (or a list of them) and everything inside it."""
    if isinstance(component, list | tuple):
        return [piece for child in component for piece in walk(child)]
    if component is None or isinstance(component, str):
        return []
    return [component, *walk(getattr(component, "children", None))]


def find(component: object, component_id: object) -> list:
    """Helper: every piece with this id."""
    return [one for one in walk(component) if getattr(one, "id", None) == component_id]


def press(
    monkeypatch: pytest.MonkeyPatch, triggered_id: object, value: object = 1
) -> None:
    """Helper: pretend Dash says this component fired the callback."""
    context = SimpleNamespace(triggered_id=triggered_id, triggered=[{"value": value}])
    monkeypatch.setattr(dash, "ctx", context)


def save_consent(
    *hashes: str, days: int = 90, bank_name: str = replies.BANK_NAME
) -> None:
    """Helper: save an invented permission in the page's own database."""
    now = datetime.datetime.now().astimezone()
    accounts = [
        consents.ConsentAccount(one, f"uid-{one}", f"Konto {one}", "EUR", "CACC")
        for one in hashes
    ]
    with database.open_connection() as connection:
        end = now + datetime.timedelta(days=days)
        consents.save_consent(connection, bank_name, "DE", end, accounts, now)


def add_euro_account(name: str = "L Town Giro", **changes: object) -> int:
    """Helper: add an invented app account."""
    export_format = changes.get("export_format", "sparkasse_checking")
    with database.open_connection() as connection:
        return records.add_account(
            connection, name, "Test Bank", "p2", "EUR", export_format
        )


@pytest.fixture
def ready_page(
    connections_page: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> object:
    """The Connections page with an invented key saved."""
    replies.save_invented_key(monkeypatch, tmp_path)
    return connections_page


def bank_area(page: object) -> object:
    """Helper: the area, at the bottom of the page."""
    return page.layout().children[-1]


# --- the states -----------------------------------------------------------------


def test_without_a_key_the_steps_are_listed_and_no_login_is_offered(
    connections_page: object,
) -> None:
    """Check: both return addresses."""
    shown = bank_area(connections_page)
    text = text_of(shown)
    assert "Enable Banking is not set up yet. Steps for the account's owner:" in text
    assert "https://localhost/enable-banking" in text
    assert "https://127.0.0.1/enable-banking" in text
    assert "enable-banking-save-key" in text
    for component_id in (area.START_ID, area.ADDRESS_ID, area.FINISH_ID):
        assert find(shown, component_id) == []


def test_the_sentences_name_nobody(data_page: object) -> None:
    """Check: the app cannot know who gives a permission."""
    assert area.INTRO_TEXT == (
        "Reads accounts through Enable Banking. The account's owner gives permission on"
        " the bank's own page and renews it about twice a year."
    )
    assert area.LINKING_OFF_TEXT == (
        "These accounts cannot be linked yet. First save a real reply and check it in"
        " Terminal (enable-banking-save-sample); then linking is switched on."
    )


def test_with_a_key_the_login_is_offered(ready_page: object) -> None:
    """Check: the form; the pasted text shows as dots and is never remembered."""
    shown = bank_area(ready_page)
    [country] = find(shown, area.COUNTRY_ID)
    assert [option["label"] for option in country.options] == ["Germany", "Austria"]
    [box] = find(shown, area.ADDRESS_ID)
    assert (box.type, box.autoComplete, box.persistence) == ("password", "off", False)
    assert area.NO_PERMISSIONS_TEXT in text_of(shown)


def test_debug_mode_turns_the_area_off(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: nothing is offered, and a callback that fires anyway sends nothing."""
    save_consent("one")
    monkeypatch.setattr(run_mode, "_debug_on", True)
    fake = replies.use_bank(monkeypatch, replies.FakeBank({}))

    shown = bank_area(ready_page)
    assert area.DEBUG_MESSAGE in text_of(shown)
    assert find(shown, area.START_ID) == []
    [renew] = find(shown, area.renew_button_id(replies.BANK_NAME, "DE"))
    assert renew.disabled is True

    press(monkeypatch, area.START_ID)
    results = [
        ready_page.show_banks(1, "DE"),
        ready_page.start_bank_login(1, [], replies.BANK_NAME, "DE"),
        ready_page.finish_bank_login(1, f"https://x.invalid/?code={MARKER_CODE}"),
    ]
    for result in results:
        assert area.DEBUG_MESSAGE in text_of(result[0])
        assert MARKER_CODE not in "".join(text_of(one) for one in result)
    assert results[2][1] == ""
    assert fake.requests == []


def test_a_key_others_can_read_shows_how_to_fix_it(
    ready_page: object, tmp_path: Path
) -> None:
    """Check: the message names the fix and never the key."""
    for path in credentials.SECRETS_FOLDER.iterdir():
        path.chmod(0o644)
    shown = bank_area(ready_page)
    assert "chmod" in text_of(shown)
    assert "PRIVATE KEY" not in text_of(shown)
    assert find(shown, area.START_ID) == []


# --- the login ------------------------------------------------------------------


def start_login(
    page: object, monkeypatch: pytest.MonkeyPatch, **answers: object
) -> replies.FakeBank:
    """Helper: start a login; `/sessions` answers are passed in."""
    fake = replies.FakeBank(
        {
            "/aspsps": replies.bank_list(),
            "/auth": replies.login_reply(),
            "/sessions": answers.get("session", replies.session_reply()),
        }
    )
    replies.use_bank(monkeypatch, fake)
    press(monkeypatch, area.START_ID)
    message, link = page.start_bank_login(1, [], replies.BANK_NAME, "DE")
    assert message is None
    [anchor] = [one for one in walk(link) if getattr(one, "href", None)]
    assert anchor.href == replies.INVENTED_LOGIN_ADDRESS
    assert "noreferrer" in anchor.rel
    return fake


def pasted_address() -> str:
    """Helper: the address the browser would end on for the waiting login."""
    state = credentials.read_secret(
        enable_banking_setup.LOGIN_STATE_SECRET_NAME, "Enable Banking"
    )
    return (
        f"{enable_banking_setup.RETURN_ADDRESSES[0]}"
        f"?state={state.reveal()}&code={MARKER_CODE}"
    )


def everything_stored(tmp_path: Path) -> str:
    """Helper: every file under the test's folder, as text (databases too)."""
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    return "".join(path.read_bytes().decode("latin-1") for path in files)


def test_banks_are_shown_for_a_country(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: one request per press, and none for a button just drawn."""
    fake = replies.use_bank(
        monkeypatch, replies.FakeBank({"/aspsps": replies.bank_list()})
    )
    assert ready_page.show_banks(None, "DE") == (dash.no_update,) * 3
    assert fake.requests == []

    message, options, chosen = ready_page.show_banks(1, "DE")
    assert (message, chosen) == (None, None)
    assert options == [{"label": replies.BANK_NAME, "value": replies.BANK_NAME}]
    assert len(fake.requests) == 1


def test_a_refused_bank_list_says_why(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: fixed words only."""
    failure = replies.service_error(None, 500)
    replies.use_bank(monkeypatch, replies.FakeBank({"/aspsps": failure}))
    message, options, _chosen = ready_page.show_banks(1, "DE")
    assert "Enable Banking" in text_of(message)
    assert options is dash.no_update


def test_the_whole_login_from_bank_to_permission(
    ready_page: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check: the code is gone afterwards."""
    start_login(ready_page, monkeypatch)

    result = ready_page.finish_bank_login(1, pasted_address())

    message, box, link, permissions = result
    assert f"Permission saved for {replies.BANK_NAME}." in text_of(message)
    assert (box, link) == ("", None)
    shown = text_of(permissions)
    assert "Girokonto" in shown
    assert "Current account" in shown
    for private in (MARKER_CODE, replies.HOLDER_NAME, replies.INVENTED_IBAN):
        assert private not in "".join(text_of(one) for one in result)
        assert private not in everything_stored(tmp_path)
        assert private not in caplog.text


@pytest.mark.parametrize("kind", ["other login", "cancelled", "nonsense", "refused"])
def test_a_login_that_fails_saves_nothing_and_empties_the_box(
    ready_page: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    """Check: on every kind of failure."""
    refused = replies.service_error("WRONG_AUTHORIZATION_CODE", 400)
    start_login(ready_page, monkeypatch, session=refused)
    main_address = enable_banking_setup.RETURN_ADDRESSES[0]
    pasted = {
        "other login": f"{main_address}?state=another&code={MARKER_CODE}",
        "cancelled": pasted_address().replace("code=", "error=access_denied&x="),
        "nonsense": f"MARKER {MARKER_CODE}",
        "refused": pasted_address(),
    }[kind]

    result = ready_page.finish_bank_login(1, pasted)

    assert result[1] == ""
    assert result[2:] == (dash.no_update,) * 2
    assert "danger" in text_of(result[0])
    for place in (text_of(result[0]), everything_stored(tmp_path), caplog.text):
        assert MARKER_CODE not in place
    with database.open_connection() as connection:
        assert consents.list_consents(connection) == []


def test_the_box_is_emptied_when_saving_goes_wrong(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: even a database error does not leave the address on the page."""

    def broken(*_arguments: object) -> None:
        """Stand in for a database that cannot be written."""
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(enable_banking_setup, "finish_login", broken)
    message, box, *_rest = ready_page.finish_bank_login(1, MARKER_CODE)
    assert box == ""
    assert "could not be saved" in text_of(message)


def test_finish_ignores_a_button_that_was_only_just_drawn(ready_page: object) -> None:
    """Check: no click, nothing happens."""
    assert ready_page.finish_bank_login(None, "x") == (dash.no_update,) * 4


def test_starting_needs_a_bank(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: nothing is sent without one."""
    fake = replies.use_bank(monkeypatch, replies.FakeBank({}))
    press(monkeypatch, area.START_ID)
    message, link = ready_page.start_bank_login(1, [], None, "DE")
    assert area.CHOOSE_BANK_MESSAGE in text_of(message)
    assert link is None
    press(monkeypatch, area.START_ID, value=None)
    assert ready_page.start_bank_login(None, [None], "x", "DE") == (dash.no_update,) * 2
    assert fake.requests == []


def test_renew_starts_a_login_at_that_rows_bank(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: whatever the bank box holds."""
    save_consent("one", days=3)
    shown = bank_area(ready_page)
    button_id = area.renew_button_id(replies.BANK_NAME, "DE")
    [renew] = find(shown, button_id)
    assert renew.disabled is False

    fake = replies.use_bank(
        monkeypatch,
        replies.FakeBank(
            {"/aspsps": replies.bank_list(), "/auth": replies.login_reply()}
        ),
    )
    press(monkeypatch, button_id)
    message, link = ready_page.start_bank_login(None, [1], "Another bank", "AT")
    assert message is None
    assert replies.BANK_NAME in text_of(link)
    assert fake.requests[-1].json_body["aspsp"]["name"] == replies.BANK_NAME


# --- covered accounts and linking -----------------------------------------------


@pytest.mark.usefixtures("linking_switched_off")
def test_accounts_are_listed_but_not_linkable_while_linking_is_off(
    ready_page: object,
) -> None:
    """Check: accounts are listed but not linkable while linking is off."""
    add_euro_account()
    save_consent("one", "two")
    shown = bank_area(ready_page)
    text = text_of(shown)
    assert "Konto one" in text
    assert "Konto two" in text
    assert area.LINKING_OFF_TEXT in text
    assert "Link to" not in text
    assert find(shown, area.LINK_CELLS.button_id("one", "EUR")) == []


def link_pressed(
    page: object,
    monkeypatch: pytest.MonkeyPatch,
    choice: str | None,
    service_id: str = "one",
) -> tuple:
    """Helper: press Link in a row with this app account chosen."""
    press(monkeypatch, area.LINK_CELLS.button_id(service_id, "EUR"))
    return page.link_enable_banking_account(
        [1],
        [choice],
        [area.LINK_CELLS.choice_id(service_id, "EUR")],
        [area.LINK_CELLS.cell_id(service_id, "EUR")],
    )


@pytest.mark.usefixtures("linking_switched_off")
def test_a_press_is_refused_while_linking_is_off(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the page hides it and the sync code refuses it."""
    account_id = add_euro_account()
    save_consent("one")
    message, *_rest = link_pressed(ready_page, monkeypatch, str(account_id))
    assert "switched off until a real reply" in text_of(message)
    with database.open_connection() as connection:
        assert links.list_links(connection) == []


def test_accounts_can_be_linked(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: bank accounts in the row's currency are offered, brokerage is not."""
    account_id = add_euro_account()
    add_euro_account("Broker", export_format="schwab_brokerage")
    save_consent("one")
    shown = bank_area(ready_page)
    assert area.LINKING_OFF_TEXT not in text_of(shown)
    [choice] = find(shown, area.LINK_CELLS.choice_id("one", "EUR"))
    assert [option["label"] for option in choice.options] == ["L Town Giro"]

    message, table, cells = link_pressed(ready_page, monkeypatch, str(account_id))
    assert link_cells.LINKED_MESSAGE in text_of(message)
    assert "L Town Giro" in text_of(table)
    assert cells == ["linked to L Town Giro"]
    with database.open_connection() as connection:
        [link] = links.list_links(connection)
    assert (link.service, link.service_account_id) == ("enable_banking", "one")


def test_linking_without_a_choice_asks_for_one(
    ready_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the shared message."""
    message, *_rest = link_pressed(ready_page, monkeypatch, None)
    assert link_cells.CHOOSE_ACCOUNT_MESSAGE in text_of(message)


def test_a_linked_account_missing_after_a_renewal_is_named(ready_page: object) -> None:
    """Check: edge case; its link is kept."""
    account_id = add_euro_account()
    save_consent("one")
    with database.open_connection() as connection:
        links.link_account(connection, account_id, "enable_banking", "one")
    assert "no bank permission covers" not in text_of(bank_area(ready_page))

    save_consent("two")
    text = text_of(bank_area(ready_page))
    assert "L Town Giro: no bank permission covers this account any more" in text
    with database.open_connection() as connection:
        assert len(links.list_links(connection)) == 1


def test_the_page_warns_at_the_top_when_a_permission_ends_soon(
    ready_page: object, data_page: object
) -> None:
    """Check: in the yellow box of Sync & upload."""
    save_consent("one", days=5)
    [box] = find(data_page.layout(), sync_area.SYNC_STATUS_ID)
    assert f"{replies.BANK_NAME}: the permission ends in 5 days" in text_of(box)
    assert "Renew" in text_of(box)
