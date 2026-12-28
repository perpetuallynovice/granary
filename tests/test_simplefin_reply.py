"""Tests for finance/sync/simplefin_reply.py: reading a reply, no network.

Every reply is invented (tests/simplefin_replies.py).
"""

import datetime
import json

import pytest
import simplefin_replies as replies

from finance.sync import simplefin_reply, snapshots

TODAY = datetime.date(2026, 12, 16)


def seconds(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    """Helper: a UTC date and time as Unix seconds."""
    moment = datetime.datetime(year, month, day, hour, minute, tzinfo=datetime.UTC)
    return int(moment.timestamp())


POSTED = seconds(2026, 12, 10)


def read_one(transactions: list[dict] | None, currency: str = "USD"):
    """Helper: read a reply holding one account with these transactions."""
    account = replies.account("acc-1", "Card", "con-1", currency, transactions)
    text = replies.reply([account], [replies.connection("con-1", "Invented Bank")])
    return simplefin_reply.read_reply(text, TODAY).accounts["acc-1"]


# --- the account list -----------------------------------------------------------


def test_the_account_list_has_name_bank_and_currency() -> None:
    """Check: the bank is the connection's `org_name`, else its `name`."""
    without_org_name = replies.connection("con-2", "Second Bank")
    del without_org_name["org_name"]
    text = replies.reply(
        [
            replies.account("acc-1", "Card", "con-1"),
            replies.account("acc-2", "Checking", "con-2", "EUR"),
        ],
        [replies.connection("con-1", "First Bank"), without_org_name],
    )

    assert simplefin_reply.read_account_list(text) == [
        simplefin_reply.SimpleFinAccount("acc-1", "Card", "First Bank", "USD"),
        simplefin_reply.SimpleFinAccount("acc-2", "Checking", "Second Bank", "EUR"),
    ]


def test_accounts_of_wrong_shape_are_left_out_of_the_list() -> None:
    """Check: no id, a custom currency, and something that is not an object."""
    no_id = replies.account("x", "No id", "con-1")
    del no_id["id"]
    text = replies.reply(
        [
            no_id,
            replies.account("acc-2", "Points", "con-1", "https://points.invalid/p"),
            "not an account",
            replies.account("acc-3", "Good", "con-1"),
        ],
        [replies.connection("con-1", "First Bank")],
    )

    listed = simplefin_reply.read_account_list(text)

    assert [account.account_id for account in listed] == ["acc-3"]


def test_balances_are_never_in_the_list() -> None:
    """Check: only four fields come out."""
    text = replies.reply([replies.account("acc-1", "Card", "con-1")], [])

    (listed,) = simplefin_reply.read_account_list(text)

    assert set(vars(listed)) == {"account_id", "name", "bank", "currency"}


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"errlist": [], "connections": []}),
        json.dumps({"accounts": [], "connections": []}),
        json.dumps({"accounts": {}, "errlist": [], "connections": []}),
    ],
)
def test_a_top_level_of_wrong_shape_is_refused(text: str) -> None:
    """Check: both readers refuse it, and no earlier error is attached."""
    with pytest.raises(simplefin_reply.ReplyError) as listed:
        simplefin_reply.read_account_list(text)
    with pytest.raises(simplefin_reply.ReplyError) as read:
        simplefin_reply.read_reply(text, TODAY)

    # A JSON error keeps the whole text it failed on, so it must not be linked.
    assert listed.value.__context__ is None
    assert read.value.__context__ is None


# --- amounts --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "cents"),
    [("-12.34", -1234), ("-0.01", -1), ("5", 500), ("0.1", 10), ("1234.56", 123456)],
)
def test_amounts_become_exact_cents(amount: str, cents: int) -> None:
    """Check: numeric strings become whole cents."""
    part = read_one([replies.transaction("t-1", amount, POSTED)])

    assert part.refused is False
    assert [row.amount_cents for row in part.rows] == [cents]


@pytest.mark.parametrize("amount", ["1.234", "1e3", "$5", "1,234.00", "", 5, -12])
def test_an_amount_of_wrong_shape_refuses_the_account(amount: str | int) -> None:
    """Check: never rounded, never guessed; a JSON number is refused too."""
    part = read_one([replies.transaction("t-1", amount, POSTED)])

    assert part.refused is True
    assert part.rows == []


def test_no_float_is_ever_created(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check: JSON numbers with a point are read as Decimal, amounts as int."""
    parsed_with: list[object] = []
    real_loads = json.loads

    def spying_loads(text: str, **options: object) -> object:
        parsed_with.append(options.get("parse_float"))
        return real_loads(text, **options)

    monkeypatch.setattr(json, "loads", spying_loads)

    part = read_one([replies.transaction("t-1", "-12.34", POSTED)])

    assert [factory.__name__ for factory in parsed_with] == ["Decimal"]
    assert type(part.rows[0].amount_cents) is int


# --- the rest of an account's shape ---------------------------------------------


@pytest.mark.parametrize("currency", ["https://points.invalid/p", "usd", "", "USDX"])
def test_a_currency_that_is_not_an_iso_code_refuses_the_account(currency: str) -> None:
    """Check: three upper-case letters only."""
    assert read_one([], currency).refused is True


def test_missing_transactions_means_no_rows() -> None:
    """Check: a quiet account is fine."""
    part = read_one(None)

    assert part.refused is False
    assert part.rows == []


@pytest.mark.parametrize(
    "changes",
    [
        {"id": ""},
        {"id": 7},
        {"posted": -1},
        {"posted": "yesterday"},
        {"posted": True},
        {"posted": 10**15},
        {"transacted_at": -5},
        {"transacted_at": "noon"},
        {"pending": "yes"},
        {"description": None},
    ],
)
def test_one_bad_transaction_refuses_the_whole_account(changes: dict) -> None:
    """Check: an account is accepted or refused whole."""
    bad = {**replies.transaction("t-2", "-1.00", POSTED), **changes}

    part = read_one([replies.transaction("t-1", "-2.00", POSTED), bad])

    assert part.refused is True
    assert part.rows == []


@pytest.mark.parametrize("transactions", [{}, "none", ["not a transaction"]])
def test_transactions_of_wrong_shape_refuse_the_account(transactions: object) -> None:
    """Check: `transactions` must be a list of objects."""
    assert read_one(transactions).refused is True


def test_rows_with_different_ids_are_both_kept() -> None:
    """Check: two identical-looking coffees are two rows."""
    part = read_one(
        [
            replies.transaction("t-1", "-4.50", POSTED),
            replies.transaction("t-2", "-4.50", POSTED),
        ]
    )

    assert [row.transaction_id for row in part.rows] == ["t-1", "t-2"]


def test_one_refused_account_leaves_the_others_accepted() -> None:
    """Check: is per account."""
    bad = replies.account(
        "acc-1", "Card", "con-1", "USD", [replies.transaction("t", "1.234", POSTED)]
    )
    good = replies.account(
        "acc-2", "Checking", "con-1", "USD", [replies.transaction("t", "-1", POSTED)]
    )

    read = simplefin_reply.read_reply(replies.reply([bad, good], []), TODAY)

    assert read.accounts["acc-1"].refused is True
    assert read.accounts["acc-2"].refused is False


def test_an_account_id_used_twice_is_refused() -> None:
    """Check: the app could not tell which rows belong to the link."""
    twice = replies.account("acc-1", "Card", "con-1")

    read = simplefin_reply.read_reply(replies.reply([twice, twice], []), TODAY)

    assert read.accounts["acc-1"].refused is True


def test_problem_texts_hold_no_id_description_or_amount() -> None:
    """Check: a problem phrase is fixed text plus a position."""
    part = read_one(
        [replies.transaction("SECRET-ID", "98.765", POSTED, description="SECRET SHOP")]
    )

    assert part.problem
    for private in ("SECRET-ID", "98.765", "SECRET SHOP", "acc-1"):
        assert private not in part.problem


# --- dates and pending ----------------------------------------------------------


def test_the_purchase_time_dates_the_row_when_there_is_one() -> None:
    """Check: `transacted_at` beats `posted`."""
    row = replies.transaction(
        "t-1", "-1.00", seconds(2026, 12, 12), transacted_at=seconds(2026, 12, 9)
    )

    assert read_one([row]).rows[0].txn_date == datetime.date(2026, 12, 9)


def test_without_a_purchase_time_the_posted_time_dates_the_row() -> None:
    """Check: a `transacted_at` of 0 counts as none."""
    row = replies.transaction("t-1", "-1.00", POSTED, transacted_at=0)

    assert read_one([row]).rows[0].txn_date == datetime.date(2026, 12, 10)


def test_dates_are_utc_days() -> None:
    """Check: 23:50 UTC stays on its UTC day, wherever the computer is."""
    row = replies.transaction("t-1", "-1.00", seconds(2026, 12, 10, 23, 50))

    assert simplefin_reply.row_date(row, TODAY) == datetime.date(2026, 12, 10)


@pytest.mark.parametrize(
    ("posted", "pending", "is_posted"),
    [
        (POSTED, None, True),
        (POSTED, False, True),
        (POSTED, True, False),
        (0, None, False),
    ],
)
def test_pending_rows_are_marked_not_posted(
    posted: int, pending: bool | None, is_posted: bool
) -> None:
    """Check: `pending: true` or `posted: 0` means not posted."""
    part = read_one([replies.transaction("t-1", "-1.00", posted, pending=pending)])

    assert part.rows[0].is_posted is is_posted


def test_a_pending_row_with_no_time_at_all_is_dated_today() -> None:
    """Check: it is only counted, never stored, but it needs a date."""
    row = replies.transaction("t-1", "-1.00", 0, pending=True)

    assert read_one([row]).rows[0].txn_date == TODAY


# --- SimpleFIN's errors ---------------------------------------------------------


def read_with_errors(*errors: dict) -> simplefin_reply.ReadReply:
    """Helper: read a reply of three accounts on two bank logins, plus errors."""
    text = replies.reply(
        [
            replies.account("acc-1", "Card", "con-1"),
            replies.account("acc-2", "Checking", "con-1"),
            replies.account("acc-3", "Other", "con-2"),
        ],
        [],
        errors,
    )
    return simplefin_reply.read_reply(text, TODAY)


def test_gen_auth_stops_every_account() -> None:
    """Check: the access address no longer works."""
    reply = read_with_errors(replies.error("gen.auth"))

    assert reply.stop_all == "access_turned_off"


@pytest.mark.parametrize("code", ["gen.api", "gen.other", "new.thing", "nonsense"])
def test_developer_notes_and_unknown_codes_are_ignored(code: str) -> None:
    """Check: they stop nothing."""
    reply = read_with_errors(replies.error(code, "con-1", "acc-1"))

    assert (reply.stop_all, reply.account_reasons) == (None, {})


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            replies.error("con.auth", conn_id="con-1"),
            {"acc-1": "bank_login_needed", "acc-2": "bank_login_needed"},
        ),
        (replies.error("con.down", conn_id="con-2"), {"acc-3": "bank_try_later"}),
        (
            replies.error("act.failed", account_id="acc-2"),
            {"acc-2": "bank_try_later"},
        ),
        (
            replies.error("act.missingdata", account_id="acc-3"),
            {"acc-3": "bank_try_later"},
        ),
        (
            replies.error("con.auth"),
            dict.fromkeys(["acc-1", "acc-2", "acc-3"], "bank_login_needed"),
        ),
        (
            replies.error("act.failed"),
            dict.fromkeys(["acc-1", "acc-2", "acc-3"], "bank_try_later"),
        ),
    ],
)
def test_each_error_stops_the_accounts_it_is_about(
    error: dict, expected: dict[str, str]
) -> None:
    """Check: one case per kind of error SimpleFIN reports."""
    assert read_with_errors(error).account_reasons == expected


@pytest.mark.parametrize("login_first", [True, False])
def test_a_needed_login_outranks_try_later(login_first: bool) -> None:
    """Check: the reason a person can act on wins, whatever the order."""
    errors = [
        replies.error("con.auth", conn_id="con-2"),
        replies.error("act.failed", account_id="acc-3"),
    ]
    if not login_first:
        errors.reverse()

    assert read_with_errors(*errors).account_reasons == {"acc-3": "bank_login_needed"}


def test_an_error_entry_of_the_wrong_shape_is_ignored() -> None:
    """Check: no crash on a non-object or a code that is not text."""
    reply = simplefin_reply.reason_for_errors(["text", {"code": 7}, {}], [])

    assert reply == (None, {})


def test_simplefins_own_message_is_in_no_result() -> None:
    """Check: `msg` is never read."""
    reply = read_with_errors(
        replies.error("gen.auth"), replies.error("con.auth", conn_id="con-1")
    )

    assert replies.INVENTED_ERROR_MESSAGE not in repr(reply)


# --- balances and holdings --------------------------------------------------------


def read_snapshot(**changes: object) -> snapshots.AccountSnapshot:
    """Helper: the snapshot of an account with these fields changed."""
    account = replies.account("acc-1", "Invest", "con-1", "USD", [])
    account["balance-date"] = POSTED
    account.update(changes)
    account = {name: value for name, value in account.items() if value is not ...}
    text = replies.reply([account], [])
    return simplefin_reply.read_reply(text, TODAY).accounts["acc-1"].snapshot


def codes(snapshot: snapshots.AccountSnapshot) -> list[str]:
    """Helper: a snapshot's problem codes."""
    return [problem.code for problem in snapshot.problems]


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("1234.56", 123456),
        ("-61.9", -6190),
        ("0.00", 0),
        ("-0.07", -7),
        ("5", 500),
        ("1.5000", 150),
        ("100.000", 10000),
    ],
)
def test_a_balance_becomes_exact_cents(text: str, cents: int) -> None:
    """Check: odd cents, zero, money owed, and zeros that carry no value."""
    snapshot = read_snapshot(**{"balance": text, "available-balance": text})

    assert snapshot.balance_cents == snapshot.available_cents == cents
    assert snapshot.as_of_date == datetime.date(2026, 12, 10)
    assert snapshot.problems == ()


@pytest.mark.parametrize(
    "balance", ["1.234", "1,234.00", "$5", "", "1e3", 5, 5.25, None, ..., "-"]
)
def test_a_balance_that_is_not_exact_is_refused_never_rounded(balance: object) -> None:
    """Check: the holdings are still read."""
    snapshot = read_snapshot(balance=balance, holdings=[replies.holding()])

    assert snapshot.balance_cents is None
    assert codes(snapshot) == ["balance_unreadable"]
    assert len(snapshot.holdings) == 1


@pytest.mark.parametrize("available", [..., None, ""])
def test_the_available_balance_may_be_left_out(available: object) -> None:
    """Check: not given is not a problem."""
    snapshot = read_snapshot(**{"available-balance": available})
    assert (snapshot.balance_cents, snapshot.available_cents) == (10000, None)
    assert snapshot.problems == ()


def test_an_available_balance_of_wrong_shape_refuses_the_balance() -> None:
    """Check: a reply of the wrong shape is refused, never guessed at."""
    snapshot = read_snapshot(**{"available-balance": "1.234"})
    assert snapshot.balance_cents is None
    assert codes(snapshot) == ["balance_unreadable"]


@pytest.mark.parametrize(
    "moment", [..., 0, None, "1765368000", True, seconds(2026, 12, 18)]
)
def test_a_balance_needs_a_believable_date(moment: object) -> None:
    """Check: no date, 0, or two days ahead; holdings need the date too."""
    snapshot = read_snapshot(
        **{"balance-date": moment, "holdings": [replies.holding()]}
    )
    assert snapshot.balance_cents is None
    assert snapshot.holdings is None
    assert codes(snapshot) == ["balance_unreadable", "holdings_unreadable"]


def test_a_balance_dated_tomorrow_in_utc_is_fine() -> None:
    """Check: the bank's clock can already be on the next day."""
    snapshot = read_snapshot(**{"balance-date": seconds(2026, 12, 17, 1)})
    assert snapshot.as_of_date == datetime.date(2026, 12, 17)
    assert snapshot.balance_cents == 10000


def test_a_holding_is_read_in_exact_whole_numbers() -> None:
    """Check: shares to a hundred-millionth, amounts in cents."""
    holdings = [
        replies.holding(shares="10.12345678", cost_basis="1234.5"),
        replies.holding(symbol="", description="MONEY FUND", cost_basis=...),
        replies.holding(shares="-2.5", market_value="-10.00", symbol=None),
    ]
    first, second, third = read_snapshot(holdings=holdings).holdings

    assert first == snapshots.HoldingReading(
        "AAA1", "INVENTED INDEX FUND", 1_012_345_678, 10_588_480, 123_450, "USD"
    )
    assert (second.symbol, second.description) == ("", "MONEY FUND")
    assert second.shares_hundred_millionths == 55_000_000_000
    assert second.cost_basis_cents is None
    assert (third.symbol, third.market_value_cents) == ("", -1000)


@pytest.mark.parametrize(
    "changes",
    [
        {"shares": "1.123456789"},
        {"shares": 5},
        {"market_value": "1.005"},
        {"market_value": ...},
        {"cost_basis": "about 5"},
        {"currency": ""},
        {"currency": ...},
        {"symbol": 5},
        {"symbol": "", "description": " "},
    ],
)
def test_one_bad_holding_refuses_the_list_but_keeps_the_balance(changes: dict) -> None:
    """Check: a list with a share missing would look like a sale."""
    holdings = [replies.holding(), replies.holding(**changes)]
    snapshot = read_snapshot(holdings=holdings)

    assert snapshot.holdings is None
    assert codes(snapshot) == ["holdings_unreadable"]
    assert snapshot.problems[0].detail.startswith("holding 2: ")
    assert snapshot.balance_cents == 10000


def test_no_holdings_list_is_not_the_same_as_an_empty_one() -> None:
    """Check: None means "not sent", [] means "holds nothing"."""
    assert read_snapshot(holdings=...).holdings is None
    assert read_snapshot(holdings=[]).holdings == []
    assert codes(read_snapshot(holdings={})) == ["holdings_unreadable"]


def test_a_bad_transaction_keeps_the_balance() -> None:
    """Check: the rows are refused, the snapshot is not."""
    bad = replies.transaction("t-1", "1.234", POSTED)
    part = read_one([bad])
    assert part.refused
    assert part.snapshot.balance_cents == 10000


def test_an_account_that_cannot_be_trusted_has_no_snapshot() -> None:
    """Check: a bad currency, or an ID used twice."""
    assert read_one([], currency="usd").snapshot is None
    twice = replies.account("acc-1", "Card", "con-1", "USD", [])
    read = simplefin_reply.read_reply(replies.reply([twice, twice], []), TODAY)
    assert read.accounts["acc-1"].snapshot is None


def test_snapshot_problems_hold_no_value_from_the_reply() -> None:
    """Check: a problem names the field only."""
    snapshot = read_snapshot(
        balance="98765.4321", holdings=[replies.holding(shares="SECRET")]
    )
    text = " ".join(problem.detail for problem in snapshot.problems)
    assert "98765" not in text
    assert "SECRET" not in text
    assert "INVENTED" not in text
