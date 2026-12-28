"""Tests for the drawn Sankey: its words, colors and what can be clicked.

The streams are made by hand; all of it is invented.
"""

import json

from dash import html
from household import THREE, TWO, of
from test_visuals import parts_of

from app import theme
from app.visuals import money_flow
from app.visuals.visual import DrawContext
from finance import money_streams, queries
from finance.money_streams import Stream
from finance.people import Household
from finance.queries import ChartTarget

GROUPS = {"Food": 1, "Home": 2}


def income(person: str, cents: int, source: str | None = None) -> Stream:
    """Helper: one income stream."""
    target = ChartTarget("income", person=person, source=source)
    return Stream("in", "income", source or person, cents, person=person, target=target)


def spending(name: str, cents: int, group: str = "Food") -> Stream:
    """Helper: one spending stream."""
    target = ChartTarget("spending", category=name, category_group=group)
    return Stream("out", "spending", name, cents, category_group=group, target=target)


def drawn(
    incoming: list, outgoing: list, left_out: int = 0, who: Household = TWO
) -> html.Div | None:
    """Helper: join the streams and draw them."""
    streams = money_streams.make_streams(incoming, outgoing, left_out, "USD", who)
    context = DrawContext(
        "one",
        "From income to spending",
        "in 2026",
        queries.Filters.for_year(2026),
        {},
        GROUPS,
        who,
    )
    return money_flow.draw(streams, context)


def words(component: object) -> str:
    """Helper: every text inside, with the titles that hold the cents."""
    found = []
    for part in parts_of(component, object):
        children = getattr(part, "children", None)
        found += [c for c in ([children] if isinstance(children, str) else [])]
        if getattr(part, "title", None):
            found.append(part.title)
    return " | ".join(found)


def labels(component: object) -> list:
    """Helper: the labels of the first drawing (wide, closed)."""
    first = parts_of(component, html.Div)
    drawing = next(
        d for d in first if getattr(d, "className", None) == theme.FLOW_WIDE_CLASS
    )
    return [
        one
        for one in parts_of(drawing, object)
        if getattr(one, "className", None) == theme.FLOW_LABEL_CLASS
    ]


def test_names_amounts_and_the_middle() -> None:
    """Check: whole dollars shown, the cents on hover, "Total income"."""
    page = drawn([income("p1", 500_050)], [spending("groceries", 120_000)])
    text = words(page)
    for wanted in (
        "Kira",
        "$5,001",
        "$5,000.50",
        "groceries",
        "$1,200",
        "Kept",
        "Total income",
    ):
        assert wanted in text
    assert "From savings" not in text


def test_the_middle_says_total_when_more_than_income_flows_in() -> None:
    """Check: the middle says total when more than income flows in."""
    text = words(drawn([income("p2", 100)], [spending("rent", 900)]))
    assert "From savings" in text
    assert "Total income" not in text


def test_what_can_be_clicked() -> None:
    """Check: income and spending are buttons; Kept, savings and refunds are not."""
    page = drawn(
        [income("p1", 1000)], [spending("rent", 300, "Home"), spending("toys", -40)]
    )
    kinds = {type(label).__name__ for label in labels(page)}
    assert kinds == {"Button", "Div"}
    for label in labels(page):
        name = label.children[0].children
        is_button = isinstance(label, html.Button)
        assert is_button == (name not in ("Kept", "Refunds above spending"))
        if is_button:
            assert json.loads(getattr(label, "data-part"))["kind"]


def test_a_source_two_people_have_names_its_owner() -> None:
    """Check: a source two people have names its owner."""
    page = drawn(
        [
            income("p1", 900, "Salary"),
            income("p1", 100, "Bonus"),
            income("p2", 800, "Salary"),
        ],
        [],
    )
    text = words(page)
    assert "Salary (Kira)" in text and "Salary (Lennox)" in text
    assert "Bonus (" not in text


def test_source_shades_are_the_persons() -> None:
    """Check: the largest source is darkest."""
    page = drawn([income("p1", 900, "Salary"), income("p1", 100, "Bonus")], [])
    styles = [
        button.style["background"]
        for button in parts_of(page, html.Button)
        if theme.FLOW_STREAM_CLASS in (button.className or "")
    ]
    assert theme.person_source_shade(theme.family_of(TWO, "p1"), 0, 2) in styles
    assert theme.person_source_shade(theme.family_of(TWO, "p1"), 1, 2) in styles


def test_everything_else_holds_its_parts_and_opens() -> None:
    """Check: both states are drawn; the open one is hidden until asked."""
    outgoing = [spending(f"cat{n}", 1000 - n) for n in range(15)]
    page = drawn([income("p1", 100_000)], outgoing)
    states = [
        part
        for part in parts_of(page, html.Div)
        if getattr(part, "data-flow-state", None)
    ]
    assert [getattr(s, "data-flow-state") for s in states] == ["closed", "open"]
    assert [s.hidden for s in states] == [False, True]
    joined = next(label for label in labels(states[0]) if hasattr(label, "data-holds"))
    held = json.loads(getattr(joined, "data-holds"))
    assert [part["category"] for part in held] == ["cat11", "cat12", "cat13", "cat14"]
    assert getattr(joined, "data-opens") == "open"
    assert not hasattr(joined, "data-part")
    assert money_flow.SHOW_FEWER in words(states[1])
    assert "cat14" in words(states[1])


def test_without_small_streams_there_is_one_state() -> None:
    """Check: nothing to open."""
    page = drawn([income("p1", 100)], [spending("rent", 50)])
    states = [
        part
        for part in parts_of(page, html.Div)
        if getattr(part, "data-flow-state", None)
    ]
    assert len(states) == 1


def test_both_widths_are_drawn() -> None:
    """Check: one for a wide card, one for a narrow one."""
    page = drawn([income("p1", 100)], [spending("rent", 50)])
    classes = {getattr(part, "className", None) for part in parts_of(page, html.Div)}
    assert {theme.FLOW_WIDE_CLASS, theme.FLOW_NARROW_CLASS} <= classes


def test_names_are_plain_text() -> None:
    """Check: a name with marks and emoji stays as typed."""
    name = '<b>"Snacks" 🍕</b>'
    page = drawn([income("p1", 100)], [spending(name, 50)])
    assert name in words(page)


def test_nothing_gives_the_quiet_sentence_and_left_out_rows_are_named() -> None:
    """Check: the empty chart, and rows without a rate."""
    assert drawn([], []) is None
    assert "exchange rate" in words(drawn([], [], left_out=2))
    assert "exchange rate" in words(drawn([income("p1", 5)], [], left_out=1))


def test_joint_names_get_more_room() -> None:
    """Check: a wider left side, and for many names also higher rows."""
    spent = [spending("rent", 300, "Home")]
    alone = drawn([income("p1", 1000), income("p2", 1000)], spent)
    pair = drawn([income("p1+p2", 1000), income("p2", 1000)], spent)
    assert theme.FLOW_JOINT_CLASS not in classes_of(alone)
    assert theme.FLOW_JOINT_CLASS in classes_of(pair)
    assert row_heights(alone, 0) == row_heights(pair, 0)

    # Three long names need three lines. The thin stream needs none.
    many = of("Bartholomew", "Clementine", "Maximiliane")
    first, *others = many.person_ids
    crowd = drawn([income(first, 9000), income(many.everyone_id, 9)], spent, who=many)
    single = drawn([income(first, 9000), income(others[0], 9)], spent, who=many)
    assert row_heights(single, 1) == 50.0
    assert row_heights(crowd, 1) > 50.0


def test_each_joint_group_has_its_own_color_as_in_the_other_charts() -> None:
    """Check: for two people the one pair stays as light as it was."""
    for household, wanted in ((THREE, "main"), (TWO, "light")):
        groups = [one for one in household.members if not household.is_person(one)]
        for group in groups:
            page = drawn([income(group, 9000), income("p1", 9)], [], who=household)
            family = theme.family_of(household, group)
            assert getattr(family, wanted) in str(page), group


def test_a_long_name_of_one_person_changes_no_row() -> None:
    """Check: only a joint name makes the rows higher."""
    long = "Interest and dividends from several old investments"
    page = drawn([income("p1", 9000, long), income("p2", 9, long)], [])
    assert row_heights(page, 1) == 50.0


def classes_of(component: object) -> set[str]:
    """Helper: every class name used."""
    names = (
        getattr(part, "className", None) or "" for part in parts_of(component, object)
    )
    return {one for name in names for one in name.split()}


def row_heights(component: object, position: int) -> float:
    """Helper: the height of one row on the left of the narrow drawing."""
    [left, *_rest] = [
        part
        for part in parts_of(component, html.Div)
        if theme.FLOW_LEFT_CLASS == getattr(part, "className", None)
    ][1:]
    label = left.children[position]
    return float(label.style["height"].removesuffix("px"))


def test_one_person_sees_income_by_source() -> None:
    """Check: the other choice is only for somebody to compare with."""
    control = money_flow.INCOME
    assert not control.can_show(of("Kira"))
    assert control.can_show(TWO)
    assert control.value_when_hidden() == money_flow.INCOME_BY_SOURCE


def test_one_person_is_not_named_and_the_total_is_the_same() -> None:
    """Check: one person is not named and the total is the same."""
    alone = of("Kira")
    spent = [spending("food", 60_000)]
    by_person = drawn([income("p1", 100_000)], spent, who=alone)
    by_source = drawn(
        [income("p1", 70_000, "salary"), income("p1", 30_000, "gifts")],
        spent,
        who=alone,
    )
    assert "Kira" in words(by_person)
    assert "Kira" not in words(by_source)
    assert "$1,000.00" in words(by_person)
    assert "$1,000.00" in words(by_source)
