"""The Transfers page's grids and message helpers.

A *transfer* is money moving between two of our own accounts (see
`finance/transfers.py`). The page shows two grids: the pairs the app has
applied, and the possible pairs that wait for a choice. This file holds
everything about them that is not a callback, so tests can reach it without a
browser.

One side of a pair may be a brokerage account (money moved to or from a
brokerage or retirement account). Such a side has an activity id instead of a
transaction id, and its account name ends with ` (brokerage)` so the user can tell
the two kinds apart at a glance.
"""

import pandas as pd

from app.components import grid
from finance.transfers import (
    MADE_BY_DETECTED,
    MADE_BY_USER,
    CandidatePair,
    DetectionResult,
    RowKey,
)

DETECT_ID = "transfers-detect"
MESSAGE_ID = "transfers-message"
PAIRS_GRID_ID = "transfer-pairs-grid"
REJECT_ID = "transfer-reject"
CHOICES_GRID_ID = "transfer-choices-grid"
NOTE_ID = "transfers-choices-note"
CHOOSE_ID = "transfer-choose"
NOT_A_PAIR_ID = "transfer-not-a-pair"

FOUND_AUTOMATICALLY_LABEL = "found automatically"
CHOSEN_BY_YOU_LABEL = "chosen by you"
_FOUND_LABELS = {
    MADE_BY_DETECTED: FOUND_AUTOMATICALLY_LABEL,
    MADE_BY_USER: CHOSEN_BY_YOU_LABEL,
}

# Shown after the account name of a brokerage side. It lives here, not in
# `finance/`, because it is display text; `finance/` only says which side is
# the brokerage one (by its activity id).
BROKERAGE_SUFFIX = " (brokerage)"

NO_PAIRS_MESSAGE = "No transfers in these dates."
NO_CHOICES_MESSAGE = "Nothing needs your choice."
SELECT_A_ROW_MESSAGE = "Select a row first."
TRANSFER_UNDONE_MESSAGE = "Transfer undone. Those two rows are never paired again."
PAIR_CHOSEN_MESSAGE = "Pair applied."
NOT_A_PAIR_MESSAGE = "Noted. Those two rows are never proposed again."

# Each amount is shown in its own currency, because the two halves of a
# cross-currency transfer are in different ones.
PAIRS_GRID_COLUMNS = [
    grid.text_column("out_txn_date", "Out date"),
    grid.text_column("out_account_name", "Out account"),
    grid.money_column("out_amount_cents", "Out amount", "out_currency"),
    grid.text_column("in_txn_date", "In date"),
    grid.text_column("in_account_name", "In account"),
    grid.money_column("amount_cents", "In amount"),
    grid.text_column("found_label", "Found"),
]
CHOICES_GRID_COLUMNS = [
    grid.text_column("group_number", "Group"),
    grid.text_column("out_txn_date", "Out date"),
    grid.text_column("out_account_name", "Out account"),
    grid.money_column("out_amount_cents", "Out amount", "out_currency"),
    grid.text_column("in_txn_date", "In date"),
    grid.text_column("in_account_name", "In account"),
    grid.money_column("amount_cents", "In amount"),
    grid.text_column("rate_date", "Rate date"),
    grid.text_column("gap_text", "Apart"),
]

# Hundredths of a percent in a whole percent (a *basis point* is one hundredth
# of a percent).
BASIS_POINTS_PER_PERCENT = 100

NO_RATE_SENTENCE_START = "could not be checked for a transfer in another currency"
NO_RATE_SENTENCE_END = (
    'because an exchange rate is missing. Press "Get exchange rates", then '
    '"Find transfers now".'
)


def gap_text(basis_points: int | None) -> str:
    """Write a gap in basis points as a percentage.

    Uses whole-number division only, so no float touches the figure.

    Args:
        basis_points: Hundredths of a percent, or None for a same-currency
            candidate.

    Returns:
        For example `40` gives `0.40%` and `300` gives `3.00%`; None gives an
        empty string.
    """
    if basis_points is None:
        return ""
    whole_percent, hundredths = divmod(basis_points, BASIS_POINTS_PER_PERCENT)
    return f"{whole_percent}.{hundredths:02d}%"


def rows_without_rate_text(count: int) -> str:
    """Say how many rows could not be checked for lack of an exchange rate.

    Args:
        count: The number of money-out rows with no stored rate.

    Returns:
        An empty string for 0; otherwise a sentence in the singular or plural
        telling the user how to fix it.
    """
    if count == 0:
        return ""
    if count == 1:
        return f"1 row {NO_RATE_SENTENCE_START} {NO_RATE_SENTENCE_END}"
    return f"{count} rows {NO_RATE_SENTENCE_START} {NO_RATE_SENTENCE_END}"


def _mark_brokerage_sides(rows: list[dict]) -> None:
    """Add the brokerage suffix to the account name of each brokerage side.

    Args:
        rows: Grid rows from `pair_rows` or `choice_rows`; changed in place.
    """
    for row in rows:
        if row["out_activity_id"] is not None:
            row["out_account_name"] += BROKERAGE_SUFFIX
        if row["in_activity_id"] is not None:
            row["in_account_name"] += BROKERAGE_SUFFIX


def pair_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn the confirmed pairs into grid rows.

    Args:
        frame: A table shaped like `transfers.list_pairs`.

    Returns:
        One dict per pair with plain values, the amount as display text, a
        `found_label` saying who made the pair, and `(brokerage)` after the
        name of a brokerage account.
    """
    rows = grid.frame_to_row_data(
        frame, PAIRS_GRID_COLUMNS, lambda row: str(row["pair_id"])
    )
    for row in rows:
        row["found_label"] = _FOUND_LABELS[row["made_by"]]
    _mark_brokerage_sides(rows)
    return rows


def candidate_from_row(row: dict) -> CandidatePair:
    """Rebuild the candidate a selected choices-grid row stands for.

    Args:
        row: A row dict from `choice_rows`. A missing or empty id (None) means
            that side is not that kind of row.

    Returns:
        The `CandidatePair` to pass to `choose_pair` or `reject_candidate`.
    """
    return CandidatePair(
        out_transaction_id=row.get("out_transaction_id"),
        in_transaction_id=row.get("in_transaction_id"),
        out_activity_id=row.get("out_activity_id"),
        in_activity_id=row.get("in_activity_id"),
    )


def _key_text(key: RowKey) -> str:
    """Write a row key as text, such as `bank4` or `brokerage12`.

    Args:
        key: A row key from `CandidatePair.out_key` or `in_key`.

    Returns:
        The kind and the id joined together.
    """
    kind, row_id = key
    return f"{kind}{row_id}"


def _choice_row_key(row: dict) -> str:
    """Make a choice row's unique id, such as `bank4-brokerage12`.

    A bank row 4 and a brokerage row 4 are different rows, so the kind is part
    of the id; two choices can then never share one.

    Args:
        row: A plain row dict with the four id fields.

    Returns:
        `"{out key}-{in key}"`.
    """
    pair = candidate_from_row(row)
    return f"{_key_text(pair.out_key)}-{_key_text(pair.in_key)}"


def choice_rows(frame: pd.DataFrame) -> list[dict]:
    """Turn the waiting choices into grid rows.

    Args:
        frame: A table shaped like `transfers.list_choices`.

    Returns:
        One dict per possible pair; candidates that share a row share a
        `group_number`. A brokerage account's name ends with `(brokerage)`.
        `gap_text` says how far apart a cross-currency pair is (empty for a
        same-currency one).
    """
    rows = grid.frame_to_row_data(frame, CHOICES_GRID_COLUMNS, _choice_row_key)
    for row in rows:
        row["gap_text"] = gap_text(row["gap_basis_points"])
    _mark_brokerage_sides(rows)
    return rows


def detection_message(result: DetectionResult) -> str:
    """Say what a run of detection did.

    Args:
        result: What `transfers.detect_transfers` returned.

    Returns:
        For example `2 new transfers found. 1 possible transfer needs your
        choice below.` When some rows had no exchange rate, the no-rate
        sentence is added at the end.
    """
    sentences = []
    if result.pairs_added == 1:
        sentences.append("1 new transfer found.")
    elif result.pairs_added > 1:
        sentences.append(f"{result.pairs_added} new transfers found.")

    if result.choices_waiting == 1:
        sentences.append("1 possible transfer needs your choice below.")
    elif result.choices_waiting > 1:
        sentences.append(
            f"{result.choices_waiting} possible transfers need your choice below."
        )
    if not sentences:
        sentences.append("No new transfers found.")

    # Rows that could not be checked are worth knowing about every time.
    no_rate_sentence = rows_without_rate_text(result.rows_without_rate)
    if no_rate_sentence:
        sentences.append(no_rate_sentence)
    return " ".join(sentences)
