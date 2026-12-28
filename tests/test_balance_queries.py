"""Tests for the balance-history readers in `finance/queries.py`.

Each test builds a small invented database: accounts, a few rows, saved
balances (as a sync would save them) and typed values. Nothing here is real.
"""

import datetime
import sqlite3

import pytest
from conftest import add_brokerage_row, insert_cross_source_pair, raw_refund_link
from household import IDS

from finance import (
    balance_history,
    db,
    queries,
    records,
    sample_data,
    sample_redesign,
    splits,
    transfers,
)

MARCH_31 = datetime.date(2025, 3, 31)


def day(month: int, day_of_month: int) -> datetime.date:
    """Helper: a date in 2025."""
    return datetime.date(2025, month, day_of_month)


def add_bank(
    connection: sqlite3.Connection,
    name: str,
    account_type: str = "checking",
    currency: str = "USD",
) -> int:
    """Helper: an invented bank account of the given type."""
    return records.add_account(
        connection, name, "Test Bank", "p1", currency, account_type=account_type
    )


def add_brokerage(connection: sqlite3.Connection, name: str = "Broker") -> int:
    """Helper: an invented brokerage account (no account type)."""
    return records.add_account(
        connection, name, "Test Bank", "p1", "USD", export_format="schwab_brokerage"
    )


def add_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    currency: str = "USD",
) -> int:
    """Helper: one invented row (typed by hand; the view lists it like a bank row)."""
    return records.add_transaction(
        connection, account_id, when, cents, currency, "TEST"
    )


def save_balance(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    proven: bool = True,
    fetched_at: str = "2025-12-01T06:00:00+00:00",
) -> None:
    """Helper: a balance as a sync saves it, with raw SQL."""
    connection.execute(
        "INSERT INTO balance_snapshots (account_id, service, as_of_date, fetched_at,"
        " balance_cents, currency, signs_proven)"
        " SELECT ?, 'simplefin', ?, ?, ?, currency, ? FROM accounts"
        " WHERE account_id = ?",
        (account_id, when.isoformat(), fetched_at, cents, int(proven), account_id),
    )


def type_value(
    connection: sqlite3.Connection, account_id: int, when: datetime.date, cents: int
) -> None:
    """Helper: a value as somebody types it, with raw SQL."""
    connection.execute(
        "INSERT INTO past_values (account_id, value_date, value_cents, currency,"
        " entered_at) SELECT ?, ?, ?, currency, '2026-12-22T09:00:00+00:00'"
        " FROM accounts WHERE account_id = ?",
        (account_id, when.isoformat(), cents, account_id),
    )


def cents_on(connection: sqlite3.Connection, account_id: int, when: datetime.date):
    """Helper: one account's balance on one day, in cents, or None."""
    for found in queries.get_balances_on(connection, [when]):
        if found.account_id == account_id:
            return found.balance_cents
    return None


# --- Bank accounts -----------------------------------------------------------------


def test_a_bank_account_from_the_database(connection: sqlite3.Connection) -> None:
    """Check: the reader gives the math the saved balance and the daily sums."""
    checking = add_bank(connection, "Checking")
    add_row(connection, checking, day(3, 1), -1)
    add_row(connection, checking, day(3, 20), -20_000)
    add_row(connection, checking, day(3, 25), 2_000)
    add_row(connection, checking, day(3, 25), 3_000)
    save_balance(connection, checking, MARCH_31, 100_000)

    history = queries.get_account_histories(connection)[checking]
    assert history.changes == {day(3, 1): -1, day(3, 20): -20_000, day(3, 25): 5_000}
    assert (history.first_day, history.last_day) == (day(3, 1), MARCH_31)
    assert cents_on(connection, checking, day(3, 24)) == 95_000
    assert cents_on(connection, checking, day(3, 19)) == 115_000


def test_the_days_latest_fetch_is_the_saved_balance(
    connection: sqlite3.Connection,
) -> None:
    """Check: two saved balances on one day, the later fetch counts."""
    checking = add_bank(connection, "Checking")
    save_balance(connection, checking, MARCH_31, 222, fetched_at="2025-03-31T20:00:00")
    save_balance(connection, checking, MARCH_31, 111, fetched_at="2025-03-31T06:00:00")
    assert cents_on(connection, checking, MARCH_31) == 222


def test_typed_values_are_known_values_and_a_saved_one_wins(
    connection: sqlite3.Connection,
) -> None:
    """Check: typed values are read; on a saved day the saved one is used."""
    checking = add_bank(connection, "Checking")
    type_value(connection, checking, day(1, 31), 5_000)
    type_value(connection, checking, MARCH_31, 9_999)
    save_balance(connection, checking, MARCH_31, 7_000)

    known = queries.get_account_histories(connection)[checking].known
    assert [(value.day, value.how) for value in known] == [
        (day(1, 31), "typed"),
        (MARCH_31, "saved"),
    ]
    assert cents_on(connection, checking, MARCH_31) == 7_000


def test_a_hidden_duplicate_is_not_taken_back(connection: sqlite3.Connection) -> None:
    """Check: the view leaves the marked twin out."""
    card = add_bank(connection, "Card", "credit_card")
    csv_row, synced_row = insert_cross_source_pair(
        connection, card, -1_500, "2025-03-20", "2025-03-20"
    )
    connection.execute(
        "INSERT INTO possible_duplicates (transaction_id, matched_transaction_id,"
        " found_at, status, status_changed_at)"
        " VALUES (?, ?, '2025-03-21T09:00:00', 'waiting', '2025-03-21T09:00:00')",
        (synced_row, csv_row),
    )
    save_balance(connection, card, MARCH_31, -10_000)

    history = queries.get_account_histories(connection)[card]
    assert history.changes == {day(3, 20): -1_500}
    # Only one 15.00 purchase is in the history; the end of its day is saved
    # balance minus nothing after it. (Its day is the oldest, so no earlier day.)
    assert cents_on(connection, card, day(3, 20)) == -10_000
    assert history.first_day == day(3, 20)


def test_a_broken_up_receipt_is_taken_back_once(connection: sqlite3.Connection) -> None:
    """Check: its pieces add up to the whole row."""
    checking = add_bank(connection, "Checking")
    add_row(connection, checking, day(3, 1), 0)
    receipt = add_row(connection, checking, day(3, 20), -10_001)
    splits.split_transaction(
        connection,
        receipt,
        [
            splits.SplitPiece(-3_333),
            splits.SplitPiece(-3_334),
            splits.SplitPiece(-3_334),
        ],
    )
    save_balance(connection, checking, MARCH_31, 50_000)

    assert queries.get_account_histories(connection)[checking].changes[day(3, 20)] == (
        -10_001
    )
    assert cents_on(connection, checking, day(3, 19)) == 60_001


def test_linking_a_refund_changes_no_balance(connection: sqlite3.Connection) -> None:
    """Check: balances go by the bank's own dates and accounts."""
    checking = add_bank(connection, "Checking")
    card = add_bank(connection, "Card", "credit_card")
    purchase = add_row(connection, card, day(3, 12), -12_000)
    refund = add_row(connection, checking, day(6, 5), 4_000)
    for account in (checking, card):
        add_row(connection, account, day(1, 2), -100)
        save_balance(connection, account, day(9, 30), 50_000)
    days = [day(2, 1), day(3, 12), day(6, 4), day(6, 5), day(9, 30)]
    before = queries.get_balances_on(connection, days)

    raw_refund_link(connection, (refund, None), (purchase, None))

    assert queries.get_balances_on(connection, days) == before
    assert cents_on(connection, checking, day(6, 4)) == 46_000


def test_a_transfer_between_own_accounts_moves_both_balances(
    connection: sqlite3.Connection,
) -> None:
    """Check: transfers are not spending, but they do change what each account holds."""
    checking = add_bank(connection, "Checking")
    savings = add_bank(connection, "Savings", "savings")
    add_row(connection, checking, day(3, 20), -100_000)
    add_row(connection, savings, day(3, 20), 100_000)
    transfers.detect_transfers(connection)
    pairs = connection.execute("SELECT COUNT(*) FROM transfer_pairs").fetchone()[0]
    assert pairs == 1
    save_balance(connection, checking, MARCH_31, 0)
    save_balance(connection, savings, MARCH_31, 100_000)
    type_value(connection, checking, day(3, 19), 100_000)
    type_value(connection, savings, day(3, 19), 0)

    histories = queries.get_account_histories(connection)
    assert histories[checking].changes == {day(3, 20): -100_000}
    assert histories[savings].changes == {day(3, 20): 100_000}
    assert balance_history.saved_mismatches(histories[checking]) == []


def test_a_row_in_another_currency_is_left_out_and_counted(
    connection: sqlite3.Connection,
) -> None:
    """Check: edge case, it cannot be added to a balance in the account's currency."""
    checking = add_bank(connection, "Checking")
    add_row(connection, checking, day(3, 10), -1_000)
    add_row(connection, checking, day(3, 10), -9_999, currency="EUR")
    add_row(connection, checking, day(3, 12), -5, currency="EUR")
    save_balance(connection, checking, MARCH_31, 10_000)

    reading = queries.read_balance_history(connection)
    assert reading.histories[checking].changes == {day(3, 10): -1_000}
    assert reading.left_out == {checking: 2}


def test_an_account_with_no_known_value_has_no_history(
    connection: sqlite3.Connection,
) -> None:
    """Check: an account with no known value has no history."""
    checking = add_bank(connection, "Checking")
    add_row(connection, checking, day(3, 10), -1_000)
    assert queries.get_account_histories(connection) == {}
    assert queries.get_balances_on(connection, [day(3, 10)]) == []
    assert queries.get_month_end_balances(connection, checking) == []


def test_balances_on_several_days_for_several_accounts(
    connection: sqlite3.Connection,
) -> None:
    """Check: every account on every day it has, marks included."""
    checking = add_bank(connection, "Checking")
    card = add_bank(connection, "Card", "credit_card")
    add_row(connection, checking, day(2, 1), -100)
    save_balance(connection, checking, MARCH_31, 1_000)
    save_balance(connection, card, MARCH_31, -500, proven=False)

    found = queries.get_balances_on(connection, [day(1, 31), day(2, 28), MARCH_31])
    assert [(f.account_id, f.day, f.balance_cents, f.how) for f in found] == [
        (checking, day(2, 28), 1_000, "worked_out"),
        (checking, MARCH_31, 1_000, "saved"),
        (card, MARCH_31, -500, "saved"),
    ]
    assert [f.signs_proven for f in found] == [True, True, False]


def test_month_end_balances_come_newest_first(connection: sqlite3.Connection) -> None:
    """Check: each month's last day, then the last day with data."""
    checking = add_bank(connection, "Checking")
    add_row(connection, checking, day(1, 15), 1_000)
    add_row(connection, checking, day(2, 10), -300)
    add_row(connection, checking, day(4, 5), 50)
    save_balance(connection, checking, MARCH_31, 2_000)

    month_ends = queries.get_month_end_balances(connection, checking)
    assert [(b.day, b.balance_cents, b.how) for b in month_ends] == [
        (day(4, 5), 2_050, "worked_out"),
        (MARCH_31, 2_000, "saved"),
        (day(2, 28), 2_000, "worked_out"),
        (day(1, 31), 2_300, "worked_out"),
    ]


# --- Brokerage ---------------------------------------------------------------------


def test_only_money_in_or_out_rows_are_money_moved(
    connection: sqlite3.Connection,
) -> None:
    """Check: a Buy, a dividend, a share Journal and no amount are not."""
    broker = add_brokerage(connection)
    add_brokerage_row(connection, broker, "2025-03-05", "Funds Received", 200_000)
    add_brokerage_row(connection, broker, "2025-03-06", "Wire Sent", -50_000)
    add_brokerage_row(connection, broker, "2025-03-07", "Journal", 1_234)
    add_brokerage_row(connection, broker, "2025-03-08", "Buy", -100_000, "AAA1", 10)
    add_brokerage_row(connection, broker, "2025-03-09", "Cash Dividend", 4_500, "AAA1")
    add_brokerage_row(connection, broker, "2025-03-10", "Journal", None, "AAA1", 50_000)
    add_brokerage_row(connection, broker, "2025-03-11", "Funds Received", None)
    add_brokerage_row(
        connection, broker, "2025-03-12", "Funds Received", 999, currency="EUR"
    )
    type_value(connection, broker, day(3, 1), 1_000_000)

    reading = queries.read_balance_history(connection)
    assert reading.histories[broker].changes == {
        day(3, 5): 200_000,
        day(3, 6): -50_000,
        day(3, 7): 1_234,
    }
    # The row with no amount and the one in euros.
    assert reading.left_out == {broker: 2}


def test_a_moneylink_deposit_is_money_moved(connection: sqlite3.Connection) -> None:
    """The account rises on the day of the deposit; the known values stay.

    From 10,000.00 to 13,000.00 in 30 days with 2,000.00 deposited, the market moved it
    by 1,000.00. After ten days that is 333.33, and the deposit is there as a whole.
    """
    broker = add_brokerage(connection)
    add_brokerage_row(connection, broker, "2025-03-11", "MoneyLink Deposit", 200_000)
    add_brokerage_row(connection, broker, "2025-03-12", "Credit Interest", 5)
    type_value(connection, broker, day(3, 1), 1_000_000)
    save_balance(connection, broker, MARCH_31, 1_300_000)

    reading = queries.read_balance_history(connection)
    assert reading.histories[broker].changes == {day(3, 11): 200_000}
    assert cents_on(connection, broker, day(3, 1)) == 1_000_000
    assert cents_on(connection, broker, day(3, 11)) == 1_233_333
    assert cents_on(connection, broker, MARCH_31) == 1_300_000


def test_a_brokerage_account_from_the_database(connection: sqlite3.Connection) -> None:
    """Check: 12,333.33 on 11 March, and the stretch it lies in."""
    broker = add_brokerage(connection)
    add_brokerage_row(connection, broker, "2025-03-11", "Funds Received", 200_000)
    type_value(connection, broker, day(3, 1), 1_000_000)
    save_balance(connection, broker, MARCH_31, 1_300_000)

    assert cents_on(connection, broker, day(3, 11)) == 1_233_333
    assert cents_on(connection, broker, day(2, 28)) is None
    assert cents_on(connection, broker, day(4, 1)) is None
    [stretch] = queries.get_brokerage_stretches(connection, broker)
    assert (stretch.start.day, stretch.end.day) == (day(3, 1), MARCH_31)
    assert (stretch.money_moved_cents, stretch.market_movement_cents) == (
        200_000,
        100_000,
    )


def test_a_brokerage_without_activity_counts_all_change_as_market(
    connection: sqlite3.Connection,
) -> None:
    """Check: edge case, linked by sync with no activity file."""
    broker = add_brokerage(connection)
    save_balance(connection, broker, day(3, 1), 100)
    save_balance(connection, broker, MARCH_31, 400)
    [stretch] = queries.get_brokerage_stretches(connection, broker)
    assert (stretch.money_moved_cents, stretch.market_movement_cents) == (0, 300)


def test_stretches_are_only_for_brokerage(connection: sqlite3.Connection) -> None:
    """Check: a bank account, or an unknown one, has no stretches."""
    checking = add_bank(connection, "Checking")
    save_balance(connection, checking, day(3, 1), 1)
    save_balance(connection, checking, MARCH_31, 2)
    assert queries.get_brokerage_stretches(connection, checking) == []
    assert queries.get_brokerage_stretches(connection, 999) == []


def test_brokerage_month_ends_are_estimates_between_known_values(
    connection: sqlite3.Connection,
) -> None:
    """Check: the month-end table for a brokerage, newest first."""
    broker = add_brokerage(connection)
    type_value(connection, broker, day(1, 1), 0)
    type_value(connection, broker, day(3, 2), 5_900)

    month_ends = queries.get_month_end_balances(connection, broker)
    # 59.00 over 60 days: 30 days to 31 Jan, 58 to 28 Feb.
    assert [(b.day, b.balance_cents, b.how) for b in month_ends] == [
        (day(3, 2), 5_900, "typed"),
        (day(2, 28), 5_703, "estimated"),
        (day(1, 31), 2_950, "estimated"),
    ]


@pytest.mark.parametrize("account_type", ["checking", "savings", "credit_card"])
def test_every_bank_type_has_a_history(
    connection: sqlite3.Connection, account_type: str
) -> None:
    """Check: checking, savings and cards are worked out the same way."""
    account = add_bank(connection, "Account", account_type)
    add_row(connection, account, day(3, 20), -700)
    save_balance(connection, account, MARCH_31, -100)
    assert cents_on(connection, account, day(3, 20)) == -100
    assert queries.get_account_histories(connection)[account].is_brokerage is False


# --- The sample household ----------------------------------------------------------

SAMPLE_AS_OF = datetime.date(2026, 12, 18)


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    """The whole invented sample household, both layers."""
    connection = db.connect(tmp_path_factory.mktemp("history") / "sample.db")
    db.create_schema(connection)
    sample_data.create_sample_household(connection, IDS)
    sample_redesign.add_redesign_layer(connection, SAMPLE_AS_OF)
    return connection


def account_ids(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: every account's name mapped to its id."""
    rows = connection.execute("SELECT name, account_id FROM accounts")
    return {row["name"]: row["account_id"] for row in rows}


def test_the_sample_has_estimates_for_both_brokerage_accounts(
    sample: sqlite3.Connection,
) -> None:
    """Check: typed values before the 60 saved days give estimates."""
    ids = account_ids(sample)
    for name in ("K Brokerage", "K Roth"):
        month_ends = queries.get_month_end_balances(sample, ids[name])
        kinds = {balance.how for balance in month_ends}
        assert {"estimated", "saved"} <= kinds, name
        oldest_typed_day = SAMPLE_AS_OF - datetime.timedelta(days=395)
        assert month_ends[-1].day.isoformat()[:7] == oldest_typed_day.isoformat()[:7]


def test_the_roths_first_deposit_is_money_moved_not_market(
    sample: sqlite3.Connection,
) -> None:
    """Check: the 6,500.00 Journal falls in the Roth's first stretch."""
    [first, *_rest] = queries.get_brokerage_stretches(
        sample, account_ids(sample)["K Roth"]
    )
    assert first.money_moved_cents == 650_000
    assert first.start.balance_cents == 0


def test_every_account_with_saved_balances_has_a_history(
    sample: sqlite3.Connection,
) -> None:
    """Check: each account in the sample's saved balances can be read back."""
    ids = account_ids(sample)
    histories = queries.get_account_histories(sample)
    for name in (*sample_redesign.SAMPLE_BALANCES, *sample_redesign.SAMPLE_HOLDINGS):
        history = histories[ids[name]]
        assert history.last_day >= SAMPLE_AS_OF, name
        latest = balance_history.balance_on(history, SAMPLE_AS_OF)
        assert latest.how == "saved", name
    # L Card's balances wait for their sign check, so they carry the mark.
    card_day = balance_history.balance_on(histories[ids["L Card"]], SAMPLE_AS_OF)
    assert card_day.signs_proven is False


# --- Cash entries in an account with bank rows ------------------------------------


def add_bank_row(
    connection: sqlite3.Connection,
    account_id: int,
    when: datetime.date,
    cents: int,
    method: str = "csv",
    currency: str = "USD",
) -> int:
    """Helper: one invented row as a CSV upload or a sync stores it (raw SQL)."""
    upload_id = connection.execute(
        "INSERT INTO uploads (account_id, uploaded_at, file_name, rows_added,"
        " duplicates_skipped, method)"
        " VALUES (?, '2025-12-01T09:00:00', 'invented batch', 1, 0, ?)",
        (account_id, method),
    ).lastrowid
    return connection.execute(
        "INSERT INTO transactions (account_id, upload_id, txn_date, amount_cents,"
        " currency, description, source, fingerprint, occurrence)"
        " VALUES (?, ?, ?, ?, ?, 'INVENTED BANK ROW', 'bank', ?, 1)",
        (account_id, upload_id, when.isoformat(), cents, currency, f"f-{upload_id}"),
    ).lastrowid


def test_a_cash_entry_in_an_account_with_csv_rows_is_left_out(
    connection: sqlite3.Connection,
) -> None:
    """Check: the cash never went through the bank, so no day counts it.

    Bank rows: -100.00 on 10 March, -50.00 on 25 March; saved 1,000.00 on 31 March.
    A cash sale of +300.00 typed into the same account on 20 March changes nothing:
    20 March is 1,000.00 + 50.00 = 1,050.00, not 750.00.
    """
    checking = add_bank(connection, "Checking")
    add_bank_row(connection, checking, day(3, 10), -10_000)
    add_bank_row(connection, checking, day(3, 25), -5_000)
    add_row(connection, checking, day(3, 20), 30_000)
    # A cash entry older than every bank row does not stretch the history back.
    add_row(connection, checking, day(2, 1), -700)
    save_balance(connection, checking, MARCH_31, 100_000)

    reading = queries.read_balance_history(connection)
    history = reading.histories[checking]
    assert history.changes == {day(3, 10): -10_000, day(3, 25): -5_000}
    assert history.first_day == day(3, 10)
    assert reading.cash_left_out == {checking: 2}
    assert cents_on(connection, checking, day(3, 20)) == 105_000
    assert cents_on(connection, checking, day(3, 9)) is None


def test_a_synced_row_also_makes_cash_entries_stay_out(
    connection: sqlite3.Connection,
) -> None:
    """Check: rows from a bank sync are bank rows too."""
    card = add_bank(connection, "Card", "credit_card")
    add_bank_row(connection, card, day(3, 20), -1_500, method="simplefin")
    add_row(connection, card, day(3, 22), 30_000)
    save_balance(connection, card, MARCH_31, -1_500)

    reading = queries.read_balance_history(connection)
    assert reading.histories[card].changes == {day(3, 20): -1_500}
    assert reading.cash_left_out == {card: 1}
    assert cents_on(connection, card, day(3, 22)) == -1_500


def test_cash_entries_count_in_a_manual_entries_only_account(
    connection: sqlite3.Connection,
) -> None:
    """Check: with no bank row at all, the cash entries are the history."""
    cash_box = records.add_account(
        connection, "Cash box", "Test Bank", "p1", "USD", account_type="checking"
    )
    add_row(connection, cash_box, day(3, 5), 20_000)
    add_row(connection, cash_box, day(3, 15), -4_500)
    type_value(connection, cash_box, MARCH_31, 15_500)

    reading = queries.read_balance_history(connection)
    assert reading.histories[cash_box].changes == {
        day(3, 5): 20_000,
        day(3, 15): -4_500,
    }
    assert reading.cash_left_out == {}
    # 155.00 + 45.00 = 200.00 before the 15th; worked from a typed value: estimates.
    on_tenth = [b for b in queries.get_balances_on(connection, [day(3, 10)])]
    assert [(b.balance_cents, b.how) for b in on_tenth] == [(20_000, "estimated")]


def test_one_account_with_bank_rows_does_not_change_another(
    connection: sqlite3.Connection,
) -> None:
    """Check: the rule is decided account by account."""
    checking = add_bank(connection, "Checking")
    cash_box = add_bank(connection, "Cash box")
    add_bank_row(connection, checking, day(3, 10), -100)
    add_row(connection, checking, day(3, 11), -200)
    add_row(connection, cash_box, day(3, 11), -300)
    save_balance(connection, checking, MARCH_31, 0)
    type_value(connection, cash_box, MARCH_31, 0)

    histories = queries.get_account_histories(connection)
    assert histories[checking].changes == {day(3, 10): -100}
    assert histories[cash_box].changes == {day(3, 11): -300}


def test_a_broken_up_cash_entry_stays_out_of_an_account_with_bank_rows(
    connection: sqlite3.Connection,
) -> None:
    """Check: its pieces are typed by hand too (they keep their row's source)."""
    checking = add_bank(connection, "Checking")
    add_bank_row(connection, checking, day(3, 10), -100)
    cash = add_row(connection, checking, day(3, 12), -1_001)
    splits.split_transaction(
        connection, cash, [splits.SplitPiece(-500), splits.SplitPiece(-501)]
    )
    save_balance(connection, checking, MARCH_31, 0)

    reading = queries.read_balance_history(connection)
    assert reading.histories[checking].changes == {day(3, 10): -100}
    assert reading.cash_left_out == {checking: 2}


def test_a_bank_row_in_another_currency_still_marks_the_account(
    connection: sqlite3.Connection,
) -> None:
    """Check: a bank row in euros is not counted, yet it marks the account.

    It shows the account has bank rows, so its cash entries still stay out.
    """
    checking = add_bank(connection, "Checking")
    add_bank_row(connection, checking, day(3, 10), -900, currency="EUR")
    add_row(connection, checking, day(3, 12), -100)
    save_balance(connection, checking, MARCH_31, 0)

    reading = queries.read_balance_history(connection)
    assert reading.histories[checking].changes == {}
    assert reading.left_out == {checking: 1}
    assert reading.cash_left_out == {checking: 1}


def test_a_saved_balance_in_another_currency_is_left_out_and_counted(
    connection: sqlite3.Connection,
) -> None:
    """Check: review finding 7, it cannot anchor a balance in the account's."""
    checking = add_bank(connection, "Checking")
    connection.execute(
        "INSERT INTO balance_snapshots (account_id, service, as_of_date, fetched_at,"
        " balance_cents, currency, signs_proven)"
        " VALUES (?, 'simplefin', '2025-03-30', '2025-03-30T06:00:00', 5, 'EUR', 1)",
        (checking,),
    )
    save_balance(connection, checking, MARCH_31, 7)
    reading = queries.read_balance_history(connection)
    assert [value.day for value in reading.histories[checking].known] == [MARCH_31]
    assert reading.left_out == {checking: 1}
