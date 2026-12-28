"""Tests for the Upload page's pieces (no browser, invented data only).

The page file itself cannot be imported without an app, so everything with
logic sits in `app/components/` and is tested here.
"""

import base64
import dataclasses
import datetime
import sqlite3
import types

import dash
import pandas as pd
import pytest
from dash import html
from household import TWO

from app import database
from app.components import accounts
from app.components.accounts import (
    MANUAL_ONLY,
    NO_ACCOUNTS_MESSAGE,
    build_groups,
    chosen_format,
    chosen_type,
    format_options,
    type_options,
    upload_options,
)
from app.components.upload_area import (
    decode_upload,
    duplicates_alert,
    upload_summary,
)
from finance import parsers, queries, records, uploads
from finance.category_jobs import JobResults
from finance.parsers.common import INVESTMENT_KIND, UploadError
from finance.sync import snapshots
from finance.uploads import LoadResult

STATUS_COLUMNS = [
    "account_id",
    "name",
    "bank",
    "owner",
    "currency",
    "export_format",
    "account_type",
    "account_type_label",
    "is_long_term",
    "status_text",
    "uploaded_at",
    "latest_balance_text",
]


def _data_url(content: bytes) -> str:
    """Write bytes the way `dcc.Upload` sends them."""
    return "data:text/csv;base64," + base64.b64encode(content).decode()


def _statuses(rows: list[list[object]]) -> pd.DataFrame:
    """Build a frame shaped like `list_account_statuses`."""
    return pd.DataFrame(rows, columns=STATUS_COLUMNS)


def _text_of(component: object) -> str:
    """All text inside a component (or a list of them), as one string."""
    if isinstance(component, list | tuple):
        return " ".join(_text_of(part) for part in component)
    if hasattr(component, "to_plotly_json"):
        return str(component.to_plotly_json())
    return str(component)


@pytest.mark.parametrize("content", [b"a,b\r\n1,2\r\n", b"caf\xe9,1\n"])
def test_decode_upload_returns_the_exact_bytes(content: bytes) -> None:
    """Check: decode upload returns the exact bytes."""
    assert decode_upload("bank.csv", _data_url(content)) == content


def test_decode_upload_ignores_letter_case_of_the_name() -> None:
    """Check: decode upload ignores letter case of the name."""
    assert decode_upload("BANK.CSV", _data_url(b"x")) == b"x"


@pytest.mark.parametrize("name", ["bank.txt", "bank", None])
def test_decode_upload_refuses_other_names(name: str | None) -> None:
    """Check: decode upload refuses other names."""
    with pytest.raises(ValueError, match="CSV"):
        decode_upload(name, _data_url(b"x"))


@pytest.mark.parametrize("contents", ["no header here", "data:text/csv;base64,@@@"])
def test_decode_upload_refuses_broken_contents(contents: str) -> None:
    """Check: decode upload refuses broken contents."""
    with pytest.raises(ValueError):
        decode_upload("bank.csv", contents)


def test_an_empty_csv_is_refused_by_the_loader_and_stores_nothing(
    connection: sqlite3.Connection, make_account
) -> None:
    """Check: an empty csv is refused by the loader and stores nothing."""
    account = make_account("schwab_checking")
    file_bytes = decode_upload("empty.csv", _data_url(b""))

    assert file_bytes == b""
    with pytest.raises(UploadError):
        uploads.load_upload(connection, account, "empty.csv", file_bytes)
    for table in ("uploads", "transactions"):
        count = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert count == 0


def _result(
    added: int, duplicates: int, pending: int, found: int = 0, choices: int = 0
) -> LoadResult:
    """Make a LoadResult with the counts that matter."""
    day = datetime.date(2026, 10, 1)
    return LoadResult(1, added, duplicates, pending, day, day, None, found, choices)


def test_upload_summary_mentions_transfers_only_when_there_are_some() -> None:
    """Check: the summary adds the transfer counts when non-zero."""
    base = "Added 1 row. Skipped 0 duplicates. Left out 0 pending rows."
    assert upload_summary(_result(1, 0, 0, 2, 1)) == (
        base + " 2 transfers found; 1 needs your choice on the Transfers page."
    )
    assert upload_summary(_result(1, 0, 0, 1, 0)) == base + " 1 transfer found."
    assert upload_summary(_result(1, 0, 0, 0, 1)) == (
        base + " 1 needs your choice on the Transfers page."
    )
    assert upload_summary(_result(1, 0, 0)) == base


def test_upload_summary_text() -> None:
    """Check: upload summary text."""
    assert upload_summary(_result(41, 12, 2)) == (
        "Added 41 rows. Skipped 12 duplicates. Left out 2 pending rows."
    )
    assert upload_summary(_result(1, 0, 0)) == (
        "Added 1 row. Skipped 0 duplicates. Left out 0 pending rows."
    )


def test_upload_options_skip_manual_only_accounts() -> None:
    """Check: upload options skip manual only accounts."""
    frame = _statuses(
        [
            [3, "Schwab Checking", "Schwab", "p1", "USD", "schwab_checking",
             "checking", "Checking", False, "no data yet", None, ""],
            [4, "Cash", "None", "p2", "USD", None,
             "checking", "Checking", False, "no data yet", None, ""],
        ]
    )  # fmt: skip

    assert upload_options(frame, TWO) == [
        {"label": "Schwab Checking (Kira, Checking)", "value": "3"}
    ]
    assert upload_options(_statuses([]), TWO) == []


def test_account_lines_are_grouped_by_owner() -> None:
    """Check: one line per account under Kira, Lennox, Shared."""
    assert NO_ACCOUNTS_MESSAGE in _text_of(build_groups(_statuses([]), {}, TWO))

    frame = _statuses(
        [
            [5, "Joint", "Bank", "p1+p2", "USD", None,
             "checking", "Checking", False, "no data yet", None, ""],
            [3, "Schwab Checking", "Schwab", "p1", "USD", "schwab_checking",
             "checking", "Checking", True, "current through 2026-10-09",
             "2026-10-30T09:00:00", ""],
            [4, "Cash", "Home", "p2", "EUR", None,
             "savings", "Savings", False, "no data yet", None, ""],
        ]
    )  # fmt: skip
    balance = snapshots.LatestBalance(
        6190, "USD", datetime.date(2026, 12, 16), False, 0
    )
    cards = build_groups(frame, {3: balance}, TWO)

    assert [card.children[0].children[1] for card in cards] == [
        "Kira",
        "Lennox",
        "Joint: Kira and Lennox",
    ]
    text = _text_of(cards[0])
    for expected in (
        "Schwab Checking",
        "Checking",
        "61.90 USD",
        "16 Dec 2026",
        # A balance never shows without its mark.
        "sign not proven",
        "/data/accounts?open=3",
    ):
        assert expected in text


def test_an_opened_line_shows_its_panel_and_closes_on_a_second_click() -> None:
    """Check: the open line links back to the plain page."""
    frame = _statuses(
        [
            [3, "Schwab Checking", "Schwab", "p1", "USD", "schwab_checking",
             "checking", "Checking", True, "current through 2026-10-09",
             "2026-10-30T09:00:00", ""],
        ]
    )  # fmt: skip
    [card] = build_groups(frame, {}, TWO, 3, html.Div("the panel"))

    _heading, line, panel = card.children
    assert line.href == "/data/accounts"
    assert panel.children == "the panel"
    facts = accounts.account_facts(frame.to_dict("records")[0]).children
    assert facts == (
        "Schwab · USD · current through 2026-10-09 · last upload 2026-10-30 09:00"
    )


# --- Add account form helpers ---------------------------------------------------


def test_format_options_come_from_the_registry_plus_manual() -> None:
    """Check: format options come from the registry plus manual."""
    options = format_options()

    expected = [{"label": f.label, "value": f.key} for f in parsers.FORMATS.values()]
    expected.append({"label": "Manual entries only", "value": MANUAL_ONLY})
    assert options == expected


def test_type_options_start_with_the_suggestion() -> None:
    """Check: type options start with the suggestion."""
    options = type_options()

    assert options[0] == {"label": "Suggested for this format", "value": "suggested"}
    assert [option["label"] for option in options[1:]] == [
        "Credit card",
        "Checking",
        "Savings",
    ]


def test_chosen_format_and_type() -> None:
    """Check: chosen format and type."""
    assert chosen_format(MANUAL_ONLY) is None
    assert chosen_format("schwab_checking") == "schwab_checking"
    assert chosen_type("suggested") is None
    assert chosen_type("brokerage") is None
    assert chosen_type("not_set") is None
    assert chosen_type(None) is None
    assert chosen_type("savings") == "savings"


def test_manual_only_accounts_stay_out_of_the_upload_list(
    connection: sqlite3.Connection,
) -> None:
    """Check: manual only accounts stay out of the upload list."""
    records.add_account(connection, "Manual", "Home", "p2", "USD", None)

    frame = queries.list_account_statuses(connection)

    assert upload_options(frame, TWO) == []


def test_a_brokerage_format_offers_only_the_brokerage_type() -> None:
    """Check: a brokerage format shows "Brokerage"; a bank format the usual list."""
    brokerage_keys = [
        f.key for f in parsers.FORMATS.values() if f.kind == INVESTMENT_KIND
    ]
    bank_keys = [f.key for f in parsers.FORMATS.values() if f.kind != INVESTMENT_KIND]

    assert accounts.type_options_for_format(brokerage_keys[0]) == [
        {"label": "Brokerage", "value": "brokerage"}
    ]
    assert accounts.type_options_for_format(bank_keys[0]) == type_options()
    assert accounts.type_options_for_format(MANUAL_ONLY) == type_options()
    # An empty or unknown value is treated as "not brokerage", never an error.
    assert accounts.type_options_for_format("") == type_options()
    assert accounts.type_options_for_format(None) == type_options()


def test_the_currency_box_starts_with_a_real_value() -> None:
    """Check: USD is the box's value, not only grey hint text."""
    form = accounts.build_add_account_form(TWO)
    currency_box = form.children.children[1].children[2].children[1]

    assert currency_box.id == accounts.CURRENCY_ID
    assert currency_box.value == "USD"


def test_upload_summary_says_what_the_jobs_did() -> None:
    """Check: the jobs' sentences follow the other sentences, counts only."""
    base = "Added 1 row. Skipped 0 duplicates. Left out 0 pending rows."
    with_jobs = dataclasses.replace(_result(1, 0, 0), job_results=JobResults(3, 9))
    assert upload_summary(with_jobs) == (
        base + " Shop memory filled in 3 categories. 9 monthly charges found."
    )
    after_transfers = dataclasses.replace(
        _result(1, 0, 0, 1, 0), job_results=JobResults(1, 0)
    )
    assert upload_summary(after_transfers) == (
        base + " 1 transfer found."
        " Shop memory filled in 1 category. 0 monthly charges found."
    )
    assert upload_summary(_result(1, 0, 0)) == base


@pytest.mark.parametrize(
    ("results", "failed", "worked"),
    [
        (JobResults(None, 9), "Shop memory failed", "9 monthly charges found."),
        (
            JobResults(3, None),
            "The search for monthly charges failed",
            "Shop memory filled in 3 categories.",
        ),
    ],
)
def test_upload_summary_names_a_job_that_failed(
    results: JobResults, failed: str, worked: str
) -> None:
    """A failed job is named, and the rows are said to be stored."""
    text = upload_summary(dataclasses.replace(_result(1, 0, 0), job_results=results))
    assert text.startswith("Added 1 row.")
    assert f"{failed}, but your rows are stored." in text
    assert worked in text


def test_duplicates_alert_warns_and_links_to_the_page() -> None:
    """Check: the plural text and the link to /possible-duplicates."""
    alert = duplicates_alert(3)

    assert alert.color == "warning"
    assert alert.children[0] == "3 rows were left out as possible duplicates. "
    assert alert.children[1].href == "/possible-duplicates"


def test_duplicates_alert_uses_the_singular_for_one_row() -> None:
    """Check: 1 row was, not 1 rows were."""
    assert duplicates_alert(1).children[0].startswith("1 row was left out")


# --- account settings ---------------------------------------------------------------


def opened_form(account_id: str) -> tuple:
    """Helper: the owner, long-term mark, types and type an opened account shows."""
    with database.open_connection() as connection:
        frame = queries.list_account_statuses(connection).set_index("account_id")
    account = frame.loc[int(account_id)].to_dict()
    account["account_id"] = int(account_id)
    form = accounts.build_settings_form(account, TWO)
    parts = {part.id: part for part in form.children if getattr(part, "id", None)}
    return (
        parts[accounts.SETTINGS_OWNER_ID].value,
        parts[accounts.SETTINGS_LONG_TERM_ID].value,
        parts[accounts.SETTINGS_TYPE_ID].options,
        parts[accounts.SETTINGS_TYPE_ID].value,
    )


def press_settings(
    monkeypatch: pytest.MonkeyPatch, page: object, button_id: str, *values: object
) -> tuple:
    """Helper: call the save callback as if one of its buttons was pressed."""
    context = types.SimpleNamespace(triggered_id=button_id)
    monkeypatch.setattr(dash, "ctx", context)
    return page.save_account_settings(1, None, *values)


def stored_settings() -> tuple:
    """Helper: the one account's owner and long-term flag."""
    with database.open_connection() as connection:
        row = connection.execute("SELECT owner, is_long_term FROM accounts").fetchone()
    return tuple(row)


@pytest.fixture
def roth(accounts_page: object) -> str:
    """One invented account on the page's own database; returns its id as text."""
    with database.open_connection() as connection:
        return str(records.add_account(connection, "Roth", "Bank", "p1", "USD"))


def test_long_term_saves_at_once(
    accounts_page: object, roth: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the form shows what is stored."""
    assert opened_form(roth)[:2] == ("p1", False)
    _message, confirm, table = press_settings(
        monkeypatch,
        accounts_page,
        accounts.SETTINGS_SAVE_ID,
        roth,
        "p1",
        True,
        "checking",
    )
    assert "Settings saved." in _text_of(table)
    assert confirm == accounts.CONFIRM_HIDDEN_CLASS
    assert stored_settings() == ("p1", 1)
    assert opened_form(roth)[:2] == ("p1", True)


def test_a_new_owner_is_saved_only_after_confirming(
    accounts_page: object, roth: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: long-term waits with it."""
    [message], confirm, table = press_settings(
        monkeypatch,
        accounts_page,
        accounts.SETTINGS_SAVE_ID,
        roth,
        "p2",
        True,
        "checking",
    )
    assert "from Kira to Lennox" in _text_of(message)
    assert confirm == accounts.CONFIRM_SHOWN_CLASS
    assert table is dash.no_update
    assert stored_settings() == ("p1", 0)

    _message, confirm, _table = press_settings(
        monkeypatch,
        accounts_page,
        accounts.SETTINGS_CONFIRM_ID,
        roth,
        "p2",
        True,
        "checking",
    )
    assert confirm == accounts.CONFIRM_HIDDEN_CLASS
    assert stored_settings() == ("p2", 1)


def test_changing_the_form_takes_the_confirm_button_away(accounts_page: object) -> None:
    """Check: the button only ever confirms what its warning said."""
    hidden, message = accounts_page.forget_waiting_confirmation("p2", False, "x")
    assert (hidden, message) == (accounts.CONFIRM_HIDDEN_CLASS, None)


def test_settings_without_an_account_ask_for_one(
    accounts_page: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: nothing chosen, nothing saved."""
    message, *_rest = press_settings(
        monkeypatch, accounts_page, accounts.SETTINGS_SAVE_ID, None, None, None, None
    )
    assert "Choose an account first." in _text_of(message)


# --- account types in the settings form ---------------------------------------------


def stored_type(account_id: str) -> str | None:
    """Helper: the type stored for an account."""
    with database.open_connection() as connection:
        sql = "SELECT account_type FROM accounts WHERE account_id = ?"
        return connection.execute(sql, (account_id,)).fetchone()[0]


def test_the_form_shows_the_accounts_type(accounts_page: object, roth: str) -> None:
    """Check: the three bank types with the stored one chosen."""
    _owner, _long, options, chosen = opened_form(roth)
    assert [option["label"] for option in options] == [
        parsers.common.ACCOUNT_TYPE_LABELS[one] for one in parsers.common.ACCOUNT_TYPES
    ]
    assert chosen == "checking"


def test_a_brokerage_account_shows_brokerage_only_and_can_be_saved(
    accounts_page: object, roth: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: its stored type stays empty.

    A bank account sits in the same table (`roth`), because pandas writes an
    empty cell differently when its column also holds text.
    """
    with database.open_connection() as connection:
        account_id = str(
            records.add_account(
                connection, "Broker", "Bank", "p1", "USD", "schwab_brokerage"
            )
        )
    _owner, _long, options, chosen = opened_form(account_id)
    assert options == [{"label": "Brokerage", "value": "brokerage"}]
    assert chosen == "brokerage"

    _message, *_rest = press_settings(
        monkeypatch,
        accounts_page,
        accounts.SETTINGS_SAVE_ID,
        account_id,
        "p1",
        True,
        chosen,
    )
    assert "Settings saved." in _text_of(_rest)
    assert stored_type(account_id) is None


def test_savings_saves_at_once_and_shows_in_the_table(
    accounts_page: object, roth: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: savings saves at once and shows in the table."""
    _message, _confirm, table = press_settings(
        monkeypatch,
        accounts_page,
        accounts.SETTINGS_SAVE_ID,
        roth,
        "p1",
        False,
        "savings",
    )
    assert "Settings saved." in _text_of(table)
    assert "Savings" in _text_of(table)
    assert stored_type(roth) == "savings"


def test_owner_and_card_are_confirmed_once_for_both(
    accounts_page: object, roth: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: both or neither."""
    chosen = (roth, "p2", False, "credit_card")
    warnings, confirm, table = press_settings(
        monkeypatch, accounts_page, accounts.SETTINGS_SAVE_ID, *chosen
    )
    assert len(warnings) == 2
    assert "from Kira to Lennox" in _text_of(warnings[0])
    assert "past income and spending will change" in _text_of(warnings[1])
    assert confirm == accounts.CONFIRM_SHOWN_CLASS
    assert table is dash.no_update
    assert (stored_settings(), stored_type(roth)) == (("p1", 0), "checking")

    press_settings(monkeypatch, accounts_page, accounts.SETTINGS_CONFIRM_ID, *chosen)
    assert (stored_settings(), stored_type(roth)) == (("p2", 0), "credit_card")


def test_a_bank_account_without_a_type_asks_for_one(
    accounts_page: object, roth: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: edge case; "Not set" is shown, and saving waits for a type."""
    with database.open_connection() as connection:
        connection.execute("UPDATE accounts SET account_type = NULL")
    _owner, _long, options, chosen = opened_form(roth)
    assert options[0] == {"label": "Not set", "value": "not_set"}
    assert chosen == "not_set"

    for button in (accounts.SETTINGS_SAVE_ID, accounts.SETTINGS_CONFIRM_ID):
        message, *_rest = press_settings(
            monkeypatch, accounts_page, button, roth, "p2", True, chosen
        )
        assert "Choose the account's type first." in _text_of(message)
        assert stored_settings() == ("p1", 0)


def test_the_confirm_button_is_worded_for_both_changes(accounts_page: object) -> None:
    """Check: contracts, "Confirm changes"."""
    with database.open_connection() as connection:
        account_id = records.add_account(connection, "Cash", "Bank", "p1", "USD")
    assert "Confirm changes" in _text_of(accounts_page.layout(open=str(account_id)))


def test_no_choice_in_a_type_box_is_an_empty_text() -> None:
    """Check: a box whose chosen value is empty looks blank in the browser."""
    every_list = [
        type_options(),
        accounts.type_options_for_format("schwab_brokerage"),
        accounts.settings_type_options("schwab_brokerage", has_type=False),
        accounts.settings_type_options(None, has_type=False),
    ]
    for options in every_list:
        assert all(option["value"] for option in options)
