"""Tests for which lists use which of the two shared heights.

A list of transactions is given its height when its page or window is built, so these
tests build the pieces and read the height, without a browser. What the browser then
makes of it is checked in `test_app_transactions_browser.py`.
"""

import sys

import dash

from app import theme
from app.components import flights_view, link_picker_view, refund_window, review_view
from app.main import APP_FOLDER


def heights(component: object) -> dict[str, str | None]:
    """Give the height of every grid inside a component, by the grid's id."""
    found = {}
    waiting = [component]
    while waiting:
        part = waiting.pop()
        if isinstance(part, (list, tuple)):
            waiting.extend(part)
            continue
        if type(part).__name__ == "AgGrid":
            found[part.id] = part.style.get("height")
        children = getattr(part, "children", None)
        if children is not None:
            waiting.append(children)
    return found


def test_full_page_lists_use_the_page_rules(dash_app: dash.Dash) -> None:
    """Check: Transfers fills the window; Review also leaves room for its line."""
    transfers = sys.modules[dash.page_registry["pages.transfers"]["module"]]

    found = heights(transfers.layout())
    assert len(found) == 2
    assert set(found.values()) == {theme.PAGE_LIST_HEIGHT}

    view = review_view.ReviewView(next(iter(review_view.SHOW_LABELS)), False)
    review = heights(review_view._list_grid(view, []))

    assert list(review.values()) == [theme.LINE_LIST_HEIGHT]


def test_window_lists_use_the_window_rule(dash_app: dash.Dash) -> None:
    """Check: the lists for linking items, refunds and flights grow with the window."""
    link = heights(link_picker_view.build_link_window())
    refund = heights(refund_window.build_refund_window())
    tickets = heights(flights_view.build_tickets_window())

    assert link[link_picker_view.RESULTS_ID] == theme.WINDOW_LIST_HEIGHT
    assert refund[refund_window.RESULTS_ID] == theme.WINDOW_LIST_HEIGHT
    assert tickets[flights_view.TICKETS_RESULTS_ID] == theme.WINDOW_LIST_HEIGHT


def test_the_tickets_window_keeps_more_room_above_its_list() -> None:
    """Check: the style sheet names the Tickets window by the id it really has."""
    style_sheet = (APP_FOLDER / "assets" / "fern.css").read_text()

    rule = f"#{flights_view.TICKETS_WINDOW_ID} {{ --fern-window-list-room:"

    assert rule in style_sheet


# Every place that may use each rule, and how often. Any other list (rules, places,
# stays, Break up lines, ...) must keep its own height.
PAGE_RULE_USERS = {
    "pages/items.py": 1,
    "pages/transfers.py": 2,
}
LINE_RULE_USERS = {
    "components/review_view.py": 1,
    "pages/transactions.py": 1,
}
WINDOW_RULE_USERS = {
    "components/flights_view.py": 1,
    "components/link_picker_view.py": 1,
    "components/refund_window.py": 1,
}


def uses_of(name: str) -> dict[str, int]:
    """Count where the app's files take a height from `theme`, such as `GRID_HEIGHT`."""
    found = {}
    for path in APP_FOLDER.rglob("*.py"):
        count = path.read_text().count(f"theme.{name}")
        if count:
            found[path.relative_to(APP_FOLDER).as_posix()] = count
    return found


def test_no_other_list_uses_the_new_rules() -> None:
    """Check: 051, only the lists of transactions got longer."""
    assert uses_of("PAGE_LIST_HEIGHT") == PAGE_RULE_USERS
    assert uses_of("LINE_LIST_HEIGHT") == LINE_RULE_USERS
    assert uses_of("WINDOW_LIST_HEIGHT") == WINDOW_RULE_USERS
