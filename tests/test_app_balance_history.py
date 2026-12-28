"""Tests for the "Past balances" of an opened account (invented data only).

The page's callbacks are called directly, as Dash would call them, on the
page's own empty test database (the `accounts_page` fixture).
"""

import datetime
import types

import dash
import pytest

from app import database
from app.components import balance_history_area as area
from finance import queries, records

JUNE_30 = "2025-06-30"


def _text_of(component: object) -> str:
    """Helper: all text inside a component (or list of them), as one string."""
    if isinstance(component, list):
        return " ".join(_text_of(part) for part in component)
    if hasattr(component, "to_plotly_json"):
        return str(component.to_plotly_json())
    return str(component)


@pytest.fixture
def broker(accounts_page: object) -> str:
    """An invented brokerage account on the page's database; its id as text."""
    with database.open_connection() as connection:
        account_id = records.add_account(
            connection, "K Brokerage", "Bank", "p1", "USD", "schwab_brokerage"
        )
    return str(account_id)


@pytest.fixture
def card(accounts_page: object) -> str:
    """An invented card with one row and an unproven saved balance."""
    with database.open_connection() as connection:
        account_id = records.add_account(
            connection, "L Card", "Bank", "p2", "USD", account_type="credit_card"
        )
        records.add_transaction(
            connection, account_id, datetime.date(2025, 5, 20), -2_500, "USD", "TEST"
        )
        connection.execute(
            "INSERT INTO balance_snapshots (account_id, service, as_of_date,"
            " fetched_at, balance_cents, currency, signs_proven)"
            " VALUES (?, 'simplefin', '2025-06-30', '2025-06-30T06:00:00+00:00',"
            " -10000, 'USD', 0)",
            (account_id,),
        )
    return str(account_id)


def _month_ends(account: str) -> list:
    """Helper: one account's month-end balances."""
    with database.open_connection() as connection:
        return queries.get_month_end_balances(connection, int(account))


def press(monkeypatch: pytest.MonkeyPatch, button_id: object) -> None:
    """Helper: make the next callback believe this button was clicked."""
    context = types.SimpleNamespace(triggered_id=button_id, triggered=[{"value": 1}])
    monkeypatch.setattr(dash, "ctx", context)


def save(
    page: object, account: str | None, date_text: str | None, amount: str | None
) -> tuple:
    """Helper: press "Save value" with these boxes."""
    with pytest.MonkeyPatch.context() as patch:
        press(patch, area.SAVE_ID)
        return page.save_past_value(1, None, account, date_text, amount, None)


def save_all(page: object, account: str, pasted: str) -> tuple:
    """Helper: press "Save all" with this text pasted."""
    with pytest.MonkeyPatch.context() as patch:
        press(patch, area.SAVE_PASTED_ID)
        return page.save_past_value(None, 1, account, None, None, pasted)


def stored_count() -> int:
    """Helper: how many typed values are stored."""
    with database.open_connection() as connection:
        return connection.execute("SELECT COUNT(*) FROM past_values").fetchone()[0]


def press_remove(
    monkeypatch: pytest.MonkeyPatch, page: object, value_id: int, account: str
) -> tuple:
    """Helper: call the Remove callback as if that value's button was clicked."""
    button_id = {"type": area.REMOVE_TYPE, "value": value_id}
    context = types.SimpleNamespace(triggered_id=button_id, triggered=[{"value": 1}])
    monkeypatch.setattr(dash, "ctx", context)
    return page.remove_past_value([1], account)


def test_an_opened_account_has_the_settings_and_past_balances(
    accounts_page: object, broker: str
) -> None:
    """Check: a closed page has neither."""
    closed = _text_of(accounts_page.layout())
    opened = _text_of(accounts_page.layout(open=broker))

    for piece_id in (area.DATE_ID, area.AMOUNT_ID, area.SAVE_ID, area.LIST_ID):
        assert f"'{piece_id}'" in opened
        assert f"'{piece_id}'" not in closed
    for words in ("Settings", "Past balances", "Add a past value"):
        assert words in opened
    assert area.NO_VALUES_TEXT in opened
    assert area.NO_HISTORY_TEXT in opened
    assert _text_of(accounts_page.layout(open="999")) == closed
    assert _text_of(accounts_page.layout(open="nonsense")) == closed


def test_saving_shows_the_value_and_the_estimate(
    accounts_page: object, broker: str
) -> None:
    """Check: 12,345.67 for June 2025 is listed and in the table as typed."""
    message, values_list, table, amount, _paste = save(
        accounts_page, broker, JUNE_30, "12,345.67"
    )
    assert "Saved 12,345.67 USD for Jun 30, 2025." in _text_of(message)
    assert "12,345.67 USD" in _text_of(values_list)
    table_text = _text_of(table)
    assert "Jun 2025" in table_text
    assert "12,345.67 USD" in table_text
    assert "Typed by you (estimate), 30 Jun 2025" in table_text
    assert area.ESTIMATE_TEXT in table_text
    assert amount == ""


def test_a_refused_value_shows_its_message_and_saves_nothing(
    accounts_page: object, broker: str
) -> None:
    """Check: the amount stays in its box to be corrected."""
    message, values_list, table, amount, _paste = save(
        accounts_page, broker, JUNE_30, "12.345"
    )
    assert "not an amount of money" in _text_of(message)
    assert "danger" in _text_of(message)
    assert (values_list, table, amount) == (dash.no_update,) * 3
    assert stored_count() == 0

    message, *_rest = save(accounts_page, None, JUNE_30, "1")
    assert "Choose an account." in _text_of(message)
    message, *_rest = save(accounts_page, broker, None, "1")
    assert "Choose the date of the value." in _text_of(message)
    assert stored_count() == 0


def test_remove_takes_the_value_out_of_the_list_and_the_table(
    accounts_page: object, broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: remove takes the value out of the list and the table."""
    save(accounts_page, broker, JUNE_30, "100")
    with database.open_connection() as connection:
        value_id = connection.execute(
            "SELECT past_value_id FROM past_values"
        ).fetchone()[0]

    message, values_list, table = press_remove(
        monkeypatch, accounts_page, value_id, broker
    )
    assert area.REMOVED_MESSAGE in _text_of(message)
    assert area.NO_VALUES_TEXT in _text_of(values_list)
    assert area.NO_HISTORY_TEXT in _text_of(table)
    assert stored_count() == 0


def test_a_newly_drawn_remove_button_removes_nothing(
    accounts_page: object, broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: Dash also fires when the buttons are redrawn; nothing happens then."""
    save(accounts_page, broker, JUNE_30, "100")
    button_id = {"type": area.REMOVE_TYPE, "value": 1}
    context = types.SimpleNamespace(triggered_id=button_id, triggered=[{"value": None}])
    monkeypatch.setattr(dash, "ctx", context)
    assert accounts_page.remove_past_value([None], broker) == (dash.no_update,) * 3
    assert stored_count() == 1


def test_months_name_an_unproven_sign_but_no_estimate(
    accounts_page: object, card: str
) -> None:
    """Check: a figure worked out from a saved balance is not labelled."""
    text = _text_of(accounts_page.layout(open=card))

    assert "-100.00 USD" in text
    assert "May 2025" in text
    assert "Worked out from a saved balance, 31 May 2025" in text
    assert "sign not proven" in text
    assert area.ESTIMATE_TEXT + "'" not in text


def test_only_four_months_show_until_all_are_asked_for(
    accounts_page: object, broker: str
) -> None:
    """Check: the newest months first, the older ones folded."""
    save(accounts_page, broker, "2025-01-31", "500")
    save(accounts_page, broker, JUNE_30, "900")

    months = area.build_months(_month_ends(broker))

    shown, fold = months.children[:-1], months.children[-1]
    assert [row.children[0].children for row in shown] == [
        "Jun 2025",
        "May 2025",
        "Apr 2025",
        "Mar 2025",
    ]
    assert fold.children[0].children == "Show all months"
    assert len(fold.children) == 3


def test_the_values_of_another_account_are_not_listed(
    accounts_page: object, broker: str, card: str
) -> None:
    """Check: one account at a time."""
    save(accounts_page, broker, "2025-01-31", "500")

    assert "500.00 USD" not in _text_of(accounts_page.layout(open=card))
    assert "500.00 USD" in _text_of(accounts_page.layout(open=broker))


def test_a_button_drawn_without_a_click_saves_nothing(
    accounts_page: object, broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: Dash also calls a callback when its button first appears."""
    context = types.SimpleNamespace(
        triggered_id=area.SAVE_ID, triggered=[{"value": None}]
    )
    monkeypatch.setattr(dash, "ctx", context)

    result = accounts_page.save_past_value(None, None, broker, JUNE_30, "1", None)

    assert result == (dash.no_update,) * 5
    assert stored_count() == 0


def test_the_date_box_text_and_account_ids_are_read(
    accounts_page: object, broker: str
) -> None:
    """Check: an unreadable date is refused with its text; nothing is stored."""
    message, *_rest = save(accounts_page, broker, "2025-06-3x", "1")

    assert "2025-06-3x” is not a date" in _text_of(message)
    assert stored_count() == 0
    assert area.chosen_account("7") == 7
    assert area.chosen_account("") is None


def offered_button(message: object) -> dict:
    """Helper: the id of the Replace button inside a question."""
    return message.children[-1].id


def test_a_taken_day_asks_first_and_replace_saves_it(
    accounts_page: object, broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the question names both amounts; only Replace changes the value."""
    save(accounts_page, broker, JUNE_30, "100")

    question, *unchanged = save(accounts_page, broker, JUNE_30, "250")

    words = _text_of(question)
    assert "Jun 30, 2025 already has 100.00 USD." in words
    assert "Replace it with 250.00 USD?" in words
    assert unchanged == [dash.no_update] * 4
    press(monkeypatch, offered_button(question))
    message, values_list, *_rest = accounts_page.replace_past_values(
        [1], broker, JUNE_30, "250", None
    )
    assert "Saved 250.00 USD for Jun 30, 2025." in _text_of(message)
    assert "250.00 USD" in _text_of(values_list)
    assert stored_count() == 1


def test_replace_after_the_amount_changed_asks_again(
    accounts_page: object, broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the button replaces only what its question described."""
    save(accounts_page, broker, JUNE_30, "100")
    question, *_rest = save(accounts_page, broker, JUNE_30, "250")

    press(monkeypatch, offered_button(question))
    second, *unchanged = accounts_page.replace_past_values(
        [1], broker, JUNE_30, "999", None
    )

    assert "Replace it with 999.00 USD?" in _text_of(second)
    assert unchanged == [dash.no_update] * 4


def test_pasted_values_are_saved_and_the_box_is_cleared(
    accounts_page: object, broker: str
) -> None:
    """Check: each day and amount is named."""
    message, values_list, table, amount, paste = save_all(
        accounts_page, broker, "2025-01-31 500\n2025-02-28\t600.50"
    )

    words = _text_of(message)
    assert "Saved 500.00 USD for Jan 31, 2025." in words
    assert "Saved 600.50 USD for Feb 28, 2025." in words
    assert (amount, paste) == (dash.no_update, "")
    assert stored_count() == 2


def test_typed_values_fold_after_the_newest_four(
    accounts_page: object, broker: str
) -> None:
    """Check: like the months."""
    lines = "\n".join(f"2025-0{month}-01 {month}" for month in range(1, 7))
    _message, values_list, *_rest = save_all(accounts_page, broker, lines)

    heading, *shown, fold = values_list.children

    assert len(shown) == 4
    assert fold.children[0].children == "Show all typed values"
    assert len(fold.children) == 3


def test_remove_of_a_value_already_gone_says_so(
    accounts_page: object, broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: no "Removed." when nothing was removed."""
    message, _values_list, _table = press_remove(
        monkeypatch, accounts_page, 999, broker
    )
    assert area.ALREADY_REMOVED_MESSAGE in _text_of(message)
    assert area.REMOVED_MESSAGE + "'" not in _text_of(message)


def test_the_form_tells_how_to_type_a_card_balance() -> None:
    """Check: a balance owed is typed with a minus."""
    assert "-1,234.56" in area.INTRO_TEXT
