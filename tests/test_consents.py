"""Tests for finance/sync/consents.py. All banks, IDs and times are invented."""

import datetime
import sqlite3

import pytest

from finance.sync import consents
from finance.sync.consents import ConsentAccount

UTC = datetime.UTC
# Noon, so the local and the UTC calendar day agree on any sensible computer.
NOW = datetime.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
IN_HALF_A_YEAR = NOW + datetime.timedelta(days=180)


def covered(
    lasting_id: str = "hash-1", request_id: str = "uid-1", label: str = "Girokonto"
) -> ConsentAccount:
    """Helper: one invented covered account."""
    return ConsentAccount(lasting_id, request_id, label, "EUR", "CACC")


def save(
    connection: sqlite3.Connection,
    accounts: list[ConsentAccount] | None = None,
    valid_until: datetime.datetime = IN_HALF_A_YEAR,
    bank_name: str = "Invented Sparkasse",
    now: datetime.datetime = NOW,
) -> consents.BankConsent:
    """Helper: save an invented permission."""
    return consents.save_consent(
        connection, bank_name, "DE", valid_until, accounts or [covered()], now
    )


def test_a_permission_is_saved_with_its_accounts(
    connection: sqlite3.Connection,
) -> None:
    """Check: everything comes back as it was given, times in UTC."""
    saved = save(connection, [covered(), covered("hash-2", "uid-2", "Sparkonto")])

    assert consents.list_consents(connection) == [saved]
    assert saved.bank_name == "Invented Sparkasse"
    assert saved.given_at == "2026-12-18T12:00:00+00:00"
    assert saved.valid_until == "2027-06-16T12:00:00+00:00"
    assert saved.withdrawn_at is None
    assert [account.label for account in saved.accounts] == ["Girokonto", "Sparkonto"]


def test_renewing_updates_the_same_permission(connection: sqlite3.Connection) -> None:
    """Check: new request IDs, a later end, and no second row."""
    first = save(connection, [covered(), covered("hash-2", "uid-2")])
    consents.mark_withdrawn(connection, first, NOW)

    later = NOW + datetime.timedelta(days=100)
    renewed = save(
        connection,
        [covered("hash-1", "uid-new")],
        later + datetime.timedelta(days=180),
        now=later,
    )

    assert consents.list_consents(connection) == [renewed]
    assert renewed.consent_id == first.consent_id
    assert renewed.withdrawn_at is None
    # The lasting ID, which a link holds, finds the new request ID.
    _, account = consents.find_for_account(connection, "hash-1")
    assert account.request_id == "uid-new"
    # An account the bank no longer lists is gone from the permission.
    assert consents.find_for_account(connection, "hash-2") is None


def test_a_failed_renewal_changes_nothing(connection: sqlite3.Connection) -> None:
    """Check: one bad account rolls back the end date and the accounts too."""
    first = save(connection)
    bad = ConsentAccount("hash-1", "uid-new", "Girokonto", "EUR", "NOT-A-KIND")

    with pytest.raises(sqlite3.IntegrityError):
        save(connection, [bad], IN_HALF_A_YEAR + datetime.timedelta(days=1))

    assert consents.list_consents(connection) == [first]


def test_the_newest_permission_wins_when_two_cover_an_account(
    connection: sqlite3.Connection,
) -> None:
    """Check: a bank that changed its name does not leave the old entry in charge.

    The old one also covers a second account, which is why it is still there.
    """
    save(connection, [covered(), covered("hash-2", "uid-2")])
    newer = save(
        connection,
        [covered("hash-1", "uid-new")],
        bank_name="Renamed Sparkasse",
        now=NOW + datetime.timedelta(days=1),
    )

    found, account = consents.find_for_account(connection, "hash-1")

    assert found == newer
    assert account.request_id == "uid-new"


def test_a_permission_has_ended_from_its_end_time_or_when_withdrawn(
    connection: sqlite3.Connection,
) -> None:
    """Check: the exact moment counts as ended."""
    saved = save(connection)
    second = datetime.timedelta(seconds=1)
    assert not consents.has_ended(saved, IN_HALF_A_YEAR - second)
    assert consents.has_ended(saved, IN_HALF_A_YEAR)

    consents.mark_withdrawn(connection, saved, NOW)
    [withdrawn] = consents.list_consents(connection)
    assert consents.has_ended(withdrawn, NOW)


def test_the_first_withdrawal_time_is_kept(connection: sqlite3.Connection) -> None:
    """Check: noticing it again does not move the date."""
    saved = save(connection)
    consents.mark_withdrawn(connection, saved, NOW)
    consents.mark_withdrawn(connection, saved, NOW + datetime.timedelta(days=3))
    [again] = consents.list_consents(connection)
    assert again.withdrawn_at == "2026-12-18T12:00:00+00:00"


# --- warnings -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "words"),
    [(15, None), (14, "in 14 days"), (1, "tomorrow"), (0, "today")],
)
def test_the_warning_starts_fourteen_days_before_the_end(
    connection: sqlite3.Connection, days: int, words: str | None
) -> None:
    """Check: 15 days is quiet; 14, 1 and 0 days warn with the bank and date."""
    end = NOW + datetime.timedelta(days=days, hours=1)
    save(connection, valid_until=end)

    warnings = consents.consent_warnings(connection, NOW)

    if words is None:
        assert warnings == []
        return
    [warning] = warnings
    assert warning.text == f"Invented Sparkasse: the permission ends {words}"
    assert warning.short_text == f"Permission ends {words}"


def test_the_warning_is_there_for_at_least_fourteen_full_days(
    connection: sqlite3.Connection,
) -> None:
    """Check: at every hour of the fourteenth day before the end."""
    save(connection)
    moment = IN_HALF_A_YEAR - datetime.timedelta(days=14)
    while moment <= IN_HALF_A_YEAR:
        assert consents.consent_warnings(connection, moment), moment
        moment += datetime.timedelta(hours=1)


def test_an_ended_permission_warns_until_it_is_renewed(
    connection: sqlite3.Connection,
) -> None:
    """Check: the words change once it has ended, and renewing clears them."""
    save(connection, valid_until=NOW)
    [warning] = consents.consent_warnings(connection, NOW)
    assert "ended on 18 Dec 2026" in warning.text

    save(connection, valid_until=IN_HALF_A_YEAR)
    assert consents.consent_warnings(connection, NOW) == []


def test_a_withdrawn_permission_warns(connection: sqlite3.Connection) -> None:
    """Check: the bank stopping it early is said in plain words."""
    saved = save(connection)
    consents.mark_withdrawn(connection, saved, NOW)
    [warning] = consents.consent_warnings(connection, NOW)
    assert "stopped before its end date" in warning.text


def test_the_table_lines_say_until_when(connection: sqlite3.Connection) -> None:
    """Check: running, ended and withdrawn permissions read differently."""
    save(connection, [covered("a")], bank_name="A bank")
    save(connection, [covered("b")], bank_name="B bank", valid_until=NOW)
    withdrawn = save(connection, [covered("c")], bank_name="C bank")
    consents.mark_withdrawn(connection, withdrawn, NOW)

    lines = consents.consent_lines(connection, NOW)

    assert [(line.bank_name, line.country, line.until) for line in lines] == [
        ("A bank", "DE", "until 16 Jun 2027"),
        ("B bank", "DE", "ended on 18 Dec 2026"),
        ("C bank", "DE", "stopped early, noticed on 18 Dec 2026"),
    ]


def test_an_old_request_cannot_withdraw_a_renewed_permission(
    connection: sqlite3.Connection,
) -> None:
    """Check: somebody renewed while a sync was still using the old permission."""
    old = save(connection, [covered()])
    later = NOW + datetime.timedelta(minutes=1)
    save(connection, [covered("hash-1", "uid-new")], now=later)

    consents.mark_withdrawn(connection, old, later)

    [renewed] = consents.list_consents(connection)
    assert renewed.withdrawn_at is None


def test_a_renamed_banks_old_permission_goes_away(
    connection: sqlite3.Connection,
) -> None:
    """Check: no warning that can never be cleared; other banks are left alone."""
    save(connection, [covered()], bank_name="Old name")
    save(connection, [covered("hash-9", "uid-9")], bank_name="Another bank")
    save(connection, [covered(), covered("hash-2", "uid-2")], bank_name="New name")
    names = [consent.bank_name for consent in consents.list_consents(connection)]
    assert names == ["Another bank", "New name"]


def test_an_old_permission_that_still_covers_something_else_stays(
    connection: sqlite3.Connection,
) -> None:
    """Check: one of its accounts is in no newer permission."""
    save(connection, [covered(), covered("hash-2", "uid-2")], bank_name="Old name")
    save(connection, [covered()], bank_name="New name")
    assert len(consents.list_consents(connection)) == 2
