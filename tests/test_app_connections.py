"""Tests for the Connections page's two folded cards.

The forms inside the cards are tested in test_app_simplefin.py and
test_app_enable_banking.py. Every name here is invented, and no test touches
the network.
"""

import dash
import pytest

from app import database
from app.components import connection_card, sync_area
from finance import data_status, records
from finance.sync import links
from finance.sync.consents import ConsentLine


def text_of(component: object) -> str:
    """Helper: everything inside a component (or a list), as one string."""
    if isinstance(component, list | tuple):
        return " ".join(text_of(part) for part in component)
    if hasattr(component, "to_plotly_json"):
        return str(component.to_plotly_json())
    return str(component)


def cards(layout: object) -> list:
    """Helper: the page's cards, under the heading."""
    return layout.children[1:]


def link_a_card() -> None:
    """Helper: an invented account linked to SimpleFIN."""
    with database.open_connection() as connection:
        account_id = records.add_account(
            connection, "Invented card", "Bank", "p1", "USD", "capital_one_card"
        )
        links.link_account(connection, account_id, "simplefin", "acc-1")


def test_both_services_are_one_folded_card_each(connections_page: object) -> None:
    """Check: both services are one folded card each."""
    simplefin_card, bank_card = cards(connections_page.layout())

    assert not simplefin_card.open and not bank_card.open
    assert "SimpleFIN" in text_of(simplefin_card.children[0])
    assert connection_card.NOT_CONNECTED_TEXT in text_of(simplefin_card.children[0])
    assert "Enable Banking" in text_of(bank_card.children[0])
    assert connection_card.NOT_SET_UP_TEXT in text_of(bank_card.children[0])


@pytest.mark.parametrize(
    ("address", "opened"),
    [
        ("simplefin", [True, False]),
        ("enable_banking", [False, True]),
        ("nonsense", [False, False]),
    ],
)
def test_the_address_opens_one_card(
    connections_page: object, address: str, opened: list[bool]
) -> None:
    """Check: `?open=`; an unknown value is ignored."""
    layout = connections_page.layout(open=address)

    assert [card.open for card in cards(layout)] == opened


def test_a_linked_account_sits_inside_its_own_service(
    connections_page: object,
) -> None:
    """Check: a linked account sits inside its own service."""
    link_a_card()

    simplefin_card, bank_card = cards(connections_page.layout())

    assert "Invented card" in text_of(simplefin_card)
    assert "Unlink" in text_of(simplefin_card)
    assert "Invented card" not in text_of(bank_card)


def test_unlinking_redraws_both_services_lists(
    connections_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the callback answers for both boxes, and a redraw does nothing."""
    monkeypatch.setattr(connections_page, "_was_pressed", lambda: False)

    assert connections_page.unlink_account([None]) == (dash.no_update,) * 2


def test_the_state_lines_can_be_redrawn(connections_page: object) -> None:
    """Check: they are rewritten after a link or a new permission."""
    link_a_card()

    simplefin_line, bank_line = connections_page.refresh_state_lines(None)

    assert "Not connected" in text_of(simplefin_line)
    assert "Not set up" in text_of(bank_line)


def test_a_connected_service_counts_its_accounts_and_names_the_end() -> None:
    """Check: the closed card says what matters."""
    ends = ConsentLine("Invented Bank", "DE", "until 17 Jun 2027")

    assert connection_card.connected_words(1, []) == ["Connected", "1 linked account"]
    assert connection_card.connected_words(2, [ends]) == [
        "Connected",
        "2 linked accounts",
        "Invented Bank permission ends 17 Jun 2027",
    ]


def test_a_service_that_needs_you_says_so_in_words() -> None:
    """Check: the color is not the only sign."""
    shown = connection_card.build_state(["Connected"], data_status.DOT_NEEDS_YOU)

    assert "needs you" in text_of(shown)
    assert "needs you" not in text_of(
        connection_card.build_state(["Connected"], data_status.DOT_OK)
    )


def test_requests_are_counted_inside_the_card_only_when_some_were_sent() -> None:
    """Check: requests are counted inside the card only when some were sent."""
    shown = connection_card.request_count_text("simplefin", {"simplefin": 3})

    assert shown.children == "Requests in the last sync: 3"
    assert connection_card.request_count_text("enable_banking", {}) is None


def test_each_service_has_its_own_box_of_links() -> None:
    """Check: the two ids differ, and filtering keeps one service."""
    link = links.AccountLink(1, 1, "Invented", "simplefin", "a", True)

    assert sync_area.links_box_id("simplefin") != sync_area.links_box_id("x")
    assert sync_area.service_links([link], "simplefin") == [link]
    assert sync_area.service_links([link], "enable_banking") == []
