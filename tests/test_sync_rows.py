"""Tests for `sync_rows.to_parsed_rows`: checking a whole sync reply.

All data is invented. A refused reply raises `UploadError` and its message
must name the service and the row position, never the description or the ID.
"""

import datetime
import re
from dataclasses import replace
from pathlib import Path

import pytest
from sync_stand_in import synced_row

from finance import sync_rows
from finance.parsers.common import UploadError

SCHEMA_PATH = Path(__file__).parent.parent / "finance" / "schema.sql"
DAY = datetime.date(2026, 10, 3)


def good_rows() -> list[sync_rows.SyncedRow]:
    """Helper: three valid invented rows."""
    return [
        synced_row("id-1", DAY, -450, "Starbucks"),
        synced_row("id-2", DAY, -1250, "Corner Grocer"),
        synced_row("id-3", DAY, 20000, "Payroll"),
    ]


def refusal_for(rows: list, method: str = "simplefin", currency: str = "USD") -> str:
    """Helper: the text of the refusal a reply gets (fails if it is accepted)."""
    with pytest.raises(UploadError) as caught:
        sync_rows.to_parsed_rows(method, rows, currency)
    assert caught.value.bad_value is None
    return str(caught.value)


def test_valid_rows_become_parsed_bank_rows() -> None:
    """Check: the service ID becomes the bank reference; rows are 1-based."""
    parsed = sync_rows.to_parsed_rows("simplefin", good_rows(), "USD")

    assert [row.bank_reference for row in parsed] == ["id-1", "id-2", "id-3"]
    assert [row.row_number for row in parsed] == [1, 2, 3]
    assert parsed[0].amount_cents == -450
    assert parsed[0].description == "Starbucks"
    assert parsed[0].txn_date == DAY
    assert parsed[0].is_posted is True


def test_an_empty_reply_is_not_refused() -> None:
    """Check: a quiet day gives no rows and no error."""
    assert sync_rows.to_parsed_rows("simplefin", [], "USD") == []


BAD_ROW_CHANGES = {
    "missing ID": {"transaction_id": None},
    "empty ID": {"transaction_id": ""},
    "date as a string": {"txn_date": "2026-10-03"},
    "float amount": {"amount_cents": -4.5},
    "bool amount": {"amount_cents": True},
    "other currency": {"currency": "EUR"},
    "empty description": {"description": ""},
}


@pytest.mark.parametrize("name", BAD_ROW_CHANGES)
def test_a_bad_row_refuses_the_whole_reply(name: str) -> None:
    """Check: each rule refuses; the message names the service and row 2 only."""
    rows = good_rows()
    rows[1] = replace(rows[1], **BAD_ROW_CHANGES[name])

    message = refusal_for(rows)

    assert message.startswith("SimpleFIN sync refused: row 2")
    assert "Corner Grocer" not in message
    assert "id-2" not in message


def test_a_repeated_id_refuses_the_reply() -> None:
    """Check: the same ID twice in one reply is refused, not guessed at."""
    rows = good_rows()
    rows[2] = replace(rows[2], transaction_id="id-1")

    message = refusal_for(rows)

    assert message.startswith("SimpleFIN sync refused: row 3")
    assert "id-1" not in message


@pytest.mark.parametrize("method", ["csv", "carrier_pigeon"])
def test_an_unknown_or_file_method_is_refused(method: str) -> None:
    """Check: only the three sync services can hand over a sync."""
    message = refusal_for(good_rows(), method=method)
    assert "refused" in message


def test_the_message_uses_the_services_label() -> None:
    """Check: each service is named the way the screen names it."""
    rows = good_rows()
    rows[0] = replace(rows[0], description="")

    assert refusal_for(rows, method="enable_banking").startswith(
        "Enable Banking sync refused"
    )


def test_methods_match_the_check_in_the_schema() -> None:
    """Check: UPLOAD_METHODS equals the list in the schema's CHECK."""
    sql_text = SCHEMA_PATH.read_text(encoding="utf-8")
    check = re.search(r"method IN \(([^)]*)\)", sql_text)
    assert check is not None
    in_sql = tuple(re.findall(r"'([a-z_]+)'", check.group(1)))

    assert in_sql == sync_rows.UPLOAD_METHODS


def test_every_method_has_a_label() -> None:
    """Check: METHOD_LABELS covers all four methods."""
    assert set(sync_rows.METHOD_LABELS) == set(sync_rows.UPLOAD_METHODS)
    assert set(sync_rows.SYNC_METHODS) < set(sync_rows.UPLOAD_METHODS)
