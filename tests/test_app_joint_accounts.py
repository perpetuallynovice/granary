"""Tests for accounts of several people: their name on screen, and the owners.

The household has three people: Kira (p1), Lennox (p2) and Tarek (p3), who joined later.
All names and amounts are invented.
"""

import sys
from types import SimpleNamespace

import compared_households
import dash
import pytest
from household import NAMES, THREE, THREE_IDS, TWO, of, start_people

from app import theme
from app.components import accounts, people_choice, people_names
from app.database import open_connection
from app.figures import income_by_month, who_paid
from app.visuals import account_parts, account_totals, selection
from finance import db, people, queries, records
from finance.account_totals import BalancePart, CashAccount
from finance.queries import ChartTarget

JOINT = "Joint: Kira and Lennox"


@pytest.fixture
def page(data_page: object) -> object:
    """The Accounts page module, on its own database with two people."""
    return sys.modules[dash.page_registry["pages.data_accounts"]["module"]]


@pytest.fixture
def three(page: object) -> object:
    """The same page after a third person was added."""
    change(people.add_person, NAMES[2], "lime")
    return page


# --- Helpers ---------------------------------------------------------------------


def change(function: object, *arguments: object) -> object:
    """Helper: call a function of `finance/` on the page's database."""
    with open_connection() as connection:
        return function(connection, *arguments)


def walk(component: object) -> list:
    """Helper: a component, or a list of them, and everything inside."""
    if isinstance(component, list | tuple):
        return [part for one in component for part in walk(one)]
    children = getattr(component, "children", None)
    return [component] if children is None else [component, *walk(children)]


def with_id(component: object, wanted: str) -> object | None:
    """Helper: the part with this id, or None."""
    found = [part for part in walk(component) if getattr(part, "id", None) == wanted]
    return found[0] if found else None


def words(component: object) -> str:
    """Helper: all text in a component."""
    return " ".join(part for part in walk(component) if isinstance(part, str))


def owners() -> list[str]:
    """Helper: whose the accounts are, oldest first."""
    with open_connection() as connection:
        rows = connection.execute("SELECT owner FROM accounts ORDER BY account_id")
        return [row[0] for row in rows]


def add(page: object, name: str, owner: object) -> tuple:
    """Helper: press Add account."""
    return page.add_account(1, name, "Bank", owner, "USD", accounts.MANUAL_ONLY, None)


def save(
    page: object,
    monkeypatch: pytest.MonkeyPatch,
    owner: object,
    button: str = accounts.SETTINGS_SAVE_ID,
) -> tuple:
    """Helper: press a button of the first account's settings."""
    monkeypatch.setattr(dash, "ctx", SimpleNamespace(triggered_id=button))
    return page.save_account_settings(1, None, "1", owner, False, "checking")


# --- The name --------------------------------------------------------------------


def test_the_accounts_page_and_the_upload_menu_name_joint_owners(three: object) -> None:
    """Check: a third person changes no account of the other two."""
    change(records.add_account, "Orchard", "Bank", "p1+p2", "USD", "schwab_checking")
    text = words(three.layout())
    assert JOINT in text
    assert "Shared" not in text
    with open_connection() as connection:
        frame = queries.list_account_statuses(connection)
        household = people.read_household(connection)
    [option] = accounts.upload_options(frame, household)
    assert option["label"] == f"Orchard ({JOINT}, Checking)"


def test_charts_name_joint_owners_in_headings_and_keys() -> None:
    """Check: for the investment charts and Account Totals."""
    joint = CashAccount(1, "Orchard", "p1+p2", "checking")
    own = CashAccount(2, "Harbour", "p1", "checking")
    groups = account_parts.by_owner([joint, own], lambda one: one, THREE)
    assert [heading for heading, _items in groups] == ["Kira", JOINT]
    assert account_totals._person_shown("p1+p2", THREE).name == JOINT
    assert account_totals._person_shown("p2", THREE).name == "Lennox"


def test_income_by_month_names_joint_owners() -> None:
    """Check: a line for each owner."""
    found = income_by_month.person_series(["2026-01"], {"p1": [1], "p1+p2": [2]}, THREE)
    assert [one.name for one in found] == ["Kira", JOINT]


def test_the_title_of_a_window_keeps_the_names_alone() -> None:
    """Check: sentences and titles say who it was, without "Joint"."""
    part = ChartTarget("spending", month="2026-01", counted_person="p1+p2")
    assert selection.words(part, TWO) == "Paid by Kira and Lennox, January 2026"
    assert selection.words(BalancePart("p1+p2"), TWO) == "Kira and Lennox"


# --- Choosing the owners ---------------------------------------------------------


@pytest.mark.parametrize(
    ("household", "labels"),
    [(TWO, ["Kira", "Lennox", JOINT])],
)
def test_two_people_have_a_menu(household: object, labels: list[str]) -> None:
    """Check: as today. Nobody is chosen for a new account."""
    form = accounts.build_add_account_form(household)
    menu = with_id(form, accounts.OWNER_ID)
    assert [one["label"] for one in menu.options] == labels
    assert getattr(menu, "value", None) is None
    assert "Owner" in words(form).split()
    assert with_id(form, accounts.OWNER_LINE_ID) is None


def test_one_person_is_not_asked() -> None:
    """Check: the menu is there for the callback, out of sight."""
    form = accounts.build_add_account_form(of("Ana"))
    menu = with_id(form, accounts.OWNER_ID)
    assert menu.className == people_choice.HIDDEN_CLASS
    assert getattr(menu, "value", None) is None
    assert "Owner" not in words(form).split()


def test_one_person_has_no_heading_and_no_name(page: object) -> None:
    """Check: on Accounts and in the menu of Sync & upload."""
    change(start_people, ("p1",))
    assert "Added" in words(add(page, "Orchard", None)[0])
    text = words(page.layout())
    assert "Orchard" in text
    assert "Kira" not in text
    account = {"name": "Orchard", "owner": "p1"}
    alone = people_names.account_label(of("Ana"), account, "Checking")
    assert alone == "Orchard (Checking)"
    assert people_names.account_label(TWO, account, "Checking") == (
        "Orchard (Kira, Checking)"
    )


def test_three_people_have_a_box_each(three: object) -> None:
    """Check: the settings start with the stored owners."""
    form = with_id(three.layout(), accounts.OWNER_ID)
    assert type(form).__name__ == "Checklist"
    assert form.value == []
    change(records.add_account, "Orchard", "Bank", "p1+p2", "USD")
    opened = three.layout(open="1")
    assert with_id(opened, accounts.SETTINGS_OWNER_ID).value == ["p1", "p2"]
    assert with_id(opened, accounts.SETTINGS_OWNER_LINE_ID).children == JOINT
    # Nothing is asked for in the form for a new account before anybody has ticked.
    assert with_id(opened, accounts.OWNER_LINE_ID).children == ""


def test_the_line_under_the_boxes() -> None:
    """Check: the words of the picture."""
    assert accounts.owner_line(THREE, ["p2", "p1"]) == JOINT
    assert accounts.owner_line(THREE, ["p1"]) == ""
    assert accounts.owner_line(THREE, []) == "Tick at least one owner."


def test_eight_people_can_own_an_account_together(page: object) -> None:
    """Check: eight people can own an account together."""
    for number in range(6):
        change(people.add_person, f"Name{number}", "grey")
    everybody = list(change(people.read_household).person_ids)
    assert len(everybody) == 8
    add(page, "All", everybody)
    add(page, "Five", everybody[3:])
    household = change(people.read_household)
    stored = [set(household.members[owner]) for owner in owners()]
    assert stored == [set(everybody), set(everybody[3:])]


@pytest.mark.parametrize("ticked", [["p3"], ["p2", "p3"], ["p1", "p2", "p3"]])
def test_any_of_three_people_can_own_a_new_account(three: object, ticked: list) -> None:
    """Check: any of three people can own a new account."""
    message, *_rest = add(three, "Orchard", ticked)
    # The first account of all also gets the two ways to bring in transactions.
    assert message.children[0].children == "Added Orchard."
    household = change(people.read_household)
    assert set(household.members[owners()[0]]) == set(ticked)


def test_a_new_account_without_owners_is_refused(three: object) -> None:
    """Check: the sentence of the boxes. Nothing is stored."""
    for nobody in (None, []):
        [message], *_rest = add(three, "Orchard", nobody)
        assert message.children == "Tick at least one owner."
    assert owners() == []


def test_new_owners_are_saved_after_the_question(
    three: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: until then there is not even a set for them."""
    change(records.add_account, "Orchard", "Bank", "p1+p2", "USD")
    [warning], button, _cards = save(three, monkeypatch, ["p2", "p3"])
    assert "from Kira and Lennox to Lennox and Tarek," in words(warning)
    assert button == accounts.CONFIRM_SHOWN_CLASS
    assert owners() == ["p1+p2"]
    assert "p2+p3" not in change(people.read_household).members

    save(three, monkeypatch, ["p2", "p3"], accounts.SETTINGS_CONFIRM_ID)
    assert owners() == ["p2+p3"]
    # The same owners again need no question.
    _message, button, _cards = save(three, monkeypatch, ["p3", "p2"])
    assert button == accounts.CONFIRM_HIDDEN_CLASS


def test_settings_without_owners_are_refused(
    three: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: nobody, and somebody who was removed in another window."""
    change(records.add_account, "Orchard", "Bank", "p1", "USD")
    for wrong in ([], None, ["p1", "p9"]):
        reason = records.GONE_OWNER_MESSAGE if wrong else records.TICK_OWNER_MESSAGE
        for button in (accounts.SETTINGS_SAVE_ID, accounts.SETTINGS_CONFIRM_ID):
            message, shown, _cards = save(three, monkeypatch, wrong, button)
            assert message.children == reason
            assert shown == accounts.CONFIRM_HIDDEN_CLASS
    assert owners() == ["p1"]


def test_a_changed_box_takes_the_question_away(three: object) -> None:
    """Check: the button only confirms what its question said."""
    hidden, message = three.forget_waiting_confirmation(["p2"], False, "checking")
    assert (hidden, message) == (accounts.CONFIRM_HIDDEN_CLASS, None)


def test_a_menu_opened_before_the_third_person_still_works(three: object) -> None:
    """Check: a window that still shows the menu sends the id of a set."""
    household = change(people.read_household)
    assert people_choice.chosen_people(household, "p1+p2") == ["p1", "p2"]
    add(three, "Orchard", "p1+p2")
    assert owners() == ["p1+p2"]


def test_an_owner_who_was_removed_meanwhile_is_named_as_the_reason() -> None:
    """Check: somebody is ticked, so the screen must not ask to tick somebody."""
    assert records.owner_problem(THREE, ["gone"]) == records.GONE_OWNER_MESSAGE
    assert records.owner_problem(THREE, []) == records.TICK_OWNER_MESSAGE


# --- A color for each group ----------------------------------------------------------


def test_a_group_has_the_same_color_everywhere() -> None:
    """Check: three people and four groups are seven colors."""
    connection = db.connect(":memory:")
    db.create_schema(connection)
    compared_households.three_with_four_groups(connection)
    people.choose_color(connection, THREE_IDS[2], "lime")
    household = people.read_household(connection)
    owners_shown = list(household.members)
    colors = {one: theme.family_of(household, one).main for one in owners_shown}
    assert len(owners_shown) == len(set(colors.values())) == 7

    months = ["2026-01"]
    by_owner = {one: {months[0]: 100} for one in owners_shown}
    data = queries.WhoPaid("USD", months, owners_shown, by_owner, [], 0)
    lines = who_paid.lines(data, False, household)
    assert {line.key: line.color for line in lines} == colors
    [together] = who_paid.lines(data, True, household)
    assert together.color == theme.SHARED_COLOR
    series = income_by_month.person_series(
        months, {one: [100] for one in owners_shown}, household
    )
    assert [one.color for one in series] == list(colors.values())
    for owner, color in colors.items():
        assert account_totals._person_shown(owner, household).color == color
        [heading] = accounts._owner_heading(household, owner)
        dot = heading.children[0]
        # A person and the first pair have a class for it, the others the color itself.
        if len(household.members[owner]) == 1 or color == theme.SHARED_COLOR:
            family = household.color_family_of(owner)
            assert dot.className == theme.OWNER_DOT_CLASSES[family]
            assert not hasattr(dot, "style")
        else:
            assert dot.style == {"background": color}
    connection.close()
