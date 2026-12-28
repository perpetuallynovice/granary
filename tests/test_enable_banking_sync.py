"""Whole syncs of an Enable Banking account, from the reply to the totals.

These tests go through the real reader, runner, sign check and duplicate check.
Only the network is pretended, and every amount and name is invented.
"""

import datetime
import sqlite3
from collections.abc import Callable
from pathlib import Path

import enable_banking_replies as replies
import pytest
from conftest import sparkasse_checking_file, sparkasse_row

from finance import records, uploads
from finance.sync import consents, links, problems, runner
from finance.sync.consents import ConsentAccount

NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=datetime.UTC)
BALANCE = replies.balances_reply(replies.balance(amount="500.07"))

Sync = Callable[..., runner.AccountSyncResult]


@pytest.fixture
def account(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> int:
    """An invented checking account, covered by a permission and linked."""
    replies.save_invented_key(monkeypatch, tmp_path)
    account_id = records.add_account(
        connection, "L Town Giro", "Test Bank", "p2", "EUR", "sparkasse_checking"
    )
    consents.save_consent(
        connection,
        replies.BANK_NAME,
        "DE",
        NOW + datetime.timedelta(days=100),
        [ConsentAccount(replies.ACCOUNT_HASH, "uid-1", "Girokonto", "EUR", "CACC")],
        NOW,
    )
    links.link_account(
        connection, account_id, "enable_banking", replies.ACCOUNT_HASH, NOW, "EUR"
    )
    return account_id


@pytest.fixture
def sync(
    connection: sqlite3.Connection, account: int, monkeypatch: pytest.MonkeyPatch
) -> Sync:
    """Return a helper that syncs once against the given transactions."""

    def run(
        *entries: dict,
        rows: object = None,
        now: datetime.datetime = NOW,
        started_by: str = "button",
        balance: object = BALANCE,
    ) -> runner.AccountSyncResult:
        fake = replies.FakeBank(
            {"/balances": balance, "/transactions": rows or replies.page(*entries)}
        )
        replies.use_bank(monkeypatch, fake)
        report = runner.run_sync(connection, started_by, now=now)
        [result] = [r for r in report.results if r.account_id == account]
        return result

    return run


# Three purchases: day of December, cents as each side writes them, the shop.
PURCHASES = [
    (4, "-12,34", "12.34", "Quokka Cafe"),
    (5, "-5,01", "5.01", "Invented Books"),
    (7, "-99,99", "99.99", "Example Mobile GmbH"),
]


def load_csv(connection: sqlite3.Connection, account: int, count: int = 3) -> None:
    """Helper: upload the first purchases as a Sparkasse file."""
    rows = [
        sparkasse_row(
            Buchungstag=f"{day:02d}.12.26",
            Betrag=german,
            Verwendungszweck="Invented note",
            **{"Beguenstigter/Zahlungspflichtiger": shop},
        )
        for day, german, _, shop in PURCHASES[:count]
    ]
    uploads.load_upload(
        connection, account, "invented.csv", sparkasse_checking_file(rows)
    )


def same_purchases(direction: str = "DBIT") -> list[dict]:
    """Helper: the three purchases as the bank sends them to the app."""
    return [
        replies.entry(f"ref-{day}", amount, direction, f"2026-12-{day:02d}", shop)
        for day, _, amount, shop in PURCHASES
    ]


def total(connection: sqlite3.Connection) -> int:
    """Helper: the sum of everything the app counts."""
    return connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM v_effective_transactions"
    ).fetchone()[0]


def newest_balance(connection: sqlite3.Connection) -> tuple:
    """Helper: the newest saved balance: cents, day, proven."""
    row = connection.execute(
        "SELECT balance_cents, as_of_date, signs_proven FROM balance_snapshots"
        " ORDER BY snapshot_id DESC LIMIT 1"
    ).fetchone()
    return tuple(row)


CSV_TOTAL = -(1234 + 501 + 9999)


def test_csv_then_sync_counts_each_purchase_once(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: a new purchase is added, once."""
    load_csv(connection, account)
    new = replies.entry("ref-new", "20.00", booking_date="2026-12-15")

    result = sync(*same_purchases(), new)

    assert (result.outcome, result.reason) == ("done", None)
    assert total(connection) == CSV_TOTAL - 2000
    assert newest_balance(connection) == (50007, "2026-12-17", 1)

    again = sync(*same_purchases(), new)
    assert again.load_result.rows_added == 0
    assert total(connection) == CSV_TOTAL - 2000


def test_sync_then_csv_counts_each_purchase_once(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: the other way round."""
    load_csv(connection, account)
    late = replies.entry("ref-late", "20.00", booking_date="2026-12-15")
    sync(*same_purchases(), late)

    late_csv = sparkasse_row(
        Buchungstag="15.12.26",
        Betrag="-20,00",
        **{"Beguenstigter/Zahlungspflichtiger": "INVENTED SHOP"},
    )
    uploads.load_upload(
        connection, account, "later.csv", sparkasse_checking_file([late_csv])
    )
    assert total(connection) == CSV_TOTAL - 2000


@pytest.mark.parametrize("kind", ["KARTENZAHLUNG", "SOME OTHER CARD WORD"])
def test_a_card_purchase_booked_days_later_is_still_one_purchase(
    connection: sqlite3.Connection, account: int, sync: Sync, kind: str
) -> None:
    """Check: dated by the time in the note, whatever the service calls it."""
    load_csv(connection, account)
    note = "2026-12-06T14:32 Debitk.1 2027-12"
    card_csv = sparkasse_row(
        Buchungstag="14.12.26",
        Buchungstext="KARTENZAHLUNG",
        Betrag="-7,77",
        Verwendungszweck=note,
        **{"Beguenstigter/Zahlungspflichtiger": "Quokka Cafe"},
    )
    uploads.load_upload(
        connection, account, "card.csv", sparkasse_checking_file([card_csv])
    )
    card = replies.entry(
        "ref-card",
        "7.77",
        booking_date="2026-12-14",
        payee="Quokka Cafe",
        note=(note,),
        bank_transaction_code={"description": kind},
    )
    sync(*same_purchases(), card)
    assert total(connection) == CSV_TOTAL - 777


@pytest.mark.parametrize("csv_rows", [0, 2])
def test_rows_wait_until_three_signs_match(
    connection: sqlite3.Connection, account: int, sync: Sync, csv_rows: int
) -> None:
    """Check: the balance is saved as not proven."""
    if csv_rows:
        load_csv(connection, account, csv_rows)
    before = total(connection)

    result = sync(*same_purchases())

    assert (result.outcome, result.reason) == ("stopped", "sign_unchecked")
    assert total(connection) == before
    assert newest_balance(connection) == (50007, "2026-12-17", 0)


def test_wrong_signs_store_nothing_at_all(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: no rows and no balance."""
    load_csv(connection, account)
    result = sync(*same_purchases("CRDT"))
    assert (result.outcome, result.reason) == ("stopped", "sign_mismatch")
    assert total(connection) == CSV_TOTAL
    assert (
        connection.execute("SELECT COUNT(*) FROM balance_snapshots").fetchone()[0] == 0
    )


def test_pending_rows_are_counted_but_never_stored(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: pending rows are counted but never stored."""
    load_csv(connection, account)
    pending = replies.entry(None, "42.00", booking_date=None, status="PDNG")
    result = sync(*same_purchases(), pending)
    assert result.load_result.pending_skipped == 1
    stored = connection.execute(
        "SELECT COUNT(*) FROM transactions WHERE amount_cents IN (0, -4200)"
    ).fetchone()[0]
    assert stored == 0


def test_a_rule_made_for_the_csv_also_names_the_synced_row(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: the same shop gets the same category."""
    load_csv(connection, account)
    connection.execute(
        "INSERT INTO rules (pattern, category) VALUES ('Quokka Cafe', 'Eating Out')"
    )
    new = replies.entry(
        "ref-new", "3.50", booking_date="2026-12-15", payee="Quokka Cafe"
    )
    sync(*same_purchases(), new)

    rows = connection.execute(
        "SELECT DISTINCT category FROM v_effective_transactions"
        " WHERE description LIKE 'Quokka Cafe%'"
    ).fetchall()
    assert [row["category"] for row in rows] == ["Eating Out"]


def test_rows_without_a_reference_keep_the_balance_and_the_old_rows(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: rows without a reference keep the balance and the old rows."""
    load_csv(connection, account)
    result = sync(*same_purchases(), replies.entry(None, "20.00"))
    assert (result.outcome, result.reason) == ("stopped", "no_lasting_reference")
    assert total(connection) == CSV_TOTAL
    cents, day, _ = newest_balance(connection)
    assert (cents, day) == (50007, "2026-12-17")


def test_a_failure_here_does_not_touch_simplefin_accounts(
    connection: sqlite3.Connection, account: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check: the other person's accounts are asked as before."""
    import simplefin_replies

    card = records.add_account(
        connection, "K Card", "Test Bank", "p1", "USD", "capital_one_card"
    )
    link_id = links.link_account(connection, card, "simplefin", "acc-1", NOW)
    links.set_sign_status(connection, link_id, links.SIGN_CONFIRMED, NOW)
    from finance import credentials

    credentials.save_secret(
        "simplefin_access_url", simplefin_replies.INVENTED_ACCESS_ADDRESS
    )
    moment = int(NOW.timestamp())
    part = simplefin_replies.account("acc-1", "K Card", "con-1", "USD", [])
    part.update({"balance": "-10.00", "balance-date": moment})
    broken = replies.service_error("ASPSP_ERROR")
    fake = replies.FakeBank(
        {
            "/balances": broken,
            "/transactions": broken,
            "/accounts": simplefin_replies.reply([part], [], ()),
        }
    )
    replies.use_bank(monkeypatch, fake)

    report = runner.run_sync(connection, "button", now=NOW)

    ended = {result.account_id: result for result in report.results}
    assert ended[account].reason == "bank_try_later"
    assert ended[card].reason in (None, "sign_unchecked")
    saved = connection.execute(
        "SELECT account_id, balance_cents FROM balance_snapshots"
    ).fetchall()
    assert [tuple(row) for row in saved] == [(card, -1000)]


def test_a_renewal_keeps_the_link_and_the_sign_check(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: the new request ID is used from then on."""
    load_csv(connection, account)
    sync(*same_purchases())
    consents.save_consent(
        connection,
        replies.BANK_NAME,
        "DE",
        NOW + datetime.timedelta(days=180),
        [ConsentAccount(replies.ACCOUNT_HASH, "uid-new", "Girokonto", "EUR", "CACC")],
        NOW,
    )
    result = sync(*same_purchases())
    assert result.outcome == "done"
    [link] = links.list_links(connection)
    assert link.sign_status == links.SIGN_CONFIRMED


# --- the 6-hour rule ------------------------------------------------------------


def test_automatic_syncs_ask_at_most_four_times_in_24_hours(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: with the app opened every half hour for two days."""
    load_csv(connection, account)
    asked = []
    for half_hours in range(2 * 48):
        moment = NOW + datetime.timedelta(minutes=30 * half_hours)
        kind = "daily" if half_hours % 48 == 37 else "startup"
        result = sync(*same_purchases(), now=moment, started_by=kind)
        if result.outcome == "skipped":
            assert result.reason in ("recently_synced", "bank_asked_recently")
        else:
            asked.append(moment)
    day = datetime.timedelta(hours=24)
    for moment in asked:
        assert sum(1 for other in asked if moment <= other < moment + day) <= 4
    assert len(asked) == 8


def test_the_button_always_asks(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: a person pressing Sync is never turned away."""
    load_csv(connection, account)
    for minute in range(3):
        moment = NOW + datetime.timedelta(minutes=minute)
        assert sync(*same_purchases(), now=moment).outcome == "done"


def test_a_failed_visit_counts_too(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: the bank was asked, whether that worked or not."""
    hour = datetime.timedelta(hours=1)
    sync(rows=replies.service_error("ASPSP_RATE_LIMIT_EXCEEDED", 429))
    early = sync(now=NOW + 5 * hour, started_by="daily")
    assert (early.outcome, early.reason) == ("skipped", "bank_asked_recently")
    # The skip itself must not push the next visit further away.
    later = sync(now=NOW + 6 * hour, started_by="daily")
    assert later.outcome == "stopped"


@pytest.mark.parametrize("kind", ["unreachable", "not_secure"])
def test_a_visit_that_never_arrived_does_not_count(
    connection: sqlite3.Connection, account: int, sync: Sync, kind: str
) -> None:
    """Check: no internet at breakfast does not cost the morning."""
    sync(balance=replies.service_error(None, None, kind))
    soon = NOW + datetime.timedelta(minutes=5)
    assert sync(now=soon, started_by="startup").outcome == "stopped"


@pytest.mark.parametrize("kind", ["unreachable", "not_secure"])
def test_a_connection_that_breaks_after_the_balance_is_a_visit(
    connection: sqlite3.Connection, account: int, sync: Sync, kind: str
) -> None:
    """Check: the bank answered once, so automatic syncs wait."""
    first = sync(rows=replies.service_error(None, None, kind))
    assert (first.outcome, first.reason) == ("stopped", "stopped_part_way")
    assert newest_balance(connection)[0] == 50007
    soon = NOW + datetime.timedelta(hours=2)
    again = sync(now=soon, started_by="startup")
    assert (again.outcome, again.reason) == ("skipped", "bank_asked_recently")


def test_the_status_page_reads_the_result(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: the account's line uses the app's own words."""
    sync(rows=replies.service_error("ASPSP_TIMEOUT"))
    shown = problems.list_problems(connection, daily_job_installed=False, now=NOW)
    assert "could not read this account just now" in shown[0].text


def test_a_purchase_from_before_the_start_that_was_booked_since_is_stored(
    connection: sqlite3.Connection, account: int, sync: Sync
) -> None:
    """Check: the newest CSV day is 7 December, so the sync starts on the 2nd."""
    load_csv(connection, account)
    late = replies.entry(
        "ref-late", "7.77", booking_date="2026-12-09", note=("2026-11-30T14:32 Card",)
    )
    old = replies.entry("ref-old", "8.88", booking_date="2026-12-01")
    sync(*same_purchases(), late, old)
    assert total(connection) == CSV_TOTAL - 777

    stored = connection.execute(
        "SELECT txn_date FROM transactions WHERE amount_cents = -777"
    ).fetchone()
    assert stored["txn_date"] == "2026-11-30"

    # A later CSV that does hold it must not count it again.
    card = sparkasse_row(
        Buchungstag="09.12.26",
        Buchungstext="KARTENZAHLUNG",
        Betrag="-7,77",
        Verwendungszweck="2026-11-30T14:32 Card",
        **{"Beguenstigter/Zahlungspflichtiger": "INVENTED SHOP"},
    )
    uploads.load_upload(
        connection, account, "later.csv", sparkasse_checking_file([card])
    )
    assert total(connection) == CSV_TOTAL - 777
