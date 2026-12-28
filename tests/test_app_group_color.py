"""Tests for choosing the color of a category group on Categories.

All data is invented: Toys in the group Hobbies, and Cinema in the group Fun.
"""

import datetime
import json
import sys
from types import SimpleNamespace

import dash
import pytest
from plotly.utils import PlotlyJSONEncoder

from app import theme
from app.components import category_panel
from app.database import open_connection
from app.visuals import catalog, money_flow
from app.visuals import page as visuals_page
from app.visuals.visual import PlaceSettings
from finance import categories, group_colors, people, records
from finance.queries import TARGET_SPENDING, ChartTarget

TODAY = datetime.date.today()


@pytest.fixture
def page(data_page: object) -> object:
    """The Categories page module, on a database with two groups and two purchases."""
    with open_connection() as connection:
        categories.add_category(connection, "Toys", "Hobbies")
        categories.add_category(connection, "Cinema", "Fun")
        account = records.add_account(connection, "Card", "Bank", "p1", "USD")
        for cents, category in ((-4550, "Toys"), (-1200, "Cinema"), (90000, "Toys")):
            row = records.add_transaction(
                connection, account, TODAY, cents, "USD", category
            )
            records.set_override(connection, row, category)
    return sys.modules[dash.page_registry["pages.categories"]["module"]]


def numbers() -> dict[str, int]:
    """Helper: every group's color number."""
    with open_connection() as connection:
        return group_colors.read_numbers(connection)


def walk(component: object) -> list:
    """Helper: a component, or a list of them, and everything inside."""
    if isinstance(component, list | tuple):
        return [part for one in component for part in walk(one)]
    children = getattr(component, "children", None)
    return [component] if children is None else [component, *walk(children)]


def with_id(component: object, wanted: str) -> object:
    """Helper: the one part with this id."""
    [found] = [part for part in walk(component) if getattr(part, "id", None) == wanted]
    return found


def open_form(page: object, monkeypatch: pytest.MonkeyPatch) -> object:
    """Helper: open the form that renames and colors the group of Toys."""
    clicked = SimpleNamespace(
        triggered_id={"form": category_panel.RENAME_GROUP}, triggered=[{"value": 1}]
    )
    monkeypatch.setattr(page, "ctx", clicked)
    return page.open_form([1], "Toys")


def drawn(key: str, focus: ChartTarget | None = None) -> str:
    """Helper: one chart of Overview as text."""
    visual = catalog.find(key)
    with open_connection() as connection:
        household = people.read_household(connection)
    settings = PlaceSettings.from_store(visual, {"dates": "this_year"}, household)
    body = visuals_page.draw_visual(visual, "one", settings, "with_purchase", focus)
    return json.dumps(body, cls=PlotlyJSONEncoder)


def shown_color(key: str, number: int) -> str:
    """Helper: a group's color as a chart draws it; the Sankey's streams are paler."""
    color = theme.GROUP_COLORS[number - 1]
    if key == "money-flow":
        return theme.blend(color, theme.CARD_COLOR, money_flow.STREAM_PALENESS)
    return color


def test_the_form_offers_every_color_and_says_whose_it_is(page, monkeypatch) -> None:
    """Check: the form offers every color and says whose it is."""
    form = open_form(page, monkeypatch)
    row = with_id(form, category_panel.GROUP_COLOR_ID)
    assert [one["value"] for one in row.options] == list(range(1, 15))
    assert row.value == numbers()["Hobbies"]
    said = {one["value"]: one["label"][2].children for one in row.options}
    names = {one["value"]: one["label"][1].children for one in row.options}
    assert said[numbers()["Hobbies"]] == "Hobbies"
    assert said[numbers()["Fun"]] == "Fun"
    assert said[14] == "free"
    assert names[2] == "Teal"


def test_the_page_says_which_group_gets_another_color(page: object) -> None:
    """Check: nothing is said for a free color or its own."""
    found = numbers()
    old = theme.GROUP_COLOR_LABELS[found["Hobbies"] - 1].lower()
    note = page.show_group_color_note(found["Fun"], "Hobbies")
    assert note == f"Fun gets {old} instead."
    for number in (14, found["Hobbies"], None):
        assert page.show_group_color_note(number, "Hobbies") == ""


def test_a_used_color_is_swapped_when_saved(page: object) -> None:
    """Check: with a new name in the same form."""
    before = numbers()
    message, _rows, question = page.save_group_name(
        1, "Toys", "Hobbies", "Leisure", before["Fun"], before["Hobbies"]
    )
    assert question is None
    assert message.children == category_panel.GROUP_SAVED_MESSAGE
    after = numbers()
    assert after["Leisure"] == before["Fun"]
    assert after["Fun"] == before["Hobbies"]


def test_a_color_nobody_touched_is_not_saved_again(page: object) -> None:
    """Check: another window swapped the colors while the form was open."""
    before = numbers()
    page.save_group_name(1, "Toys", "Hobbies", "Hobbies", 14, before["Hobbies"])
    page.save_group_name(
        1, "Toys", "Hobbies", "Leisure", before["Hobbies"], before["Hobbies"]
    )
    assert numbers()["Leisure"] == 14


def test_charts_use_the_new_color(page: object) -> None:
    """Check: Where the money went, the Sankey, and Income by month."""
    part = ChartTarget(TARGET_SPENDING, category_group="Hobbies")
    charts = (
        ("where-money-went", None),
        ("money-flow", None),
        ("income-by-month", part),
    )
    before = numbers()["Hobbies"]
    for key, focus in charts:
        text = drawn(key, focus)
        assert shown_color(key, before) in text, key
        assert shown_color(key, 14) not in text, key
    page.save_group_name(1, "Toys", "Hobbies", "Hobbies", 14, before)
    for key, focus in charts:
        assert shown_color(key, 14) in drawn(key, focus), key


def test_the_question_before_joining_speaks_of_a_chosen_color(page: object) -> None:
    """Check: a chosen color is not dropped in silence."""
    before = numbers()
    color = before["Hobbies"]
    said = "It keeps the color of 'Fun'."
    *_rest, question = page.save_group_name(1, "Toys", "Hobbies", "Fun", 14, color)
    assert said in str(question)
    *_rest, question = page.save_group_name(1, "Toys", "Hobbies", "Fun", color, color)
    assert said not in str(question)
    assert numbers() == before
