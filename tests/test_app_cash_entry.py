"""Tests for the cash entry form's pure helpers (invented data only)."""

import dash_bootstrap_components as dbc
import pandas as pd
from conftest import seed_test_categories

from app.components import cash_entry_form as form
from app.database import open_connection
from finance import categories


def test_role_choices_follow_the_direction() -> None:
    """Check: sale for money in; purchase, cost, fee for money out."""
    assert form.role_choices("in") == ["sale"]
    assert form.role_choices("out") == ["purchase", "cost", "fee"]
    assert form.role_choices(None) == []
    assert [o["value"] for o in form.role_select_options("in")] == ["sale"]


def test_account_and_item_options() -> None:
    """Check: accounts show currency; items show their first purchase date."""
    accounts = pd.DataFrame(
        [{"account_id": 2, "name": "Cash box", "currency": "NZD", "owner": "p1"}]
    )
    choices = pd.DataFrame(
        [
            {
                "item_id": 1,
                "name": "Couch",
                "status": "held",
                "first_purchase_date": None,
            },
            {
                "item_id": 2,
                "name": "Van",
                "status": "held",
                "first_purchase_date": "2025-03-14",
            },
        ]
    )

    assert form.account_options(accounts) == [{"label": "Cash box (NZD)", "value": 2}]
    assert form.item_options(choices) == [
        {"label": "Couch", "value": 1},
        {"label": "Van (first bought 2025-03-14)", "value": 2},
    ]


def test_the_category_box_offers_the_list(data_page: object) -> None:
    """Check: a drop-down with a blank first choice, no "+ add another"."""
    with open_connection() as connection:
        seed_test_categories(connection)
        choices = categories.category_choices(connection)
    form_box = form.build_cash_entry_form(
        pd.DataFrame(columns=["account_id", "name", "currency"]),
        pd.DataFrame(columns=["item_id", "label"]),
        choices,
    )

    boxes = [
        part for part in walk(form_box) if getattr(part, "id", "") == form.CATEGORY_ID
    ]

    assert isinstance(boxes[0], dbc.Select)
    values = [option["value"] for option in boxes[0].options]
    assert values == ["", *choices]


def walk(part: object) -> list:
    """Helper: every component inside `part`."""
    if isinstance(part, list | tuple):
        return [found for one in part for found in walk(one)]
    if not hasattr(part, "to_plotly_json"):
        return []
    return [part, *walk(getattr(part, "children", None))]
