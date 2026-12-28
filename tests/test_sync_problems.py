"""Tests for finance/sync/problems.py: the yellow box's list. All data invented."""

import datetime
import sqlite3

import pytest
from problem_stand_in import NOW, add_run, linked_account, upload_csv

from finance import category_jobs, data_status, db, records, uploads
from finance.sync import consents, links, problems, reasons, snapshots
from finance.sync import records as sync_records

UNCHECKED = {"sign_status": "unchecked"}


def found(
    connection: sqlite3.Connection, installed: bool = False, minutes: int = 60
) -> list[problems.Problem]:
    """Helper: the list, an hour after `NOW` unless said otherwise."""
    later = NOW + datetime.timedelta(minutes=minutes)
    return problems.list_problems(connection, installed, later)


def lines(connection: sqlite3.Connection, **options: object) -> list[tuple]:
    """Helper: `(text, action)` of every line."""
    return [(item.text, item.action) for item in found(connection, **options)]


def offered(count: int | None) -> tuple:
    """Helper: a result stopped by the sign check with `count` rows sent."""
    return ("stopped", "sign_unchecked", {"rows_offered": count})


def test_a_good_database_has_no_lines(connection: sqlite3.Connection) -> None:
    """Check: never synced, and then synced well."""
    account = linked_account(connection)
    assert found(connection) == []

    add_run(connection, {account: ("done", None)})

    assert found(connection) == []


def test_an_unlinked_database_shows_no_sync_warnings(
    connection: sqlite3.Connection,
) -> None:
    """Check: CSV only, so there is no daily job to miss."""
    records.add_account(connection, "Cash", "Test Bank", "p1", "USD")

    assert found(connection, installed=True) == []


def test_days_the_service_cannot_reach(connection: sqlite3.Connection) -> None:
    """Check: the gap line, until a CSV is uploaded."""
    account = linked_account(connection, "Everyday Card")
    gap = {"needs_csv_before": "2026-12-09"}
    add_run(connection, {account: ("done", None, gap)})

    assert lines(connection) == [
        ("Everyday Card is missing transactions before 9 Dec 2026", "upload_csv")
    ]
    assert found(connection)[0].short_text == "Missing before 9 Dec"

    upload_csv(connection, account, minutes=10)
    assert found(connection) == []


def test_a_bank_history_that_is_too_short(connection: sqlite3.Connection) -> None:
    """Check: its own line and button."""
    account = linked_account(connection, "Everyday Card")
    add_run(connection, {account: ("stopped", "history_too_short")})

    assert lines(connection) == [
        ("Everyday Card: the bank does not go back far enough", "upload_csv")
    ]


@pytest.mark.parametrize(("count", "shown"), [(None, 0), (0, 0), (2, 0), (3, 1)])
def test_an_unchecked_account_needs_three_transactions(
    connection: sqlite3.Connection, count: int | None, shown: int
) -> None:
    """Check: fewer than 3, or an unknown number, is not a problem."""
    account = linked_account(connection, **UNCHECKED)
    add_run(connection, {account: offered(count)})

    assert len(found(connection)) == shown
    if shown:
        assert lines(connection) == [
            ("K Card: upload a recent CSV so its signs can be checked", "upload_csv")
        ]


def test_a_csv_uploaded_since_removes_the_not_checked_line(
    connection: sqlite3.Connection,
) -> None:
    """Check: an upload BEFORE the attempt does not."""
    account = linked_account(connection, **UNCHECKED)
    upload_csv(connection, account, minutes=-10)
    add_run(connection, {account: offered(5)})
    assert len(found(connection)) == 1

    upload_csv(connection, account, minutes=10)

    assert found(connection) == []


@pytest.mark.parametrize("status", ["unchecked", "refused"])
def test_signs_that_do_not_match_stay_after_a_csv(
    connection: sqlite3.Connection, status: str
) -> None:
    """Check: only a new sync can clear a mismatch."""
    account = linked_account(connection, sign_status=status)
    add_run(connection, {account: ("stopped", "sign_mismatch")})
    upload_csv(connection, account, minutes=10)

    assert lines(connection) == [
        (
            "K Card: the bank's signs do not match your CSV; nothing is stored",
            "upload_csv",
        )
    ]


@pytest.mark.parametrize(
    "later",
    [("stopped", "unreachable"), offered(1), ("skipped", "recently_synced")],
)
def test_a_refused_account_keeps_its_mismatch_line(
    connection: sqlite3.Connection, later: tuple
) -> None:
    """Check: a later attempt that proves nothing does not hide the mismatch."""
    account = linked_account(connection, sign_status="refused")
    add_run(connection, {account: ("stopped", "sign_mismatch")})
    add_run(connection, {account: later}, minutes=1)

    assert "do not match" in found(connection)[0].text


def test_rows_without_a_lasting_reference(connection: sqlite3.Connection) -> None:
    """Check: one line, which a bank that could not be reached leaves in place."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", "no_lasting_reference")})
    [line] = found(connection)
    assert line.text.startswith("K Card: the bank sent booked rows without a lasting")
    assert line.action == "upload_csv"

    add_run(connection, {account: ("stopped", "unreachable")}, minutes=1)

    assert [item.action for item in found(connection)] == [
        "sync",
        "upload_csv",
    ]


CONNECTION_STOPS = [
    "not_set_up",
    "unsafe_secret",
    "access_turned_off",
    "refused",
    "bad_key",
    "bank_login_needed",
    "subscription_needs_attention",
    "account_not_in_reply",
]
# Stops whose line is made by a rule of its own, with its own wording.
OWN_LINE_STOPS = [
    "sign_mismatch",
    "sign_unchecked",
    "history_too_short",
    "no_lasting_reference",
]


@pytest.mark.parametrize("reason", sorted(reasons.REASON_TEXT))
def test_every_reason_the_app_has_gives_a_line_when_it_stops(
    connection: sqlite3.Connection, reason: str
) -> None:
    """Check: no stop can end up saying nothing."""
    account = linked_account(connection, sign_status="unchecked")
    add_run(connection, {account: ("stopped", reason, {"rows_offered": 3})})

    [line] = found(connection)

    assert line.account_id == account
    assert line.text.startswith("K Card")
    if reason in CONNECTION_STOPS:
        assert line.action == "connections"
    elif reason == "consent_expired":
        assert line.action == "connections"
    elif reason not in OWN_LINE_STOPS:
        assert line.action == "sync"
        assert line.text == f"K Card: {reasons.describe(reason, 'SimpleFIN')}"


def test_a_later_skip_does_not_hide_an_earlier_stop(
    connection: sqlite3.Connection,
) -> None:
    """Check: a later skip does not hide an earlier stop."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", "unreachable")})
    add_run(connection, {account: ("skipped", "automatic_sync_off")}, minutes=1)

    assert [item.action for item in found(connection)] == ["sync"]

    add_run(connection, {account: ("done", None)}, minutes=2)
    assert found(connection) == []


def test_two_problems_of_one_account_are_two_lines(
    connection: sqlite3.Connection,
) -> None:
    """Check: a gap and a bank that then could not be reached."""
    account = linked_account(connection, "Everyday Card")
    gap = {"needs_csv_before": "2026-12-09"}
    add_run(connection, {account: ("done", None, gap)})
    add_run(connection, {account: ("stopped", "unreachable")}, minutes=1)

    assert [item.action for item in found(connection)] == ["sync", "upload_csv"]


# --- bank permissions --------------------------------------------------------


def permission(
    connection: sqlite3.Connection, days: float, account_id: str = "id-Sparkasse"
) -> consents.BankConsent:
    """Helper: a permission ending `days` after `NOW`."""
    covered = consents.ConsentAccount(account_id, "uid", "Giro", "USD", "CACC")
    end = NOW + datetime.timedelta(days=days)
    return consents.save_consent(connection, "Sparkasse", "DE", end, [covered], NOW)


def test_a_permission_that_ends_soon(connection: sqlite3.Connection) -> None:
    """Check: one line with Renew, about the accounts it covers."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    permission(connection, 10)

    [line] = found(connection)

    assert (line.text, line.action) == (
        "Sparkasse: the permission ends in 10 days",
        "renew",
    )
    assert line.account_ids == (account,)


@pytest.mark.parametrize(
    ("days", "words"), [(-3, "ended on 13 Dec 2026"), (90, "stopped before")]
)
def test_an_ended_or_withdrawn_permission_folds_the_stop(
    connection: sqlite3.Connection, days: int, words: str
) -> None:
    """Check: one cause, one line."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    saved = permission(connection, days)
    if days > 0:
        consents.mark_withdrawn(connection, saved, NOW)
    stop = ("stopped", "consent_expired", {"service": "enable_banking"})
    add_run(connection, {account: stop})

    [line] = found(connection)

    assert words in line.text
    assert line.action == "renew"


def test_a_permission_renewed_after_the_stop_still_says_something(
    connection: sqlite3.Connection,
) -> None:
    """Check: not "Up to date" until a sync has worked again."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    stop = ("stopped", "consent_expired", {"service": "enable_banking"})
    add_run(connection, {account: stop})
    permission(connection, 90)

    [line] = found(connection)

    assert line.action == "sync"
    assert "sync again" in line.text


def test_a_permission_warns_before_anything_is_linked(
    connection: sqlite3.Connection,
) -> None:
    """Check: it must not wait for the link."""
    permission(connection, 5)

    assert [item.action for item in found(connection)] == ["renew"]


def test_a_renewal_without_the_account_does_not_say_to_sync_again(
    connection: sqlite3.Connection,
) -> None:
    """Check: no permission covers it, so a sync could not help."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    stop = ("stopped", "consent_expired", {"service": "enable_banking"})
    add_run(connection, {account: stop})
    permission(connection, 90, account_id="another-account")

    [line] = found(connection)

    assert line.action == "connections"
    assert "sync again" not in line.text


def test_an_ending_soon_permission_hides_no_missing_balance(
    connection: sqlite3.Connection,
) -> None:
    """Check: a permission that still works explains nothing."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    extra = {"service": "enable_banking", "no_balance": True}
    add_run(connection, {account: ("done", None, extra)})
    permission(connection, 10)

    assert [item.action for item in found(connection)] == ["sync", "renew"]


def test_a_withdrawn_permission_is_one_thing_even_with_an_unread_balance(
    connection: sqlite3.Connection,
) -> None:
    """Check: the balance request failed for the same reason."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    consents.mark_withdrawn(connection, permission(connection, 90), NOW)
    extra = {"service": "enable_banking", "no_balance": True}
    run_id = add_run(connection, {account: ("stopped", "consent_expired", extra)})
    with db.write_transaction(connection):
        connection.execute(
            "INSERT INTO snapshot_problems (run_id, account_id, problem)"
            " VALUES (?, ?, ?)",
            (run_id, account, snapshots.BALANCE_UNREADABLE),
        )

    assert [item.action for item in found(connection)] == ["renew"]


# --- jobs, runs and saved balances -------------------------------------------


def test_a_failed_rate_fetch(connection: sqlite3.Connection) -> None:
    """Check: the existing sentence with Sync now."""
    account = linked_account(connection)
    run_id = add_run(connection, {account: ("done", None)})
    sync_records.record_rate_fetch(connection, run_id, NOW, 0, ["EUR"], True)

    [line] = found(connection)

    assert "could not be updated after the last sync (EUR)" in line.text
    assert line.action == "sync"


@pytest.mark.parametrize("hours", [None, 40])
def test_a_quiet_daily_job(connection: sqlite3.Connection, hours: int | None) -> None:
    """Check: never ran, or not for more than 36 hours."""
    account = linked_account(connection)
    if hours is not None:
        good = {account: ("done", None)}
        add_run(connection, good, minutes=-hours * 60, started_by="daily")

    [line] = found(connection, installed=True)

    assert line.text.startswith("The daily sync has")
    assert line.action == "sync"
    assert found(connection, installed=False) == []


@pytest.mark.parametrize("linked", [True, False])
def test_a_failed_or_stopped_category_job(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    """Check: also with nothing linked, because a CSV upload runs the jobs."""
    if linked:
        linked_account(connection)
    monkeypatch.setattr(category_jobs, "warnings", lambda *_: ["A job failed."])

    assert lines(connection) == [("A job failed.", "sync")]


def test_a_balance_that_was_not_saved(connection: sqlite3.Connection) -> None:
    """Check: the newest sync's problem, named with Sync now."""
    account = linked_account(connection)
    run_id = add_run(connection, {account: ("done", None)})
    snapshots.record_save_failure(connection, run_id, account)

    [line] = found(connection)

    assert line.text.startswith("K Card: ")
    assert line.action == "sync"


def test_an_account_left_without_a_result_is_not_hidden_by_a_later_skip(
    connection: sqlite3.Connection,
) -> None:
    """Check: a later run that only skipped must not clear it."""
    first = linked_account(connection, "One")
    second = linked_account(connection, "Two")
    add_run(connection, {first: ("done", None)})
    assert any(item.account_id == second for item in found(connection))

    skip = ("skipped", "recently_synced")
    add_run(connection, {first: skip, second: skip}, minutes=1)
    assert any("could not record" in item.text for item in found(connection))

    good = {first: ("done", None), second: ("done", None)}
    add_run(connection, good, minutes=2)
    assert not any("could not record" in item.text for item in found(connection))


@pytest.mark.parametrize("later", [None, ("skipped", "recently_synced")])
def test_a_sync_that_never_finished(
    connection: sqlite3.Connection, later: tuple | None
) -> None:
    """Check: a killed run, also after a run that only skipped."""
    account = linked_account(connection)
    add_run(connection, {account: ("done", None)}, minutes=-60)
    add_run(connection, {}, finish=False)
    if later is not None:
        # A new run takes the old lock over, which marks the old run abandoned.
        add_run(connection, {account: later}, minutes=30)

    texts = [item.text for item in found(connection, minutes=45)]

    assert problems.NEVER_FINISHED_TEXT in texts


def test_a_running_sync_is_not_reported_as_unfinished(
    connection: sqlite3.Connection,
) -> None:
    """Check: a fresh lock means it is still going."""
    account = linked_account(connection)
    add_run(connection, {account: ("done", None)}, minutes=-60)
    add_run(connection, {}, finish=False)

    assert found(connection, minutes=1) == []


def test_a_good_sync_clears_a_sync_that_never_finished(
    connection: sqlite3.Connection,
) -> None:
    """Check: the line does not stay for ever."""
    account = linked_account(connection)
    add_run(connection, {}, finish=False)
    add_run(connection, {account: ("done", None)}, minutes=30)

    assert found(connection, minutes=45) == []


def test_an_account_with_a_line_is_not_also_listed_for_no_balance(
    connection: sqlite3.Connection,
) -> None:
    """Check: the missing balance follows from the stop."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", "unreachable", {"no_balance": True})})

    assert len(found(connection)) == 1


def test_a_gap_does_not_hide_a_balance_that_was_not_saved(
    connection: sqlite3.Connection,
) -> None:
    """Check: the sync worked, so the gap does not explain it."""
    account = linked_account(connection)
    extra = {"no_balance": True, "needs_csv_before": "2026-12-01"}
    add_run(connection, {account: ("done", None, extra)})

    texts = [problem.text for problem in found(connection)]

    assert len(texts) == 2
    assert any("saved no balance" in text for text in texts)


def test_a_cut_off_sync_is_not_hidden_by_a_later_one(
    connection: sqlite3.Connection,
) -> None:
    """Check: the account it never reached stays listed until asked."""
    reached = linked_account(connection, "Reached")
    missed = linked_account(connection, "Missed")
    add_run(connection, {reached: ("done", None)}, finish=False)
    later = {reached: ("done", None), missed: ("skipped", "automatic_sync_off")}
    add_run(connection, later, minutes=60)

    assert [problem.account_ids for problem in found(connection)] == [(missed,)]

    both = {reached: ("done", None), missed: ("done", None)}
    add_run(connection, both, minutes=120)
    assert found(connection) == []


def test_a_relinked_account_starts_afresh(connection: sqlite3.Connection) -> None:
    """Check: a stop from before the relink is not the new link's."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", "account_not_in_reply")})
    [link] = links.list_links(connection)
    links.unlink_account(connection, link.link_id)

    later = NOW + datetime.timedelta(minutes=30)
    links.link_account(connection, account, "simplefin", "a-new-id", later)

    assert found(connection) == []


def test_an_unlinked_accounts_stop_is_not_listed(
    connection: sqlite3.Connection,
) -> None:
    """Check: an account you unlinked is a CSV account again."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", "unreachable")})
    [link] = links.list_links(connection)

    links.unlink_account(connection, link.link_id)

    assert found(connection) == []


def test_reading_the_list_changes_nothing(connection: sqlite3.Connection) -> None:
    """Check: reading the list changes nothing."""
    account = linked_account(connection)
    uploads.load_sync(connection, account, "simplefin", [])
    before = connection.total_changes

    found(connection)

    assert connection.total_changes == before


@pytest.mark.parametrize(
    "later", [("done", None), offered(1), ("stopped", "sign_mismatch")]
)
def test_a_sync_that_reads_the_rows_ends_the_reference_warning(
    connection: sqlite3.Connection, later: tuple
) -> None:
    """Check: the references were there, so that sentence would be wrong."""
    account = linked_account(connection, sign_status="unchecked")
    add_run(connection, {account: ("stopped", "no_lasting_reference")})
    add_run(connection, {account: later}, minutes=1)

    assert not any("lasting reference" in item.text for item in found(connection))


def test_an_unlinked_account_has_no_refused_rows(
    connection: sqlite3.Connection,
) -> None:
    """Check: nothing syncs it any more."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", "no_lasting_reference")})
    [link] = links.list_links(connection)

    links.unlink_account(connection, link.link_id)

    assert found(connection) == []


def test_a_relinked_account_is_not_up_to_date_until_read(
    connection: sqlite3.Connection,
) -> None:
    """Check: unlinking and linking again must not clear the headline."""
    good = linked_account(connection, "Good")
    bad = linked_account(connection, "Bad")
    stopped = ("stopped", "account_not_in_reply")
    add_run(connection, {good: ("done", None), bad: stopped})
    [old] = [x for x in links.list_links(connection) if x.account_id == bad]
    links.unlink_account(connection, old.link_id)
    later = NOW + datetime.timedelta(minutes=30)
    links.link_account(connection, bad, "simplefin", "a-new-id", later)

    overview = data_status.read_overview(connection, False, later)

    assert [x.text for x in overview.problems] == []
    assert overview.headline == data_status.HEADLINE_NO_SYNC


def test_a_killed_sync_marks_the_accounts_it_missed(
    connection: sqlite3.Connection,
) -> None:
    """Check: before any later sync has taken over."""
    reached = linked_account(connection, "Reached")
    missed = linked_account(connection, "Missed")
    add_run(connection, {reached: ("done", None), missed: ("done", None)})
    add_run(connection, {reached: ("done", None)}, minutes=60, finish=False)
    much_later = NOW + datetime.timedelta(days=1)

    lines_now = problems.list_problems(connection, False, much_later)

    [cut_off] = [x for x in lines_now if x.text == problems.NEVER_FINISHED_TEXT]
    assert cut_off.account_ids == (missed,)


@pytest.mark.parametrize(
    "reason", ["sign_unchecked", "history_too_short", "stopped_part_way"]
)
def test_a_stop_after_the_balance_explains_no_missing_balance(
    connection: sqlite3.Connection, reason: str
) -> None:
    """Check: the balance has a cause of its own."""
    account = linked_account(connection)
    add_run(connection, {account: ("stopped", reason, {"no_balance": True})})

    assert any("saved no balance" in line.text for line in found(connection))


def test_rows_refused_under_an_old_link_are_not_the_new_links(
    connection: sqlite3.Connection,
) -> None:
    """Check: relinking ends the lasting-reference warning."""
    account = linked_account(connection, "Sparkasse", "enable_banking")
    stop = ("stopped", "no_lasting_reference", {"service": "enable_banking"})
    add_run(connection, {account: stop})
    [link] = links.list_links(connection)
    links.unlink_account(connection, link.link_id)
    later = NOW + datetime.timedelta(minutes=30)
    links.link_account(connection, account, "enable_banking", "a-new-id", later)

    assert found(connection) == []
