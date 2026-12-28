"""Tests for finance/sync/enable_banking_reply.py. Every reply is invented."""

import datetime

import enable_banking_replies as replies
import pytest
from conftest import sparkasse_row

from finance.parsers import sparkasse
from finance.sync import enable_banking_reply as reader
from finance.sync import snapshots
from finance.sync.enable_banking_reply import MissingReferenceError, ReplyError
from finance.sync_rows import SyncedRow

PRIVATE_TEXTS = (replies.HOLDER_NAME, replies.INVENTED_IBAN, replies.SERVICE_WORDS)


def assert_says_nothing_private(error: Exception, *extra: str) -> None:
    """Helper: a refusal holds no value from the reply and no earlier error."""
    assert error.__context__ is None
    for text in (*PRIVATE_TEXTS, *extra):
        assert text not in str(error)


# --- any reply ------------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "INVENTED HOLDER NAME", "[]", "null", "7"])
def test_a_reply_that_is_not_an_object_is_refused(text: str) -> None:
    """Check: each reader refuses it, and never quotes it."""
    for read in (reader.read_banks, reader.read_login_address, reader.read_session):
        with pytest.raises(ReplyError) as caught:
            read(text)
        assert_says_nothing_private(caught.value)


# --- banks ----------------------------------------------------------------------


def test_banks_come_back_by_name() -> None:
    """Check: name, country and the bank's own time limit."""
    text = replies.bank_list(
        replies.bank(name="Zweite Bank"), replies.bank(name="Erste Bank")
    )
    banks = reader.read_banks(text)
    assert [bank.name for bank in banks] == ["Erste Bank", "Zweite Bank"]
    assert banks[0].country == "DE"
    assert banks[0].longest_consent_seconds == replies.LONG_CONSENT_SECONDS


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ...},
        {"name": "  "},
        {"country": "Germany"},
        {"maximum_consent_validity": ...},
        {"maximum_consent_validity": "15552000"},
        {"maximum_consent_validity": True},
        {"maximum_consent_validity": 0},
        {"maximum_consent_validity": 1.5},
    ],
)
def test_a_bank_of_the_wrong_shape_is_refused(changes: dict) -> None:
    """Check: the position is named, not the value."""
    text = replies.bank_list(replies.bank(), replies.bank(**changes))
    with pytest.raises(ReplyError, match="bank 2"):
        reader.read_banks(text)


# --- the login address ----------------------------------------------------------


def test_the_login_address_is_returned() -> None:
    """Check: an https address comes back unchanged."""
    text = replies.login_reply()
    assert reader.read_login_address(text) == replies.INVENTED_LOGIN_ADDRESS


@pytest.mark.parametrize(
    "url",
    [None, 5, "", "http://bank.invalid/x", "javascript:alert(1)", "https://", "//[x"],
)
def test_only_a_secure_login_address_is_accepted(url: object) -> None:
    """Check: https with a host, and nothing else."""
    with pytest.raises(ReplyError, match="no secure login address") as caught:
        reader.read_login_address(replies.login_reply(url))
    assert_says_nothing_private(caught.value)


# --- the finished login ---------------------------------------------------------


def test_a_session_gives_the_bank_the_end_and_the_accounts() -> None:
    """Check: what is kept, and that no name, number or session ID is."""
    session = reader.read_session(replies.session_reply())

    assert (session.bank_name, session.country) == (replies.BANK_NAME, "DE")
    assert session.valid_until == datetime.datetime(2027, 6, 10, 9, tzinfo=datetime.UTC)
    [account] = session.accounts
    assert account.service_account_id == replies.ACCOUNT_HASH
    assert account.request_id == replies.ACCOUNT_UID
    assert (account.label, account.currency, account.kind) == (
        "Girokonto",
        "EUR",
        "CACC",
    )
    for text in (*PRIVATE_TEXTS, "INVENTED-SESSION-ID"):
        assert text not in repr(session)


@pytest.mark.parametrize(
    ("changes", "label"),
    [
        ({"product": " Girokonto Plus "}, "Girokonto Plus"),
        ({"product": None, "details": "Haushaltskonto"}, "Haushaltskonto"),
        ({"product": None, "details": None}, "Account 1"),
        # A product text that holds an account number is passed over.
        ({"product": "Konto 1234 5678 90"}, "Account 1"),
        ({"product": replies.INVENTED_IBAN + "12345"}, "Account 1"),
        ({"product": "Konto 24"}, "Konto 24"),
    ],
)
def test_an_account_is_named_by_its_product(changes: dict, label: str) -> None:
    """Check: product, else details, else its position; never a number."""
    session = reader.read_session(replies.session_reply(replies.account(**changes)))
    assert session.accounts[0].label == label


def test_a_session_without_accounts_is_read_as_empty() -> None:
    """Check: the setup step decides what to say about it."""
    assert reader.read_session(replies.session_reply(accounts=[])).accounts == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"identification_hash": ...},
        {"identification_hash": " "},
        {"uid": None},
        {"currency": "euro"},
        {"currency": ...},
        {"cash_account_type": "CHECKING"},
        {"cash_account_type": ["CACC"]},
    ],
)
def test_an_account_of_the_wrong_shape_refuses_the_login(changes: dict) -> None:
    """Check: the position is named, not the value."""
    text = replies.session_reply(
        replies.account(), replies.account(**{"identification_hash": "h-2", **changes})
    )
    with pytest.raises(ReplyError, match="account 2") as caught:
        reader.read_session(text)
    assert_says_nothing_private(caught.value)


def test_the_same_account_twice_is_refused() -> None:
    """Check: two entries with one lasting ID cannot both be right."""
    text = replies.session_reply(replies.account(), replies.account(uid="other"))
    with pytest.raises(ReplyError, match="twice"):
        reader.read_session(text)


@pytest.mark.parametrize(
    "valid_until", [None, "", "soon", "2027-06-10", "2027-06-10T09:00:00", 5]
)
def test_an_end_date_without_a_time_zone_is_refused(valid_until: object) -> None:
    """Check: the end is never guessed."""
    with pytest.raises(ReplyError, match="until when"):
        reader.read_session(replies.session_reply(valid_until=valid_until))


@pytest.mark.parametrize(
    "changes",
    [
        {"aspsp": None},
        {"aspsp": {"name": "", "country": "DE"}},
        {"aspsp": {"name": "Bank", "country": "Germany"}},
        {"access": ...},
        {"accounts": ...},
        {"accounts": [["a"]]},
    ],
)
def test_a_session_of_the_wrong_shape_is_refused(changes: dict) -> None:
    """Check: the bank, the end and the account list must all be there."""
    with pytest.raises(ReplyError):
        reader.read_session(replies.session_reply(**changes))


# --- balances -------------------------------------------------------------------

TODAY = datetime.date(2026, 12, 18)


def read_balance(*balances: dict) -> snapshots.AccountSnapshot:
    """Helper: read an invented euro account's balances, fetched today."""
    return reader.read_balances(replies.balances_reply(*balances), "EUR", TODAY)


@pytest.mark.parametrize(
    ("kinds", "booked", "available"),
    [
        (["CLBD"], 100, None),
        (["ITBD"], 100, None),
        (["ITBD", "CLBD"], 200, None),
        (["CLBD", "ITAV"], 100, 200),
        (["CLBD", "CLAV"], 100, 200),
        (["CLBD", "CLAV", "ITAV"], 100, 300),
        (["CLBD", "XPCD", "VALU"], 100, None),
    ],
)
def test_the_booked_balance_is_chosen(
    kinds: list[str], booked: int, available: int | None
) -> None:
    """Check: CLBD before ITBD, ITAV before CLAV, other kinds ignored."""
    amounts = ["1.00", "2.00", "3.00"]
    sent = [
        replies.balance(kind, amount)
        for kind, amount in zip(kinds, amounts, strict=False)
    ]
    snapshot = read_balance(*sent)
    assert (snapshot.balance_cents, snapshot.available_cents) == (booked, available)
    assert snapshot.problems == ()
    assert snapshot.holdings is None


@pytest.mark.parametrize("kinds", [[], ["ITAV"], ["CLAV", "XPCD"]])
def test_no_other_balance_stands_in_for_a_booked_one(kinds: list[str]) -> None:
    """Check: nothing is saved and the page is told why."""
    snapshot = read_balance(*[replies.balance(kind) for kind in kinds])
    assert snapshot.balance_cents is None
    assert snapshot.as_of_date is None
    [problem] = snapshot.problems
    assert problem.code == snapshots.BALANCE_UNREADABLE
    assert problem.detail == "no booked balance was sent"


@pytest.mark.parametrize(
    ("changes", "day"),
    [
        ({"reference_date": "2026-12-16"}, datetime.date(2026, 12, 16)),
        # 23:30 in New York is already the next day in UTC.
        (
            {
                "reference_date": None,
                "last_change_date_time": "2026-12-15T23:30:00-05:00",
            },
            datetime.date(2026, 12, 16),
        ),
        ({"reference_date": None}, TODAY),
        ({"reference_date": "2026-12-19"}, datetime.date(2026, 12, 19)),
    ],
)
def test_a_balance_gets_the_best_date_there_is(
    changes: dict, day: datetime.date
) -> None:
    """Check: its own date, else its last change, else the day it was fetched."""
    assert read_balance(replies.balance(**changes)).as_of_date == day


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"currency": "USD"}, "not in the account's currency"),
        ({"currency": "XXX"}, "not in the account's currency"),
        ({"currency": None}, "not in the account's currency"),
        ({"amount": 1234.56}, "not a plain number in text"),
        ({"amount": "1,234.56"}, "not a plain number in text"),
        ({"amount": "1.234"}, "more than 2 decimals"),
        ({"balance_amount": None}, "has no amount"),
        ({"reference_date": "18.12.2026"}, "not a date"),
        ({"reference_date": "20261218"}, "not a date"),
        ({"reference_date": "2026-12-20"}, "in the future"),
        ({"reference_date": None, "last_change_date_time": "noon"}, "not a time"),
    ],
)
def test_an_unreadable_balance_is_a_problem_not_a_guess(
    changes: dict, words: str
) -> None:
    """Check: no amount is kept, and the reason names no value."""
    snapshot = read_balance(replies.balance(**changes))
    assert snapshot.balance_cents is None
    [problem] = snapshot.problems
    assert words in problem.detail


@pytest.mark.parametrize(
    ("text", "cents"),
    [("0.07", 7), ("-84.5", -8450), ("1234567.89", 123456789), ("0", 0)],
)
def test_balance_texts_are_exact_to_the_cent(text: str, cents: int) -> None:
    """Check: no rounding, and the bank's own sign is kept."""
    assert read_balance(replies.balance(amount=text)).balance_cents == cents


def test_two_balances_of_one_kind() -> None:
    """Check: the newest day counts; two amounts for one day are refused."""
    older = replies.balance(amount="1.00", reference_date="2026-12-15")
    newer = replies.balance(amount="2.00", reference_date="2026-12-16")
    assert read_balance(older, newer).balance_cents == 200
    assert read_balance(newer, newer).balance_cents == 200

    other = replies.balance(amount="3.00", reference_date="2026-12-16")
    [problem] = read_balance(newer, other).problems
    assert "two different balances" in problem.detail


@pytest.mark.parametrize("text", ["", "{}", '{"balances": [1]}'])
def test_a_balance_reply_of_the_wrong_shape_is_a_problem(text: str) -> None:
    """Check: the rows of the account can still be read."""
    snapshot = reader.read_balances(text, "EUR", TODAY)
    assert [problem.code for problem in snapshot.problems] == ["balance_unreadable"]


# --- transactions ---------------------------------------------------------------

LONG_AGO = datetime.date(2026, 1, 1)


def read(*entries: object, first_date: datetime.date = LONG_AGO) -> list[SyncedRow]:
    """Helper: read invented entries of a euro account."""
    return reader.read_rows(list(entries), "EUR", first_date, TODAY)


def test_a_page_gives_its_entries_and_the_next_marker() -> None:
    """Check: a marker on an empty page still counts; empty text does not."""
    page = reader.read_transaction_page(replies.page(replies.entry(), marker="next"))
    assert (len(page.entries), page.continuation_key) == (1, "next")
    empty = reader.read_transaction_page(replies.page(marker="next"))
    assert (empty.entries, empty.continuation_key) == ((), "next")
    assert (
        reader.read_transaction_page(replies.page(marker="")).continuation_key is None
    )


@pytest.mark.parametrize("text", ["[]", '{"transactions": null}'])
def test_a_page_of_the_wrong_shape_is_refused(text: str) -> None:
    """Check: no list, no page; and a marker must be text."""
    with pytest.raises(ReplyError):
        reader.read_transaction_page(text)
    with pytest.raises(ReplyError, match="marker"):
        reader.read_transaction_page(replies.page(marker=7))


def test_a_booked_row_is_read_whole() -> None:
    """Check: every field, with money out negative."""
    [row] = read(replies.entry())
    assert row == SyncedRow(
        transaction_id="ref-1",
        txn_date=datetime.date(2026, 12, 10),
        amount_cents=-1234,
        currency="EUR",
        description="INVENTED SHOP / Invented note",
        is_posted=True,
        bank_category="KARTENZAHLUNG",
        booked_on=datetime.date(2026, 12, 10),
    )
    assert "changes-every-time" not in repr(row)


def test_money_in_is_positive_and_names_who_paid() -> None:
    """Check: CRDT takes the payer, not the holder."""
    [row] = read(replies.entry(direction="CRDT", payee="INVENTED EMPLOYER"))
    assert row.amount_cents == 1234
    assert row.description.startswith("INVENTED EMPLOYER / ")
    assert replies.HOLDER_NAME not in row.description


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"direction": "OUT"}, "went out or came in"),
        ({"direction": None}, "went out or came in"),
        ({"direction": ["DBIT"]}, "went out or came in"),
        ({"amount": "-12.34"}, "its own minus sign"),
        ({"amount": "-0.00"}, "its own minus sign"),
        ({"amount": "12.345"}, "more than two decimals"),
        ({"amount": "+12.34"}, "not a plain number"),
        ({"amount": "12,34"}, "not a plain number"),
        ({"amount": 12.34}, "not a plain number"),
        ({"transaction_amount": None}, "has no amount"),
        ({"currency": "USD"}, "not in the account's currency"),
        ({"status": "DONE"}, "status the app does not know"),
        ({"status": None}, "status the app does not know"),
        ({"booking_date": "10.12.2026"}, "booking date is not a date"),
        ({"booking_date": None}, "has no date"),
        ({"note": "text"}, "note that is not a list"),
        ({"note": (1,)}, "note that is not a list"),
        ({"creditor": "INVENTED HOLDER NAME"}, "creditor that is not an object"),
        ({"creditor": {"name": 5}}, "creditor that is not text"),
        (
            {"payee": None, "note": None, "bank_transaction_code": None},
            "has no text at all",
        ),
    ],
)
def test_one_bad_row_refuses_the_account(changes: dict, words: str) -> None:
    """Check: the position is named, never a value from the row."""
    with pytest.raises(ReplyError, match=words) as caught:
        read(replies.entry("ref-0"), replies.entry(**changes))
    assert "transaction 2 " in str(caught.value)
    assert_says_nothing_private(caught.value, "INVENTED SHOP", "12.34", "12.345")


def test_an_entry_that_is_not_an_object_is_refused() -> None:
    """Check: a wrong shape never crashes the reader."""
    with pytest.raises(ReplyError, match="transaction 1 is not an object"):
        read("row")


@pytest.mark.parametrize(
    ("amount", "cents"), [("0.01", -1), ("7", -700), ("1234.5", -123450)]
)
def test_row_amounts_are_exact(amount: str, cents: int) -> None:
    """Check: odd cents and missing decimals."""
    assert read(replies.entry(amount=amount))[0].amount_cents == cents


def test_a_zero_row_is_left_out_even_without_reference_or_date() -> None:
    """Check: no money moved, so nothing could ever count twice."""
    zero = replies.entry(None, amount="0.00", booking_date=None, note=None)
    assert [row.transaction_id for row in read(zero, replies.entry())] == ["ref-1"]


@pytest.mark.parametrize("status", ["PDNG", "HOLD", "SCHD", "OTHR"])
def test_unfinished_rows_are_only_counted(status: str) -> None:
    """Check: a stand-in with no real value, and no reference is needed."""
    unfinished = replies.entry(None, amount="x", booking_date=None, status=status)
    booked, pending = read(unfinished, replies.entry())
    assert booked.is_posted
    assert (pending.is_posted, pending.amount_cents) == (False, 0)
    assert pending.description == "pending"


@pytest.mark.parametrize("status", ["CNCL", "RJCT"])
def test_cancelled_and_rejected_rows_are_dropped(status: str) -> None:
    """Check: they are not even counted as pending."""
    assert read(replies.entry(status=status)) == []


@pytest.mark.parametrize("reference", [None, "", "  ", 5])
def test_a_booked_row_without_a_reference_has_its_own_error(reference: object) -> None:
    """Check: so that the warning can say exactly why."""
    with pytest.raises(MissingReferenceError, match="no lasting reference") as caught:
        read(replies.entry("ref-0"), replies.entry(reference))
    assert_says_nothing_private(caught.value, "INVENTED SHOP")


def test_the_same_row_twice_is_kept_once() -> None:
    """Check: two pages may overlap; the changing ID does not matter."""
    again = replies.entry(transaction_id="another-changing-id")
    assert len(read(replies.entry(), again)) == 1


def test_one_reference_on_two_different_rows_is_refused() -> None:
    """Check: the app does not choose between them."""
    with pytest.raises(ReplyError, match="reference of a different row"):
        read(replies.entry(), replies.entry(amount="99.00"))


# The note of a card payment starts with the purchase time.
CARD_NOTE = ("2026-12-08T14:32 Debitk.1 2027-12",)


@pytest.mark.parametrize(
    ("changes", "day"),
    [
        # 1. The purchase time in the note.
        ({"note": CARD_NOTE}, 8),
        ({"note": CARD_NOTE, "transaction_date": "2026-12-09"}, 8),
        # 2. The booking date, when the note has no time to believe.
        ({}, 10),
        ({"transaction_date": "2026-12-09"}, 10),
        ({"note": ("2026-13-45T10:00 x",)}, 10),
        ({"note": ("bought 2026-12-08T14:32",)}, 10),
        ({"note": ("2026-12-10T23:59 x",)}, 10),
    ],
)
def test_a_row_is_dated_like_her_csv(changes: dict, day: int) -> None:
    """Check: each date rule, and a purchase time that cannot be believed."""
    [row] = read(replies.entry(**changes))
    assert row.txn_date == datetime.date(2026, 12, day)


# The same invented row as the CSV writes it and as Enable Banking sends it:
# the CSV's kind of payment, the service's kind, the note, and the day to expect.
# "SOME OTHER CARD WORD" stands for a word the CSV does not use.
TWIN_ROWS = [
    (
        "DIG. KARTE (APPLE PAY)",
        "DIG. KARTE (APPLE PAY)",
        "2026-12-02T14:32 Debitk.1 2027-12",
        2,
    ),
    # The two sides agree even where the note cannot be believed.
    ("SOME OTHER WORD", "SOME OTHER WORD", "2026-12-11T10:00 x", 10),
    ("KARTENZAHLUNG", "KARTENZAHLUNG", "2026-12-11T10:00 x", 11),
    ("KARTENZAHLUNG", "KARTENZAHLUNG", "2026-12-02T14:32 Debitk.1 2027-12", 2),
    ("KARTENZAHLUNG", "SOME OTHER CARD WORD", "2026-12-02T14:32 Debitk.1 2027-12", 2),
    ("DIGITALE KARTE (APPLE PAY)", None, "2026-12-02T14:32 Debitk.1 2027-12", 2),
    ("FOLGELASTSCHRIFT", "FOLGELASTSCHRIFT", "Invented policy 7", 10),
    ("FOLGELASTSCHRIFT", "SOME OTHER WORD", "Invented policy 7", 10),
]


@pytest.mark.parametrize(("csv_kind", "service_kind", "note", "day"), TWIN_ROWS)
def test_the_csv_and_the_sync_give_a_row_the_same_day(
    csv_kind: str, service_kind: str | None, note: str, day: int
) -> None:
    """Check: booked 8 days after the purchase, whatever the service calls it.

    Two days more than 5 apart would hide the pair from the duplicate check.
    """
    cells = sparkasse_row(
        Buchungstag="10.12.26", Buchungstext=csv_kind, Verwendungszweck=note
    )
    from_csv = sparkasse.parse_checking_row(cells, row_number=2)
    code = None if service_kind is None else {"description": service_kind}
    [from_sync] = read(replies.entry(note=(note,), bank_transaction_code=code))

    assert from_csv.txn_date == from_sync.txn_date == datetime.date(2026, 12, day)


def test_the_purchase_time_may_lie_31_days_before_booking() -> None:
    """Check: the edge of the rule."""
    [row] = read(replies.entry(note=("2026-11-09T10:00 x",)))
    assert row.txn_date == datetime.date(2026, 11, 9)


@pytest.mark.parametrize(
    ("kind", "month", "day"),
    [
        ("DIG. KARTE (APPLE PAY)", 11, 8),
        ("SOME OTHER WORD", 12, 10),
    ],
)
def test_32_days_are_believed_for_a_known_card_payment_only(
    kind: str, month: int, day: int
) -> None:
    """Check: the same rule as the CSV's, at its edge."""
    entry = replies.entry(
        note=("2026-11-08T10:00 x",), bank_transaction_code={"description": kind}
    )
    [row] = read(entry)
    assert row.txn_date == datetime.date(2026, month, day)
    assert reader.days_to_booking(entry) == 32


def test_a_row_without_a_booking_date_uses_its_transaction_date() -> None:
    """Check: the note alone is then not believed."""
    [row] = read(
        replies.entry(booking_date=None, transaction_date="2026-12-09", note=CARD_NOTE)
    )
    assert row.txn_date == datetime.date(2026, 12, 9)


def test_rows_the_bank_files_before_the_first_day_are_left_out() -> None:
    """Check: but a purchase before it that was booked since is kept."""
    first_day = datetime.date(2026, 12, 9)
    kept = read(
        replies.entry("old", booking_date="2026-12-08"),
        replies.entry("old, no reference needed", booking_date="2026-12-08"),
        replies.entry("late", note=CARD_NOTE),
        first_date=first_day,
    )
    assert [(row.transaction_id, row.txn_date.day) for row in kept] == [("late", 8)]


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"payee": "  SHOP  ", "note": ("a", " b  c ")}, "SHOP / a b c"),
        ({"payee": None}, "Invented note"),
        ({"note": None}, "INVENTED SHOP"),
        ({"note": []}, "INVENTED SHOP"),
        (
            {
                "payee": "PayPal Europe",
                "note": (
                    "1234 Ihr Einkauf bei",
                    "Quokka",
                ),
            },
            "Quokka / PayPal Europe / 1234 Ihr Einkauf bei Quokka",
        ),
        ({"payee": None, "note": None}, "KARTENZAHLUNG"),
    ],
)
def test_a_row_is_described_like_her_csv(changes: dict, text: str) -> None:
    """Check: shop / payee / note, else the bank's kind of payment."""
    [row] = read(replies.entry(**changes))
    assert row.description == text


@pytest.mark.parametrize("kind", ["SOME OTHER CARD WORD", "LASTSCHRIFT", None])
def test_a_time_in_the_note_dates_every_kind_of_payment(kind: str | None) -> None:
    """Check: the kind only decides the sample check's group, never the date."""
    code = None if kind is None else {"description": kind}
    entry = replies.entry(note=CARD_NOTE, bank_transaction_code=code)
    [row] = read(entry)
    assert row.txn_date == datetime.date(2026, 12, 8)
    expected = reader.PAYMENT_GROUP_OTHER if kind else reader.PAYMENT_GROUP_UNKNOWN
    assert reader.payment_group(entry) == expected


def test_what_the_sample_check_counts_about_dates() -> None:
    """Check: a timed note, and two days that differ, are noticed."""
    plain = replies.entry()
    timed = replies.entry(note=CARD_NOTE)
    assert reader.payment_group(timed) == reader.PAYMENT_GROUP_CARD
    assert (reader.has_timed_note(timed), reader.has_timed_note(plain)) == (True, False)

    late = replies.entry(note=("2026-12-11T10:00 x",))
    unreal = replies.entry(note=("2026-13-45T10:00 x",))
    unbooked = replies.entry(
        note=CARD_NOTE, booking_date=None, transaction_date="2026-12-09"
    )
    waits = [reader.days_to_booking(e) for e in (timed, late, plain, unreal, unbooked)]
    assert waits == [2, 1, None, None, None]

    same_day = replies.entry(transaction_date=plain["booking_date"])
    other_day = replies.entry(transaction_date="2026-12-01")
    found = [reader.has_two_days(entry) for entry in (plain, same_day, other_day)]
    assert found == [False, False, True]


@pytest.mark.parametrize("changes", [{"currency": "USD"}, {"amount": "1.234"}])
def test_an_unreadable_available_balance_keeps_the_booked_one(changes: dict) -> None:
    """Check: that day's balance would otherwise be lost for good."""
    available = replies.balance("ITAV", **changes)
    snapshot = read_balance(replies.balance("CLBD", "500.07"), available)
    assert (snapshot.balance_cents, snapshot.available_cents) == (50007, None)
    assert snapshot.problems == ()
