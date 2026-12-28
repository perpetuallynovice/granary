"""Tests for the Connections page's SimpleFIN area.

The display pieces (app/components/simplefin_area.py) are built from invented
values with no database. The Connect callback is called directly on the Data Management
page module (the shared `connections_page` fixture in conftest.py), with a fake
transport: no test touches the network, and every token and address is
invented (tests/simplefin_replies.py).
"""

import datetime
from types import SimpleNamespace

import dash
import dash_bootstrap_components as dbc
import pytest
from simplefin_replies import (
    INVENTED_ACCESS_ADDRESS,
    INVENTED_SETUP_TOKEN,
    SECRET_TEXTS,
    FakeTransport,
    reply,
    use_transport,
)
from simplefin_replies import account as invented_account
from simplefin_replies import connection as invented_connection
from sync_stand_in import synced_row

from app import database, run_mode
from app.components import link_cells, simplefin_area
from finance import credentials, records, uploads, web
from finance.sync import links, simplefin_setup
from finance.sync import records as sync_records
from finance.sync.simplefin_reply import SimpleFinAccount


def text_of(component: object) -> str:
    """Helper: everything inside a component (or a value), as one string."""
    if hasattr(component, "to_plotly_json"):
        return str(component.to_plotly_json())
    return str(component)


def find_by_id(component: object, component_id: object) -> list:
    """Helper: every component under `component` with the given id."""
    found = []
    if getattr(component, "id", None) == component_id:
        found.append(component)
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str):
        return found
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        found.extend(find_by_id(child, component_id))
    return found


def only(component: object, component_id: str) -> object:
    """Helper: the one component with this id."""
    (match,) = find_by_id(component, component_id)
    return match


# --- build_simplefin_area -------------------------------------------------------


def test_not_connected_offers_a_password_field_and_connect() -> None:
    """Check: the token field hides what is typed; Connect is on; no Show button."""
    area = simplefin_area.build_simplefin_area(simplefin_area.STATE_NOT_CONNECTED)

    token_field = only(area, simplefin_area.TOKEN_ID)
    assert isinstance(token_field, dbc.Input)
    assert token_field.type == "password"
    assert only(area, simplefin_area.CONNECT_ID).disabled is False
    assert find_by_id(area, simplefin_area.SHOW_ID) == []
    assert simplefin_area.NOT_CONNECTED_TEXT in text_of(area)


def test_connected_offers_show_and_a_folded_replace_form() -> None:
    """Check: "SimpleFIN is connected", Show, and the field inside a fold."""
    area = simplefin_area.build_simplefin_area(simplefin_area.STATE_CONNECTED)

    assert "SimpleFIN is connected" in text_of(area)
    assert only(area, simplefin_area.SHOW_ID).disabled is False
    (fold,) = [part for part in walk(area) if isinstance(part, dash.html.Details)]
    assert fold.open is False
    assert simplefin_area.REPLACE_TOKEN_TEXT in text_of(fold)
    assert len(find_by_id(fold, simplefin_area.TOKEN_ID)) == 1


def test_debug_mode_says_why_and_turns_connect_and_show_off() -> None:
    """Check: debug mode handles no secret: both buttons are disabled."""
    area = simplefin_area.build_simplefin_area(simplefin_area.STATE_DEBUG)

    assert simplefin_area.DEBUG_MESSAGE in text_of(area)
    assert simplefin_area.DEBUG_MESSAGE == (
        "SimpleFIN setup is off while the app runs in debug mode."
    )
    assert only(area, simplefin_area.CONNECT_ID).disabled is True
    assert only(area, simplefin_area.SHOW_ID).disabled is True


def test_an_unsafe_secret_shows_its_message() -> None:
    """Check: the `UnsafeSecretError` text (path and chmod) is shown."""
    message = "/x/secrets can be read by other users. Run: chmod 700 /x/secrets"

    area = simplefin_area.build_simplefin_area(
        simplefin_area.STATE_UNSAFE, unsafe_message=message
    )

    assert message in text_of(area)


def test_the_area_has_a_message_box_and_an_account_box_in_a_spinner() -> None:
    """Check: the ids the callbacks write to are all present."""
    area = simplefin_area.build_simplefin_area(simplefin_area.STATE_CONNECTED)

    only(area, simplefin_area.MESSAGE_ID)
    only(area, simplefin_area.STATUS_ID)
    (spinner,) = [part for part in walk(area) if isinstance(part, dash.dcc.Loading)]
    assert len(find_by_id(spinner, simplefin_area.ACCOUNTS_ID)) == 1


def walk(component: object) -> list:
    """Helper: a component and everything inside it, as a flat list."""
    parts = [component]
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str):
        return parts
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        parts.extend(walk(child))
    return parts


# --- the Connect callback -------------------------------------------------------


def assert_shows_no_secret(outputs: tuple) -> None:
    """Helper: no output holds any of the invented secret texts."""
    for output in outputs:
        for secret_text in SECRET_TEXTS:
            assert secret_text not in text_of(output)


def test_the_data_page_shows_simplefin_after_the_accounts(
    connections_page: object,
) -> None:
    """Check: only the Enable Banking area comes after it; not connected yet."""
    layout = connections_page.layout()

    area = layout.children[-2]
    assert "SimpleFIN" in text_of(area)
    assert len(find_by_id(area, simplefin_area.CONNECT_ID)) == 1
    assert simplefin_area.NOT_CONNECTED_TEXT in text_of(area)


def test_connect_says_connected_and_clears_the_field(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: success message, empty token field, the area now says connected."""
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS)
    use_transport(monkeypatch, transport)

    outputs = connections_page.connect_simplefin(1, INVENTED_SETUP_TOKEN)

    message, token_value, status_part = outputs
    assert "SimpleFIN connected." in text_of(message)
    assert token_value == ""
    assert "SimpleFIN is connected" in text_of(status_part)
    assert len(transport.requests) == 1
    assert simplefin_setup.is_connected() is True
    assert_shows_no_secret(outputs)
    assert "SimpleFIN is connected" in text_of(connections_page.layout())


def test_connect_with_a_used_token_says_to_make_a_new_one(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the 403 message; the field is cleared anyway."""
    transport = FakeTransport(error=web.ServiceError("SimpleFIN", "refused", 403))
    use_transport(monkeypatch, transport)

    outputs = connections_page.connect_simplefin(1, INVENTED_SETUP_TOKEN)

    message, token_value, status_part = outputs
    assert simplefin_setup.TOKEN_USED_MESSAGE in text_of(message)
    assert token_value == ""
    assert status_part is dash.no_update
    assert_shows_no_secret(outputs)


def test_connect_with_a_bad_token_sends_nothing(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the token is refused before any request; the field is cleared."""
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS)
    use_transport(monkeypatch, transport)

    for token_text in ("not a token", None):
        message, token_value, _ = connections_page.connect_simplefin(1, token_text)

        assert simplefin_setup.NOT_A_TOKEN_MESSAGE in text_of(message)
        assert token_value == ""
    assert transport.requests == []


def test_connect_in_debug_mode_sends_nothing(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: debug mode gives the message and never claims the token."""
    transport = FakeTransport(INVENTED_ACCESS_ADDRESS)
    use_transport(monkeypatch, transport)
    monkeypatch.setattr(run_mode, "_debug_on", True)

    outputs = connections_page.connect_simplefin(1, INVENTED_SETUP_TOKEN)

    message, token_value, status_part = outputs
    assert simplefin_area.DEBUG_MESSAGE in text_of(message)
    assert token_value == ""
    assert status_part is dash.no_update
    assert transport.requests == []
    assert simplefin_setup.is_connected() is False
    assert_shows_no_secret(outputs)


# --- listing, linking and unlinking ---------------------------------------------

LIST_REPLY = reply(
    [
        invented_account("acc-card", "Invented card", "con-1"),
        invented_account("acc-euro", "Invented euros", "con-1", "EUR"),
    ],
    [invented_connection("con-1", "Invented Bank")],
)


def add_bank_account(name: str = "Card", currency: str = "USD") -> int:
    """Helper: an invented bank account in the page's database."""
    with database.open_connection() as connection:
        return records.add_account(
            connection, name, "Test Bank", "p1", currency, "capital_one_card"
        )


def stored_links() -> list[links.AccountLink]:
    """Helper: the links in the page's database."""
    with database.open_connection() as connection:
        return links.list_links(connection)


def press(
    monkeypatch: pytest.MonkeyPatch, triggered_id: object, value: object = 1
) -> None:
    """Helper: pretend Dash says this component fired the callback.

    Dash only answers `ctx.triggered_id` inside a real callback, so the tests
    swap `dash.ctx` for a stand-in.
    """
    fake_context = SimpleNamespace(
        triggered_id=triggered_id, triggered=[{"value": value}]
    )
    monkeypatch.setattr(dash, "ctx", fake_context)


def test_the_account_table_offers_only_free_accounts_in_the_same_currency() -> None:
    """Check: a dropdown for USD, "linked to" for a taken row, a hint for EUR."""
    listed = [
        SimpleFinAccount("acc-1", "Free one", "Invented Bank", "USD"),
        SimpleFinAccount("acc-2", "Taken one", "Invented Bank", "USD"),
        SimpleFinAccount("acc-3", "Euro one", "Invented Bank", "EUR"),
    ]
    existing = [links.AccountLink(1, 5, "My card", "simplefin", "acc-2", True)]
    linkable = [
        links.LinkableAccount(7, "Other card", "p1", "USD"),
        links.LinkableAccount(8, "Kiwi card", "p1", "NZD"),
        links.LinkableAccount(9, "Roth", "p1", "USD", is_brokerage=True),
    ]

    table = simplefin_area.build_account_table(listed, existing, linkable)

    choice = only(table, simplefin_area.choice_id("acc-1", "USD"))
    assert choice.options == [
        {"label": "Other card", "value": "7"},
        {"label": "Roth (brokerage)", "value": "9"},
    ]
    assert find_by_id(table, simplefin_area.choice_id("acc-2", "USD")) == []
    text = text_of(table)
    assert "linked to My card" in text
    assert "No unlinked EUR account. Add one on the Accounts page first." in text


def test_show_sends_one_request_per_press(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: a button that was only just drawn sends nothing."""
    credentials.save_secret("simplefin_access_url", INVENTED_ACCESS_ADDRESS)
    transport = FakeTransport(LIST_REPLY)
    use_transport(monkeypatch, transport)

    connections_page.show_simplefin_accounts(None)
    assert transport.requests == []

    message, table = connections_page.show_simplefin_accounts(1)

    assert len(transport.requests) == 1
    assert "Invented card" in text_of(table)
    assert "Invented euros" in text_of(table)
    assert_shows_no_secret((message, table))


def test_show_says_why_a_refused_request_failed(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: HTTP 403 shows the app's own words."""
    credentials.save_secret("simplefin_access_url", INVENTED_ACCESS_ADDRESS)
    use_transport(
        monkeypatch, FakeTransport(error=web.ServiceError("SimpleFIN", "refused", 403))
    )

    message, table = connections_page.show_simplefin_accounts(1)

    assert "SimpleFIN access was turned off. Connect again" in text_of(message)
    assert table is dash.no_update
    assert_shows_no_secret(message)


def test_show_in_debug_mode_sends_nothing(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: debug mode never reads the secret."""
    transport = FakeTransport(LIST_REPLY)
    use_transport(monkeypatch, transport)
    monkeypatch.setattr(run_mode, "_debug_on", True)

    message, _ = connections_page.show_simplefin_accounts(1)

    assert simplefin_area.DEBUG_MESSAGE in text_of(message)
    assert transport.requests == []


def test_link_links_the_pressed_row_only(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: two rows on the page, one press, one link; no request is sent."""
    card = add_bank_account("Card")
    other = add_bank_account("Other card")
    transport = FakeTransport(LIST_REPLY)
    use_transport(monkeypatch, transport)
    first = simplefin_area.choice_id("acc-1", "USD")
    second = simplefin_area.choice_id("acc-2", "USD")
    press(monkeypatch, simplefin_area.link_button_id("acc-2", "USD"))

    message, links_table, cells = connections_page.link_simplefin_account(
        [None, 1],
        [str(card), str(other)],
        [first, second],
        [
            simplefin_area.cell_id("acc-1", "USD"),
            simplefin_area.cell_id("acc-2", "USD"),
        ],
    )

    (link,) = stored_links()
    assert (link.account_id, link.service_account_id) == (other, "acc-2")
    assert "Linked." in text_of(message)
    assert "Other card" in text_of(links_table)
    assert "linked to Other card" in text_of(cells[1])
    assert "linked to" not in text_of(cells[0])
    assert transport.requests == []


def test_link_shows_the_currency_refusal(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the finance layer's message reaches the page; nothing is linked."""
    card = add_bank_account("Card")
    press(monkeypatch, simplefin_area.link_button_id("acc-euro", "EUR"))

    message, *_ = connections_page.link_simplefin_account(
        [1],
        [str(card)],
        [simplefin_area.choice_id("acc-euro", "EUR")],
        [simplefin_area.cell_id("acc-euro", "EUR")],
    )

    assert "currencies differ (USD and EUR)" in text_of(message)
    assert stored_links() == []


def test_link_without_a_choice_asks_for_one(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: pressing Link with an empty dropdown links nothing."""
    press(monkeypatch, simplefin_area.link_button_id("acc-1", "USD"))

    message, *_ = connections_page.link_simplefin_account(
        [1],
        [None],
        [simplefin_area.choice_id("acc-1", "USD")],
        [simplefin_area.cell_id("acc-1", "USD")],
    )

    assert link_cells.CHOOSE_ACCOUNT_MESSAGE in text_of(message)
    assert stored_links() == []


def test_unlink_removes_the_link_and_keeps_the_history(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: uploads and run results stay; only the link goes."""
    card = add_bank_account()
    with database.open_connection() as connection:
        link_id = links.link_account(connection, card, "simplefin", "acc-1")
        row = synced_row("keep-1", datetime.date(2026, 12, 10), -123, "Invented")
        loaded = uploads.load_sync(connection, card, "simplefin", [row])
        run_id = sync_records.start_run(
            connection, "button", datetime.datetime.now(datetime.UTC)
        )
        sync_records.record_result(
            connection, run_id, card, "simplefin", "done", None, loaded.upload_id
        )
    press(monkeypatch, {"type": "unlink-button", "link": link_id})

    links_table = connections_page.unlink_account([1])

    assert stored_links() == []
    assert "Linked accounts" not in text_of(links_table)
    with database.open_connection() as connection:
        for count_sql in (
            "SELECT COUNT(*) FROM uploads",
            "SELECT COUNT(*) FROM sync_run_accounts",
        ):
            assert connection.execute(count_sql).fetchone()[0] == 1


def test_an_unlink_button_that_was_only_just_drawn_removes_nothing(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: Dash fires callbacks for new buttons; that is not a press."""
    card = add_bank_account()
    with database.open_connection() as connection:
        link_id = links.link_account(connection, card, "simplefin", "acc-1")
    press(monkeypatch, {"type": "unlink-button", "link": link_id}, value=None)

    connections_page.unlink_account([None])

    assert len(stored_links()) == 1
