"""Tests for the bank sync display pieces: the status card and linked accounts.

These build components from invented values; no database and no app are needed.
The page's callbacks are tested in tests/test_app_startup.py, where the app is
created once.
"""

import dash_bootstrap_components as dbc
import pytest
from dash import html

from app import theme
from app.components import data_status_view, sync_area
from finance import data_status
from finance.sync import links, problems


def text_of(component: object) -> str:
    """Helper: everything inside a component, as one string."""
    return str(component.to_plotly_json())


def make_link(link_id: int = 1, automatic_sync: bool = True) -> links.AccountLink:
    """Helper: an invented account link."""
    return links.AccountLink(
        link_id, 10 + link_id, f"Card {link_id}", "simplefin", "x", automatic_sync
    )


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


def test_the_links_table_has_one_switch_per_link_with_a_pattern_id() -> None:
    """Check: a switch per link, on or off as stored."""
    table = sync_area.build_links_table([make_link(1, True), make_link(2, False)])

    first = find_by_id(table, {"type": "auto-sync-switch", "link": 1})
    second = find_by_id(table, {"type": "auto-sync-switch", "link": 2})
    assert first[0].value is True
    assert second[0].value is False
    assert "Linked accounts" in text_of(table)


# --- Unlink ---------------------------------------------------------------------


def test_the_links_table_has_an_unlink_button_per_row() -> None:
    """Check: each linked account can be unlinked (on the Connections page)."""
    table = sync_area.build_links_table([make_link(1), make_link(2)])

    for link_id in (1, 2):
        [button] = find_by_id(table, {"type": "unlink-button", "link": link_id})
        assert button.children == "Unlink"


@pytest.mark.parametrize(
    ("sign_status", "checked_at", "words"),
    [
        ("unchecked", None, "waiting for a matching CSV"),
        ("confirmed", "2026-12-16T12:00:00+00:00", "confirmed 16 Dec 2026"),
        (
            "refused",
            "2026-12-16T12:00:00+00:00",
            "does not match the CSV (16 Dec 2026)",
        ),
    ],
)
def test_the_links_table_shows_each_sign_check_state(
    sign_status: str, checked_at: str | None, words: str
) -> None:
    """Check: the words for each state."""
    link = links.AccountLink(
        1, 11, "Card 1", "simplefin", "x", True, sign_status, checked_at
    )

    text = text_of(sync_area.build_links_table([link]))

    assert "Sign check" in text
    assert words in text


def test_a_brokerage_link_needs_no_sign_check() -> None:
    """Check: it never waits for a CSV."""
    link = links.AccountLink(1, 1, "Roth", "simplefin", "x", True, is_brokerage=True)
    text = text_of(sync_area.build_links_table([link]))
    assert "Not needed" in text
    assert "waiting" not in text


def test_the_result_box_lists_each_line() -> None:
    """Check: `build_result` shows the lines; no line means no box."""
    shown = text_of(sync_area.build_result(["one", "two"]))
    assert "one" in shown and "two" in shown
    assert sync_area.build_result([]) is None


# --- the status card --------------------------------------------------------------


def overview(**changes: object) -> data_status.Overview:
    """Helper: a quiet overview, with changes applied."""
    values: dict = {
        "headline": "Up to date",
        "last_sync_text": "Today, 08:47 · 5 new transactions",
        "new_count": 5,
        "problems": [],
        "lines": [data_status.AccountLine(1, "Card 1", "ok", "5 new")],
        "has_links": True,
    }
    values.update(changes)
    return data_status.Overview(**values)


def card(value: data_status.Overview, debug: bool = False) -> html.Div:
    """Helper: the card's pieces in one block, so they can be searched."""
    return html.Div(data_status_view.build(value, debug))


def buttons(component: object) -> list:
    """Helper: every button under a component."""
    found = [component] if isinstance(component, dbc.Button) else []
    children = getattr(component, "children", None)
    if children is None or isinstance(children, str):
        return found
    if not isinstance(children, list | tuple):
        children = [children]
    for child in children:
        found.extend(buttons(child))
    return found


def test_a_good_day_has_no_yellow_box_and_a_folded_list() -> None:
    """Check: a good day has no yellow box and a folded list."""
    text = text_of(card(overview()))

    assert "Up to date" in text
    assert "5 new transactions" in text
    assert "See the account" in text
    assert theme.NEEDS_BOX_CLASS not in text
    assert buttons(card(overview())) == []


def test_each_kind_of_line_has_its_button() -> None:
    """Check: each kind of line has its button."""
    found = [
        problems.Problem("Gap", "upload_csv", "Gap", 4),
        problems.Problem("Ends soon", "renew", "Ends", service="enable_banking"),
        problems.Problem("Not set up", "connections", "Off", 5, "simplefin"),
        problems.Problem("Unreachable", "sync", "Not read", 6),
        problems.Problem("No button", None, "None"),
    ]

    upload, renew, connections, sync = buttons(card(overview(problems=found)))

    assert upload.id == {"type": "problem-upload", "line": 0, "account": 4}
    assert upload.href == "#upload-card"
    assert renew.href == "/data/connections?open=enable_banking"
    assert connections.href == "/data/connections?open=simplefin"
    assert sync.id == {"type": "problem-sync", "line": 3}


@pytest.mark.parametrize(("debug", "has_links"), [(True, True), (False, False)])
def test_no_sync_button_in_debug_mode_or_with_nothing_linked(
    debug: bool, has_links: bool
) -> None:
    """Check: no sync button in debug mode or with nothing linked."""
    found = [problems.Problem("Unreachable", "sync", "Not read", 6)]

    shown = card(overview(problems=found, has_links=has_links), debug)

    assert buttons(shown) == []
    assert "Unreachable" in text_of(shown)


def test_every_dot_has_words_for_a_screen_reader() -> None:
    """Check: the color is not the only sign."""
    lines = [
        data_status.AccountLine(1, "A", "ok", "5 new"),
        data_status.AccountLine(2, "B", "needs_you", "Needs a CSV"),
        data_status.AccountLine(3, "C", "waiting", "Not checked yet"),
    ]

    text = text_of(card(overview(lines=lines)))

    for words in ("Fine:", "Needs you:", "Waiting:", "See all 3 accounts"):
        assert words in text
