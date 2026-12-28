"""Tests for the Transfers page helpers (invented data only; no browser)."""

import pandas as pd

from app.components.transfers_view import (
    BROKERAGE_SUFFIX,
    CHOICES_GRID_COLUMNS,
    PAIRS_GRID_COLUMNS,
    candidate_from_row,
    choice_rows,
    detection_message,
    gap_text,
    pair_rows,
    rows_without_rate_text,
)
from finance import transfers
from finance.money import format_money
from finance.transfers import CandidatePair, DetectionResult


def pairs_frame() -> pd.DataFrame:
    """Helper: a one-row table shaped like `transfers.list_pairs`."""
    return pd.DataFrame(
        [
            {
                "pair_id": 4,
                "out_transaction_id": 10,
                "out_txn_date": "2025-01-23",
                "out_account_name": "K Checking",
                "in_transaction_id": 11,
                "in_txn_date": "2025-01-25",
                "in_account_name": "K Card",
                "amount_cents": 50000,
                "currency": "USD",
                "made_by": "detected",
            },
            {
                "pair_id": 5,
                "out_transaction_id": 12,
                "out_txn_date": "2025-02-23",
                "out_account_name": "K Checking",
                "in_transaction_id": 13,
                "in_txn_date": "2025-02-25",
                "in_account_name": "K Card",
                "amount_cents": 1234,
                "currency": "USD",
                "made_by": "user",
            },
        ],
        columns=transfers.PAIR_COLUMNS,
    )


def test_pair_rows_say_who_found_the_pair() -> None:
    """Check: the Found text and the money text are right."""
    rows = pair_rows(pairs_frame())
    assert [row["found_label"] for row in rows] == [
        "found automatically",
        "chosen by you",
    ]
    assert rows[0]["amount_cents_display"] == format_money(50000, "USD")
    assert rows[0]["row_key"] == "4"
    assert type(rows[0]["pair_id"]) is int


def test_choice_rows_keep_the_group_number() -> None:
    """Check: choice rows keep group_number and have a unique key."""
    frame = pd.DataFrame(
        [
            {
                "group_number": 1,
                "out_transaction_id": 1,
                "out_txn_date": "2025-05-03",
                "out_account_name": "K Checking",
                "in_transaction_id": 2,
                "in_txn_date": "2025-05-04",
                "in_account_name": "K Card",
                "amount_cents": 50000,
                "currency": "USD",
            }
        ],
        columns=transfers.CHOICE_COLUMNS,
    )
    rows = choice_rows(frame)
    assert rows[0]["group_number"] == 1
    assert rows[0]["row_key"] == "bank1-bank2"
    assert choice_rows(frame.iloc[0:0]) == []


def test_detection_message_wording() -> None:
    """Check: the message reads well for each combination of counts."""
    assert detection_message(DetectionResult(2, 1)) == (
        "2 new transfers found. 1 possible transfer needs your choice below."
    )
    assert detection_message(DetectionResult(1, 0)) == "1 new transfer found."
    assert detection_message(DetectionResult(0, 2)) == (
        "2 possible transfers need your choice below."
    )
    assert detection_message(DetectionResult(0, 0)) == "No new transfers found."


def brokerage_choices_frame() -> pd.DataFrame:
    """Helper: choices where bank row 4 and brokerage row 4 share a number."""
    columns = transfers.CHOICE_COLUMNS
    base = {
        "group_number": 1,
        "out_txn_date": "2025-05-03",
        "out_account_name": "K Checking",
        "in_txn_date": "2025-05-04",
        "in_account_name": "K Brokerage",
        "amount_cents": 50000,
        "currency": "USD",
    }
    frame = pd.DataFrame(
        [
            {
                **base,
                "out_transaction_id": 4,
                "out_activity_id": None,
                "in_transaction_id": None,
                "in_activity_id": 4,
            },
            {
                **base,
                "out_transaction_id": 4,
                "out_activity_id": None,
                "in_transaction_id": 9,
                "in_activity_id": None,
                "in_account_name": "K Card",
            },
        ],
        columns=columns,
    )
    # Real lists hold these as nullable whole numbers (`Int64`), never floats.
    id_columns = [name for name in columns if name.endswith("_id")]
    return frame.astype({name: "Int64" for name in id_columns})


def test_choice_row_ids_are_unique_even_when_a_bank_id_equals_an_activity_id() -> None:
    """Check: `bank4-brokerage4` and `bank4-bank9` never collide."""
    rows = choice_rows(brokerage_choices_frame())
    assert [row["row_key"] for row in rows] == ["bank4-brokerage4", "bank4-bank9"]


def test_the_brokerage_suffix_goes_only_on_the_brokerage_side() -> None:
    """Check: `(brokerage)` follows the account name of a brokerage side only."""
    rows = choice_rows(brokerage_choices_frame())
    assert rows[0]["out_account_name"] == "K Checking"
    assert rows[0]["in_account_name"] == "K Brokerage" + BROKERAGE_SUFFIX
    assert rows[1]["in_account_name"] == "K Card"

    pairs = pairs_frame()
    pairs.loc[0, "out_activity_id"] = 8
    pairs.loc[0, "out_transaction_id"] = None
    shown = pair_rows(pairs)
    assert shown[0]["out_account_name"] == "K Checking" + BROKERAGE_SUFFIX
    assert shown[0]["in_account_name"] == "K Card"
    assert shown[1]["out_account_name"] == "K Checking"


def test_candidate_from_row_turns_missing_ids_into_none() -> None:
    """Check: a grid row with None, or with missing keys, gives the right pair."""
    row = {
        "out_transaction_id": 4,
        "out_activity_id": None,
        "in_transaction_id": None,
        "in_activity_id": 12,
    }
    assert candidate_from_row(row) == CandidatePair(4, None, in_activity_id=12)
    assert candidate_from_row({"out_transaction_id": 1, "in_transaction_id": 2}) == (
        CandidatePair(1, 2)
    )


# --- Cross-currency display ---------------------------------------------------------

NO_RATE_ONE = (
    "1 row could not be checked for a transfer in another currency because an "
    'exchange rate is missing. Press "Get exchange rates", then "Find transfers now".'
)
NO_RATE_MANY = (
    "2 rows could not be checked for a transfer in another currency because an "
    'exchange rate is missing. Press "Get exchange rates", then "Find transfers now".'
)


def test_gap_text_writes_basis_points_as_a_percentage() -> None:
    """Check: whole-number maths gives two decimals; None gives nothing."""
    assert gap_text(40) == "0.40%"
    assert gap_text(300) == "3.00%"
    assert gap_text(5) == "0.05%"
    assert gap_text(0) == "0.00%"
    assert gap_text(None) == ""


def test_rows_without_rate_text_for_none_one_and_many() -> None:
    """Check: nothing for 0, singular for 1, plural for more."""
    assert rows_without_rate_text(0) == ""
    assert rows_without_rate_text(1) == NO_RATE_ONE
    assert rows_without_rate_text(2) == NO_RATE_MANY


def test_the_detection_message_adds_the_no_rate_sentence_only_when_needed() -> None:
    """Check: unchanged for 0; appended after the usual sentences otherwise."""
    assert detection_message(DetectionResult(1, 0, 0)) == "1 new transfer found."
    assert detection_message(DetectionResult(1, 0, 2)) == (
        "1 new transfer found. " + NO_RATE_MANY
    )
    assert detection_message(DetectionResult(0, 0, 1)) == (
        "No new transfers found. " + NO_RATE_ONE
    )


def cross_currency_pairs_frame() -> pd.DataFrame:
    """Helper: one cross-currency pair, shaped like `transfers.list_pairs`."""
    return pd.DataFrame(
        [
            {
                "pair_id": 7,
                "out_transaction_id": 20,
                "out_txn_date": "2025-03-03",
                "out_account_name": "K Checking",
                "in_transaction_id": 21,
                "in_txn_date": "2025-03-04",
                "in_account_name": "L Euro",
                "amount_cents": 80320,
                "currency": "EUR",
                "out_amount_cents": -100000,
                "out_currency": "USD",
                "made_by": "user",
            }
        ],
        columns=transfers.PAIR_COLUMNS,
    )


def test_pair_rows_show_each_amount_in_its_own_currency() -> None:
    """Check: Out amount and In amount carry their own currency codes."""
    row = pair_rows(cross_currency_pairs_frame())[0]
    assert row["out_amount_cents_display"] == format_money(-100000, "USD")
    assert row["amount_cents_display"] == format_money(80320, "EUR")


def test_choice_rows_carry_the_rate_date_and_the_gap() -> None:
    """Check: a cross-currency choice shows its rate date and Apart text."""
    frame = pd.DataFrame(
        [
            {
                "group_number": 1,
                "out_transaction_id": 1,
                "out_txn_date": "2025-03-03",
                "out_account_name": "K Checking",
                "in_transaction_id": 2,
                "in_txn_date": "2025-03-04",
                "in_account_name": "L Euro",
                "amount_cents": 80320,
                "currency": "EUR",
                "out_amount_cents": -100000,
                "out_currency": "USD",
                "rate_date": "2025-02-28",
                "gap_basis_points": 40,
            },
            {
                "group_number": 2,
                "out_transaction_id": 3,
                "out_txn_date": "2025-03-03",
                "out_account_name": "K Checking",
                "in_transaction_id": 4,
                "in_txn_date": "2025-03-04",
                "in_account_name": "K Card",
                "amount_cents": 5000,
                "currency": "USD",
                "out_amount_cents": -5000,
                "out_currency": "USD",
                "rate_date": None,
                "gap_basis_points": None,
            },
        ],
        columns=transfers.CHOICE_COLUMNS,
    ).astype({"gap_basis_points": "Int64"})
    cross, same = choice_rows(frame)
    assert cross["out_amount_cents_display"] == format_money(-100000, "USD")
    assert cross["amount_cents_display"] == format_money(80320, "EUR")
    assert cross["rate_date"] == "2025-02-28"
    assert cross["gap_text"] == "0.40%"
    assert same["rate_date"] is None
    assert same["gap_text"] == ""


def test_the_grid_headers() -> None:
    """Check: the titles, in their order."""
    assert [column["headerName"] for column in PAIRS_GRID_COLUMNS] == [
        "Out date",
        "Out account",
        "Out amount",
        "In date",
        "In account",
        "In amount",
        "Found",
    ]
    assert [column["headerName"] for column in CHOICES_GRID_COLUMNS] == [
        "Group",
        "Out date",
        "Out account",
        "Out amount",
        "In date",
        "In account",
        "In amount",
        "Rate date",
        "Apart",
    ]
