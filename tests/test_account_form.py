"""Tests for the account list with status, and the Add account checks.

All data is invented. `list_account_statuses` feeds the Upload page's table
and dropdown; `find_account_problems` feeds the Add account form.
"""

import sqlite3
from collections.abc import Callable

import pytest
from conftest import FIXED_UPLOAD_TIME, schwab_checking_file
from household import start_people

from app.components import accounts
from finance import parsers, people, queries, records, uploads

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


def test_empty_database_gives_an_empty_frame_with_every_column(
    connection: sqlite3.Connection,
) -> None:
    """Check: empty database gives an empty frame with every column."""
    frame = queries.list_account_statuses(connection)

    assert frame.empty
    assert list(frame.columns) == STATUS_COLUMNS


def test_every_account_is_listed_with_no_data_yet(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: every account is listed with no data yet."""
    for export_format in parsers.FORMATS:
        make_account(export_format)
    records.add_account(connection, "Manual only", "Test Bank", "p2", "USD")

    frame = queries.list_account_statuses(connection)
    accounts = queries.list_accounts(connection)

    assert len(frame) == len(parsers.FORMATS) + 1
    assert list(frame["account_id"]) == list(accounts["account_id"])
    assert set(frame["status_text"]) == {"no data yet"}
    assert frame["uploaded_at"].isna().all()
    brokerage = frame[frame["export_format"] == "schwab_brokerage"]
    assert list(brokerage["account_type_label"]) == ["Brokerage"]


def test_status_after_an_upload(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: status after an upload."""
    account = make_account("schwab_checking")
    file_bytes = schwab_checking_file(
        [
            ("10/09/2026", "Posted", "Test Cafe", "$5.00", ""),
            ("10/08/2026", "Posted", "Test Power", "$8.00", ""),
        ]
    )
    uploads.load_upload(
        connection, account, "a.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    frame = queries.list_account_statuses(connection)

    row = frame.iloc[0]
    assert row["status_text"] == "current through 2026-10-09"
    assert row["uploaded_at"] == FIXED_UPLOAD_TIME.isoformat()


def test_status_mentions_pending_rows(
    connection: sqlite3.Connection, make_account: Callable[[str], int]
) -> None:
    """Check: status mentions pending rows."""
    account = make_account("schwab_checking")
    file_bytes = schwab_checking_file(
        [
            ("10/10/2026", "Pending", "Test Hold", "$3.00", ""),
            ("10/09/2026", "Posted", "Test Cafe", "$5.00", ""),
        ]
    )
    uploads.load_upload(
        connection, account, "a.csv", file_bytes, uploaded_at=FIXED_UPLOAD_TIME
    )

    frame = queries.list_account_statuses(connection)

    assert frame.iloc[0]["status_text"].endswith(
        "(last posted transaction; 1 pending not loaded)"
    )


# --- Add account: friendly checks before saving ---------------------------------

NAME_EMPTY = "Name: enter a name for the account."
BANK_EMPTY = "Bank: enter the bank's name."
OWNER_BAD = "Owner: choose an owner."
CURRENCY_BAD = "Currency: use three capital letters, such as USD or NZD."
TYPE_BAD = (
    "Type: a brokerage account has no type, so leave it on 'Suggested for this format'."
)


def _problems(connection: sqlite3.Connection, **overrides: object) -> list[str]:
    """Run `find_account_problems` on a good form, changing some fields."""
    form = {
        "name": "Everyday",
        "bank": "Test Bank",
        "owner_ids": ["p1"],
        "currency": "USD",
        "export_format": "schwab_checking",
        "account_type": None,
    }
    form.update(overrides)
    return records.find_account_problems(connection, **form)


def test_a_good_form_has_no_problems(connection: sqlite3.Connection) -> None:
    """Check: a good form has no problems."""
    assert _problems(connection) == []


def test_each_problem_gives_its_own_message(connection: sqlite3.Connection) -> None:
    """Check: each problem gives its own message."""
    records.add_account(connection, "Everyday", "Test Bank", "p1", "USD")

    assert _problems(connection, name="   ") == [NAME_EMPTY]
    assert _problems(connection, name="") == [NAME_EMPTY]
    assert _problems(connection) == [
        "Name: an account called 'Everyday' already exists."
    ]
    assert _problems(connection, name="New", bank=" ") == [BANK_EMPTY]
    for bad_owner in ([], ["x"], ["p1", "x"]):
        assert _problems(connection, name="New", owner_ids=bad_owner) == [OWNER_BAD]
    for bad_currency in ("usd", "US", "USDX", ""):
        assert _problems(connection, name="New", currency=bad_currency) == [
            CURRENCY_BAD
        ]
    assert _problems(
        connection,
        name="New",
        export_format="schwab_brokerage",
        account_type="checking",
    ) == [TYPE_BAD]


def test_type_is_only_checked_against_brokerage_formats(
    connection: sqlite3.Connection,
) -> None:
    """Check: type is only checked against brokerage formats."""
    assert _problems(connection, export_format="schwab_brokerage") == []
    assert _problems(connection, account_type="savings") == []
    assert _problems(connection, export_format=None, account_type="savings") == []


def test_several_problems_come_in_form_order(connection: sqlite3.Connection) -> None:
    """Check: several problems come in form order."""
    problems = _problems(connection, name="", bank="", owner_ids=[], currency="x")

    assert problems == [NAME_EMPTY, BANK_EMPTY, OWNER_BAD, CURRENCY_BAD]


def test_checking_never_writes(connection: sqlite3.Connection) -> None:
    """Check: checking never writes."""
    _problems(connection, name="", bank="")

    assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_accounts_made_by_the_form_flow(connection: sqlite3.Connection) -> None:
    """Check: accounts made by the form flow."""
    suggested = records.add_account(
        connection, "Bank one", "Schwab", "p1", "USD", "schwab_checking", None
    )
    explicit = records.add_account(
        connection, "Bank two", "Schwab", "p1", "USD", "schwab_checking", "savings"
    )
    manual = records.add_account(connection, "Manual", "Home", "p2", "NZD", None, None)
    brokerage = records.add_account(
        connection, "Broker", "Schwab", "p1", "USD", "schwab_brokerage", None
    )

    frame = queries.list_account_statuses(connection).set_index("account_id")

    assert frame.loc[suggested, "account_type_label"] == "Checking"
    assert frame.loc[explicit, "account_type_label"] == "Savings"
    assert frame.loc[manual, "export_format"] is None
    assert frame.loc[brokerage, "account_type_label"] == "Brokerage"
    assert set(frame["status_text"]) == {"no data yet"}


def test_add_account_from_form_saves_trimmed_text(
    connection: sqlite3.Connection,
) -> None:
    """Check: a good form is saved, with the spaces around each box removed."""
    problems = records.add_account_from_form(
        connection, "  Everyday ", " Test Bank ", ["p1"], " USD ", None, None
    )

    assert problems == []
    saved = queries.list_accounts(connection)
    assert list(saved["name"]) == ["Everyday"]
    assert list(saved["bank"]) == ["Test Bank"]
    assert list(saved["currency"]) == ["USD"]


def test_add_account_from_form_stores_nothing_on_a_problem(
    connection: sqlite3.Connection,
) -> None:
    """Check: a form with a problem returns the message and adds no account."""
    problems = records.add_account_from_form(
        connection, "   ", "Test Bank", ["p1"], "USD", None, None
    )

    assert problems == [NAME_EMPTY]
    assert queries.list_accounts(connection).empty


def test_an_account_of_one_person_needs_no_owner(
    connection: sqlite3.Connection,
) -> None:
    """Check: for a new account and for its settings."""
    start_people(connection, ("p1",))
    boxes = ("Bank", [], "USD", None, None)
    assert records.add_account_from_form(connection, "Everyday", *boxes) == []
    [account] = queries.list_accounts(connection).to_dict("records")
    assert account["owner"] == "p1"
    account_id = account["account_id"]
    assert records.settings_change_warnings(connection, account_id, [], None) == []
    records.save_settings_for(connection, account_id, [], True)
    [account] = queries.list_accounts(connection).to_dict("records")
    assert (account["owner"], account["is_long_term"]) == ("p1", 1)

    # Somebody joined while the form was open: an empty choice is refused again.
    people.add_person(connection, "Newcomer", "pink")
    assert records.add_account_from_form(connection, "Other", *boxes) == [OWNER_BAD]
    with pytest.raises(ValueError):
        records.save_settings_for(connection, account_id, [], False)


@pytest.mark.parametrize("has_moved_out", [False, True])
def test_a_new_account_starts_with_the_one_who_is_there(
    connection: sqlite3.Connection, has_moved_out: bool
) -> None:
    """Check: two people of whom one moved out: the other one."""
    if has_moved_out:
        people.mark_moved_out(connection, "p2")
    owners = accounts._new_account_owners(people.read_household(connection))
    assert owners == (("p1",) if has_moved_out else ())
