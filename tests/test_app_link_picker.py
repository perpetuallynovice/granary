"""Tests for the link picker's pure helpers (invented data only)."""

import pandas as pd

from app.components import link_picker_view as view
from finance import linking, search
from finance.linking import LinkPlan


def results_frame(rows: list[dict]) -> pd.DataFrame:
    """Helper: a results table with every column."""
    complete = []
    for row in rows:
        full = dict.fromkeys(search.RESULT_COLUMNS)
        full.update(row)
        complete.append(full)
    frame = pd.DataFrame(complete, columns=search.RESULT_COLUMNS)
    return frame.astype({"amount_cents": "Int64"})


def test_result_rows_labels_and_money() -> None:
    """Check: money text, "in Van" for linked results, the key as row ID."""
    frame = results_frame(
        [
            {
                "result_key": "row-3",
                "kind": "row",
                "label": "2026-03-14 · Card · TEST SHOP",
                "amount_cents": -840000,
                "currency": "USD",
                "linked_item_name": "Van",
            },
            {
                "result_key": "piece-4-9",
                "kind": "piece",
                "label": "2026-03-14 · Card · HARDWARE · piece 1 of 2",
                "amount_cents": -6000,
                "currency": "USD",
            },
            {"result_key": "item-2", "kind": "item", "label": "Couch"},
        ]
    )

    rows = view.result_rows(frame)

    assert [row["row_key"] for row in rows] == ["row-3", "piece-4-9", "item-2"]
    assert rows[0]["label"].endswith("· in Van")
    assert rows[0]["amount_text"] == "-8,400.00 USD"
    assert "piece 1 of 2" in rows[1]["label"]
    assert rows[1]["linked_item_name"] is None
    assert rows[2]["amount_text"] == ""


def question_ids(plan: LinkPlan) -> set[str]:
    """Helper: the IDs of the questions that are visible for a plan."""
    return view.visible_questions(plan)


def test_only_the_needed_questions_are_visible() -> None:
    """Check: each plan shows only the questions it needs."""
    new_item = LinkPlan("new_item", "m", suggested_name="TEST VAN", role_needed=True)
    merge = LinkPlan("merge", "m", merge_item_ids=(1, 2))
    move = LinkPlan("move_pieces", "m", pieces_to_move=2, role_needed=True)
    join = LinkPlan("join", "m", target_item_id=1)
    refused = LinkPlan("refused", "m")

    assert question_ids(new_item) == {view.NAME_ID, view.ROLE_ID}
    assert question_ids(merge) == {view.KEEP_ID}
    assert question_ids(move) == {view.MOVE_ID, view.ROLE_ID}
    assert question_ids(join) == set()
    assert question_ids(refused) == set()


def find_component(children: list, component_id: str):
    """Helper: find an input by ID inside plan_section's output."""
    for wrapper in children[1:]:
        stack = [wrapper]
        while stack:
            part = stack.pop()
            if getattr(part, "id", None) == component_id:
                return wrapper, part
            inner = getattr(part, "children", None)
            if isinstance(inner, list):
                stack.extend(inner)
            elif inner is not None:
                stack.append(inner)
    raise AssertionError(component_id)


def test_plan_section_presets_the_name_and_role() -> None:
    """Check: the name box is prefilled; the role is preset to the suggestion."""
    plan = LinkPlan(
        "new_item",
        "A new item will be created.",
        suggested_name="TEST VAN",
        role_needed=True,
        suggested_role="purchase",
    )

    children = view.plan_section(plan)

    assert children[0].children == plan.message
    _, name_box = find_component(children, view.NAME_ID)
    _, role_select = find_component(children, view.ROLE_ID)
    assert name_box.value == "TEST VAN"
    assert role_select.value == "purchase"
    hidden_wrapper, _ = find_component(children, view.KEEP_ID)
    assert hidden_wrapper.className == view.HIDDEN_CLASS


def test_merge_section_names_the_two_items() -> None:
    """Check: the keep-which radio offers both item names."""
    plan = linking.LinkPlan("merge", "m", merge_item_ids=(4, 7))

    children = view.plan_section(plan, {4: "Van", 7: "Old van"})

    _, radio = find_component(children, view.KEEP_ID)
    assert [option["label"] for option in radio.options] == ["Van", "Old van"]
    assert [option["value"] for option in radio.options] == [4, 7]


def test_answers_from_inputs() -> None:
    """Check: inputs become apply_link keyword arguments; blanks mean no answer."""
    assert view.answers_from_inputs("cost", "  Van ", None, False) == {
        "role": "cost",
        "new_item_name": "Van",
        "keep_item_id": None,
        "move_pieces": False,
    }
    assert view.answers_from_inputs(None, "", 7, True) == {
        "role": None,
        "new_item_name": None,
        "keep_item_id": 7,
        "move_pieces": True,
    }
    assert view.answers_from_inputs(None, None, None, None)["move_pieces"] is False


def test_refund_instead_is_there_for_money_in_only() -> None:
    """Check: money out can never be a refund."""
    assert view.refund_instead_class(500) != view.HIDDEN_CLASS
    assert view.refund_instead_class(-500) == view.HIDDEN_CLASS
