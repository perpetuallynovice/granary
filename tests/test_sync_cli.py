"""Tests for `python -m finance.sync` and the daily job file.

The fake service stands in for a bank; `launchctl` and the real `~/Library` are
never touched (`subprocess.run` is replaced and the job folder is a temporary
one). All data is invented.
"""

import datetime
import os
import plistlib
import sqlite3
import subprocess
import sys
from pathlib import Path

import enable_banking_replies as banking
import pytest
import simplefin_replies as replies
from conftest import capital_one_card_file, copy_of
from fake_provider import fake_provider, fake_row, link_two_accounts, use_transport

from finance import app_name, credentials, db, deleted, uploads, web
from finance import records as app_records
from finance.sync import __main__ as sync_cli
from finance.sync import daily_job, links, reasons, records, registry, snapshots
from finance.sync import simplefin_setup as setup

DAY = datetime.date(2026, 12, 10)
NOW = datetime.datetime(2026, 12, 16, 9, 0, 0, tzinfo=datetime.UTC)
INVENTED_TEXT = ["Quokka Cafe", "98765", "cli-id-4711", "invented-password"]


@pytest.fixture
def cli_database(
    tmp_path: Path, empty_template: sqlite3.Connection
) -> tuple[Path, sqlite3.Connection]:
    """A database FILE with two linked accounts, plus a connection to it."""
    path = tmp_path / "cli.db"
    connection = copy_of(empty_template, path)
    link_two_accounts(connection)
    return path, connection


def use_fake_service(monkeypatch: pytest.MonkeyPatch, **options: object) -> None:
    """Helper: register the fake service as the app's `simplefin` reader."""
    rows = {
        "fake-1": [fake_row("cli-id-4711", DAY, -98765, "Quokka Cafe")],
        "fake-2": [],
    }
    provider, transport = fake_provider(rows, **options)
    monkeypatch.setitem(registry.PROVIDERS, "simplefin", provider)
    use_transport(monkeypatch, transport)


def test_run_records_a_daily_run_and_prints_counts_only(
    cli_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: one `daily` run, a line per account, no row text."""
    path, connection = cli_database
    use_fake_service(monkeypatch)

    exit_code = sync_cli.main(["run", "--database", str(path)])

    assert exit_code == 0
    output = capsys.readouterr().out
    lines = output.strip().splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("account 1 | SimpleFIN | done | 1 added")
    assert lines[2] == "requests: SimpleFIN 1"
    for forbidden in (*INVENTED_TEXT, "Fake card"):
        assert forbidden not in output
    run = connection.execute("SELECT started_by, status FROM sync_runs").fetchone()
    assert tuple(run) == ("daily", "finished")


def test_started_by_button_is_allowed_and_startup_is_refused(
    cli_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check: `--started-by button` records a button run; `startup` is refused."""
    path, connection = cli_database
    use_fake_service(monkeypatch)

    assert (
        sync_cli.main(["run", "--started-by", "button", "--database", str(path)]) == 0
    )
    assert (
        connection.execute("SELECT started_by FROM sync_runs").fetchone()[0] == "button"
    )
    with pytest.raises(SystemExit):
        sync_cli.main(["run", "--started-by", "startup", "--database", str(path)])


def test_run_while_another_sync_holds_the_lock_says_so_and_exits_zero(
    cli_database: tuple[Path, sqlite3.Connection],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: a fresh lock gives the 'already running' line and exit code 0."""
    path, connection = cli_database
    records.start_run(connection, "startup", datetime.datetime.now().astimezone())

    exit_code = sync_cli.main(["run", "--database", str(path)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert output.startswith(
        "A sync is already running (started by when the app opened at"
    )


def test_an_unexpected_error_prints_only_its_type_and_exits_one(
    cli_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: a crash prints the type name, never its text."""
    path, _ = cli_database

    def explode(*arguments: object, **keywords: object) -> None:
        raise RuntimeError("invented text")

    monkeypatch.setattr(sync_cli.runner, "run_sync", explode)

    exit_code = sync_cli.main(["run", "--database", str(path)])

    assert exit_code == 1
    output = capsys.readouterr().out
    assert output == "Sync stopped: unexpected error (RuntimeError)\n"


# --- the daily job --------------------------------------------------------------


class RecordedCalls:
    """A stand-in for `subprocess.run` that remembers its arguments."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.calls: list[list[str]] = []
        self.keywords: list[dict] = []

    def __call__(self, arguments: list[str], **keywords: object) -> None:
        """Remember one call instead of running anything."""
        self.calls.append(arguments)
        self.keywords.append(keywords)


@pytest.fixture
def job_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the job file at a temporary folder."""
    folder = tmp_path / "LaunchAgents"
    monkeypatch.setattr(daily_job, "LAUNCH_AGENTS_FOLDER", folder)
    return folder


def test_job_settings_hold_absolute_paths_the_time_and_no_log_file() -> None:
    """Check: what macOS needs to run the job."""
    settings = daily_job.job_settings(
        Path("/venv/bin/python"), Path("/project"), Path("/project/data/finance.db")
    )

    assert settings["Label"] == app_name.DAILY_JOB_LABEL
    assert settings["ProgramArguments"] == [
        "/venv/bin/python",
        "-m",
        "finance.sync",
        "run",
        "--started-by",
        "daily",
        "--database",
        "/project/data/finance.db",
    ]
    assert settings["WorkingDirectory"] == "/project"
    assert settings["StartCalendarInterval"] == {"Hour": 6, "Minute": 30}
    assert settings["StandardOutPath"] == settings["StandardErrorPath"] == "/dev/null"
    assert settings["RunAtLoad"] is False


def test_install_writes_the_file_and_loads_it_with_launchctl(
    job_folder: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: a readable plist, bootout then bootstrap, no shell."""
    recorder = RecordedCalls()
    monkeypatch.setattr(subprocess, "run", recorder)
    database = tmp_path / "data" / "finance.db"

    binary = daily_job.install(database)

    job_file = job_folder / f"{app_name.DAILY_JOB_LABEL}.plist"
    with job_file.open("rb") as handle:
        written = plistlib.load(handle)
    assert written["ProgramArguments"][-1] == str(database.resolve())
    assert written["ProgramArguments"][0] == str(Path(sys.executable).absolute())
    assert binary == Path(sys.executable).resolve()
    domain = f"gui/{os.getuid()}"
    assert recorder.calls == [
        ["launchctl", "bootout", f"{domain}/{app_name.DAILY_JOB_LABEL}"],
        ["launchctl", "bootstrap", domain, str(job_file)],
    ]
    assert all("shell" not in keywords for keywords in recorder.keywords)
    assert daily_job.is_installed()


def test_remove_unloads_and_deletes_the_file(
    job_folder: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: bootout is called and the file goes; removing twice is fine."""
    recorder = RecordedCalls()
    monkeypatch.setattr(subprocess, "run", recorder)
    daily_job.install(tmp_path / "finance.db")
    recorder.calls.clear()

    daily_job.remove()
    daily_job.remove()

    assert not daily_job.is_installed()
    assert recorder.calls[0] == [
        "launchctl",
        "bootout",
        f"gui/{os.getuid()}/{app_name.DAILY_JOB_LABEL}",
    ]


def test_install_and_remove_commands_print_what_to_do_next(
    job_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Check: the command line tells where the file is and what to allow."""
    monkeypatch.setattr(subprocess, "run", RecordedCalls())

    assert sync_cli.main(["install-daily", "--database", str(tmp_path / "f.db")]) == 0
    installed_text = capsys.readouterr().out
    assert str(job_folder) in installed_text
    assert "06:30" in installed_text
    assert str(Path(sys.executable).resolve()) in installed_text

    assert sync_cli.main(["remove-daily"]) == 0
    assert capsys.readouterr().out == "Daily sync turned off.\n"


# --- simplefin-check-sample -----------------------------------------------------


def test_check_sample_prints_counts_and_codes_but_no_text_or_ids(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: counts and problem phrases only; no request."""
    good = replies.account(
        "SECRET-ACCOUNT-ID",
        "Secret name",
        "SECRET-CONN",
        "USD",
        [
            replies.transaction("SECRET-T1", "-98.76", 1_765_368_000, description="Q1"),
            replies.transaction("SECRET-T2", "-4.50", 1_765_627_200, description="Q2"),
            replies.transaction(
                "SECRET-T3", "-1.00", 0, pending=True, description="Q3"
            ),
        ],
    )
    bad = replies.account(
        "SECRET-BAD-ID",
        "Secret two",
        "SECRET-CONN",
        "EUR",
        [replies.transaction("SECRET-T4", "1.234", 1_765_368_000)],
    )
    sample = tmp_path / "invented_reply.json"
    sample.write_text(
        replies.reply(
            [good, bad],
            [],
            [replies.error("gen.api"), replies.error("con.auth", "SECRET-CONN")] * 2
            + [{"code": "SECRET free text"}],
        )
    )

    exit_code = sync_cli.main(["simplefin-check-sample", str(sample)])

    assert exit_code == 0
    assert capsys.readouterr().out.splitlines() == [
        "account 1 | USD | 3 rows, 1 pending | posted 2025-12-10 to 2025-12-13 | ok",
        "  balance: read, dated 2025-12-16",
        "  holdings: 0 read",
        "account 2 | refused: transaction 1 has an amount with more than two decimals",
        "  balance: read, dated 2025-12-16",
        "  holdings: 0 read",
        "errlist: con.auth x 2",
        "errlist: gen.api x 2",
        "errlist: (unreadable code) x 1",
    ]


@pytest.mark.parametrize("content", [None, "not json at all SECRET"])
def test_check_sample_refuses_a_missing_or_unreadable_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | None
) -> None:
    """Check: a fixed message and exit code 1."""
    sample = tmp_path / "invented_reply.json"
    if content is not None:
        sample.write_text(content)

    exit_code = sync_cli.main(["simplefin-check-sample", str(sample)])

    assert exit_code == 1
    assert "SECRET" not in capsys.readouterr().out


# --- simplefin-save-sample and simplefin-check-month ----------------------------


@pytest.fixture
def sample_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Temporary stand-ins for both sample folders, with a fixed "today".

    Returns:
        The folder holding both: `bank-files` (real replies) and `api_samples`
        (the demo's).
    """
    folder = tmp_path / "data"
    monkeypatch.setattr(sync_cli, "REAL_SAMPLE_FOLDER", folder / "bank-files")
    monkeypatch.setattr(sync_cli, "DEMO_SAMPLE_FOLDER", folder / "api_samples")
    monkeypatch.setattr(sync_cli, "_today", lambda: NOW.date())
    return folder


def answer_with_one_account(monkeypatch: pytest.MonkeyPatch) -> replies.FakeTransport:
    """Helper: SimpleFIN (invented) answers with one account of two rows."""
    rows = [
        replies.transaction("SECRET-T1", "-98.76", 1_765_368_000, description="Quokka"),
        replies.transaction("SECRET-T2", "-4.50", 0, pending=True, description="Emu"),
    ]
    account = replies.account("fake-1", "Secret name", "SECRET-CONN", "USD", rows)
    transport = replies.FakeTransport(replies.reply([account], []))
    replies.use_transport(monkeypatch, transport)
    return transport


def purposes(connection: sqlite3.Connection) -> list[str]:
    """Helper: the purpose of every counted request."""
    rows = connection.execute("SELECT purpose FROM sync_requests").fetchall()
    return [row[0] for row in rows]


@pytest.mark.parametrize(
    ("flags", "secret_name", "file_name"),
    [
        ([], "simplefin_access_url", "bank-files/simplefin_accounts_2026-12-16.json"),
        (
            ["--demo"],
            "simplefin_demo_access_url",
            "api_samples/simplefin_demo_accounts_2026-12-16.json",
        ),
    ],
)
def test_save_sample_writes_a_private_file_and_prints_counts_only(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    secret_name: str,
    file_name: str,
) -> None:
    """Check: a real reply never lands where Claude can read it.

    Only the named secret exists, so it must be the one that is read.
    """
    path, connection = cli_database
    replies.save_invented_access_address(monkeypatch, tmp_path, secret_name)
    transport = answer_with_one_account(monkeypatch)

    exit_code = sync_cli.main(
        ["simplefin-save-sample", *flags, "--database", str(path)]
    )

    assert exit_code == 0
    saved = sample_folder / file_name
    assert saved.read_text() == transport.answer
    assert saved.stat().st_mode & 0o777 == 0o600
    assert capsys.readouterr().out.splitlines() == [
        f"Saved: {saved}",
        "account 1 | 2 rows, 1 pending",
    ]
    assert purposes(connection) == ["sample"]


def test_save_sample_refuses_an_existing_file_before_sending_anything(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: the old sample is untouched and no request is spent."""
    path, connection = cli_database
    replies.save_invented_access_address(monkeypatch, tmp_path)
    transport = answer_with_one_account(monkeypatch)
    existing = sample_folder / "bank-files" / "simplefin_accounts_2026-12-16.json"
    existing.parent.mkdir(parents=True)
    existing.write_text("earlier")

    exit_code = sync_cli.main(["simplefin-save-sample", "--database", str(path)])

    assert exit_code == 1
    assert "already exists" in capsys.readouterr().out
    assert existing.read_text() == "earlier"
    assert transport.requests == []
    assert purposes(connection) == []


def test_save_sample_does_not_save_a_reply_of_the_wrong_shape(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: a reply is checked before anything is stored."""
    path, _connection = cli_database
    replies.save_invented_access_address(monkeypatch, tmp_path)
    replies.use_transport(monkeypatch, replies.FakeTransport("<html>Quokka</html>"))

    exit_code = sync_cli.main(["simplefin-save-sample", "--database", str(path)])

    assert exit_code == 1
    output = capsys.readouterr().out
    assert "Quokka" not in output
    assert not list(sample_folder.glob("**/*.json"))


def add_november_csv(connection: sqlite3.Connection) -> None:
    """Helper: one invented November CSV row on the first linked account."""
    account_id = connection.execute(
        "SELECT account_id FROM account_links WHERE service_account_id = 'fake-1'"
    ).fetchone()[0]
    csv_file = capital_one_card_file([("2026-11-10", "Quokka Cafe", "98.76", "")])
    uploads.load_upload(connection, account_id, "invented.csv", csv_file)


def table_counts(connection: sqlite3.Connection) -> dict[str, int]:
    """Helper: how many rows each table holds that a month check could touch."""
    queries = {
        "uploads": "SELECT COUNT(*) FROM uploads",
        "transactions": "SELECT COUNT(*) FROM transactions",
        "possible_duplicates": "SELECT COUNT(*) FROM possible_duplicates",
        "sync_runs": "SELECT COUNT(*) FROM sync_runs",
        "sync_run_accounts": "SELECT COUNT(*) FROM sync_run_accounts",
    }
    return {
        table: connection.execute(query).fetchone()[0]
        for table, query in queries.items()
    }


def test_check_month_prints_counts_and_totals_and_stores_nothing(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: the lines somebody compares with the bank's own page."""
    path, connection = cli_database
    add_november_csv(connection)
    replies.save_invented_access_address(monkeypatch, tmp_path)
    moment = int(datetime.datetime(2026, 11, 10, 12, tzinfo=datetime.UTC).timestamp())
    row = replies.transaction("SECRET-T1", "-98.76", moment, description="Emu Bar")
    account = replies.account("fake-1", "Secret name", "SECRET-CONN", "USD", [row])
    replies.use_transport(
        monkeypatch, replies.FakeTransport(replies.reply([account], []))
    )
    before = table_counts(connection)

    exit_code = sync_cli.main(
        ["simplefin-check-month", "2026-11", "--database", str(path)]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert output.splitlines() == [
        "account 1 | Fake card one",
        "  CSV:        1 rows, -9876 cents (-98.76 USD)",
        "  SimpleFIN:  1 rows, -9876 cents (-98.76 USD)",
        "  difference: 0 cents (0.00 USD)",
        "  would be new: 0",
        "  sign pairs: 1 agreeing, 0 disagreeing",
        "account 2 | Fake card two",
        "  not checked: SimpleFIN did not return this account; link it again.",
    ]
    for forbidden in ("Quokka", "Emu Bar", "SECRET"):
        assert forbidden not in output
    assert table_counts(connection) == before
    assert purposes(connection) == ["month_check"]


@pytest.mark.parametrize("month", ["2026-12", "2027-01"])
def test_check_month_refuses_a_month_that_has_not_ended(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    capsys: pytest.CaptureFixture[str],
    month: str,
) -> None:
    """Check: no request for a month that is still running."""
    path, connection = cli_database

    exit_code = sync_cli.main(["simplefin-check-month", month, "--database", str(path)])

    assert exit_code == 1
    assert "has not ended" in capsys.readouterr().out
    assert purposes(connection) == []


@pytest.mark.parametrize("month", ["2026-13", "november", "2026"])
def test_check_month_refuses_text_that_is_not_a_month(month: str) -> None:
    """Check: argparse stops it with its usage message."""
    with pytest.raises(SystemExit):
        sync_cli.main(["simplefin-check-month", month])


def test_check_month_notes_that_history_depth_varies_for_an_old_month(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: a month that ended more than 90 days ago still runs, with a note."""
    path, _connection = cli_database
    replies.save_invented_access_address(monkeypatch, tmp_path)
    replies.use_transport(monkeypatch, replies.FakeTransport(replies.reply([], [])))

    exit_code = sync_cli.main(
        ["simplefin-check-month", "2026-06", "--database", str(path)]
    )

    assert exit_code == 0
    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line == (
        "Note: this month ended more than 90 days ago. How far back SimpleFIN can"
        " see varies by bank, so the reply may be empty."
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            web.ServiceError("SimpleFIN", "refused", 403),
            "SimpleFIN access was turned off",
        ),
        (web.ServiceError("SimpleFIN", "unreachable", None), "SimpleFIN"),
        (setup.SetupError(setup.NOT_A_TOKEN_MESSAGE), "not a SimpleFIN setup token"),
        (credentials.UnsafeSecretError("invented unsafe message"), "invented unsafe"),
    ],
)
def test_each_expected_error_exits_one_with_a_fixed_message(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    message: str,
) -> None:
    """Check: errors with a message of their own."""
    path, _connection = cli_database
    replies.save_invented_access_address(monkeypatch, tmp_path)
    replies.use_transport(monkeypatch, replies.FakeTransport(error=error))

    exit_code = sync_cli.main(
        ["simplefin-check-month", "2026-11", "--database", str(path)]
    )

    assert exit_code == 1
    assert message in capsys.readouterr().out


def test_a_missing_secret_says_to_connect(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: MissingSecretError, with the app's `not_set_up` sentence."""
    path, _connection = cli_database
    replies.use_secrets_folder(monkeypatch, tmp_path)

    exit_code = sync_cli.main(["simplefin-save-sample", "--database", str(path)])

    assert exit_code == 1
    expected = reasons.describe("not_set_up", "SimpleFIN", None)
    assert expected in capsys.readouterr().out


def test_an_unexpected_error_in_a_simplefin_command_prints_only_its_type(
    cli_database: tuple[Path, sqlite3.Connection],
    sample_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: nothing from the error's own text is printed."""
    path, _connection = cli_database
    replies.save_invented_access_address(monkeypatch, tmp_path)
    replies.use_transport(
        monkeypatch, replies.FakeTransport(error=RuntimeError("Quokka Cafe"))
    )

    exit_code = sync_cli.main(
        ["simplefin-check-month", "2026-11", "--database", str(path)]
    )

    assert exit_code == 1
    assert capsys.readouterr().out.strip() == "Stopped: unexpected error (RuntimeError)"


# --- balances ---------------------------------------------------------------------


def test_check_sample_names_the_bad_field_but_no_amount_or_symbol(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: so the lines can be passed on safely."""
    broken = replies.account("SECRET-1", "Secret one", "c", "USD", [])
    broken["balance"] = "98765.4321"
    broken["holdings"] = [replies.holding(), replies.holding(shares="SECRET-SHARES")]
    fine = replies.account("SECRET-2", "Secret two", "c", "USD", [])
    fine["holdings"] = [replies.holding()]
    no_list = replies.account("SECRET-3", "Secret three", "c", "USD", [])
    del no_list["holdings"]
    sample = tmp_path / "invented_reply.json"
    sample.write_text(replies.reply([broken, fine, no_list], []))

    assert sync_cli.main(["simplefin-check-sample", str(sample)]) == 0

    output = capsys.readouterr().out
    lines = [line for line in output.splitlines() if line.startswith("  ")]
    assert lines == [
        "  balance: NOT READ: its balance has more than 2 decimals",
        "  holdings: NOT READ: holding 2: its share count is not a plain number"
        " in text",
        "  balance: read, dated 2025-12-16",
        "  holdings: 1 read",
        "  balance: read, dated 2025-12-16",
        "  holdings: none sent",
    ]
    for private in ("98765", "SECRET", "Secret", "AAA1", "INVENTED", "105884"):
        assert private not in output


def test_balances_lists_each_linked_account_with_its_mark(
    cli_database: tuple[Path, sqlite3.Connection], capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: no request is sent."""
    path, connection = cli_database
    brokerage = app_records.add_account(
        connection, "Roth", "Test Bank", "p1", "USD", "schwab_brokerage"
    )
    links.link_account(connection, brokerage, "simplefin", "fake-3")
    first = links.list_links(connection)[0]
    day = datetime.date(2026, 12, 16)
    fund = snapshots.HoldingReading("AAA1", "FUND", 10**8, 500, None, "USD")
    for account_id, cents, proven, holdings in (
        (first.account_id, -6190, False, []),
        (brokerage, 500, True, [fund]),
    ):
        found = snapshots.AccountSnapshot("USD", day, cents, None, holdings)
        with db.write_transaction(connection):
            snapshots.insert_snapshot(
                connection, account_id, None, "simplefin", found, proven, NOW
            )

    assert sync_cli.main(["balances", "--database", str(path)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        f"{first.account_name} | -61.90 USD on 16 Dec 2026, sign not proven",
        "Fake card two | no balance saved yet",
        "Roth | 5.00 USD on 16 Dec 2026 | holdings: 1",
    ]
    assert purposes(connection) == []


# --- saving the Enable Banking key ------------------------------------------------


def save_key(
    monkeypatch: pytest.MonkeyPatch, path: Path, text: str, application_id: str
) -> int:
    """Helper: run the key command on a file with this text."""
    path.write_text(text)
    monkeypatch.setattr(sync_cli.getpass, "getpass", lambda _prompt: application_id)
    return sync_cli.main(["enable-banking-save-key", str(path)])


def test_save_key_saves_both_and_prints_neither(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: then it says to delete the download."""
    folder = banking.use_secrets_folder(monkeypatch, tmp_path)
    download = tmp_path / "download.pem"

    exit_code = save_key(
        monkeypatch,
        download,
        banking.private_key_text(),
        banking.INVENTED_APPLICATION_ID,
    )

    assert exit_code == 0
    output = capsys.readouterr()
    assert f"Now delete the downloaded file, so there is only one copy: {download}" in (
        output.out
    )
    printed = output.out + output.err
    assert banking.INVENTED_APPLICATION_ID not in printed
    for line in banking.private_key_text().splitlines():
        assert line not in printed
    assert {path.name for path in folder.iterdir()} == {
        "enable_banking_application_id",
        "enable_banking_private_key",
    }
    for saved in folder.iterdir():
        assert saved.stat().st_mode & 0o777 == 0o600
    assert download.exists()


@pytest.mark.parametrize(
    ("text", "application_id", "words"),
    [
        ("INVENTED-NOT-A-KEY", "new-id", "does not hold a private key"),
        ("", "new-id", "could not be opened as text"),
        (None, "", "not an application ID"),
    ],
)
def test_save_key_keeps_the_old_key_when_the_new_one_is_no_good(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    text: str | None,
    application_id: str,
    words: str,
) -> None:
    """Check: a fixed message, exit code 1, and nothing changed."""
    folder = banking.save_invented_key(monkeypatch, tmp_path)
    before = {path.name: path.read_text() for path in folder.iterdir()}
    key_text = banking.private_key_text() if text is None else text

    exit_code = save_key(monkeypatch, tmp_path / "new.pem", key_text, application_id)

    assert exit_code == 1
    output = capsys.readouterr().out
    assert words in output
    assert "INVENTED-NOT-A-KEY" not in output
    assert {path.name: path.read_text() for path in folder.iterdir()} == before


def test_a_run_says_how_many_rows_were_left_out_as_deleted(
    cli_database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: said only when it happened, as a number without text."""
    path, connection = cli_database
    use_fake_service(monkeypatch)
    account = connection.execute("SELECT account_id FROM account_links").fetchone()[0]
    # The same purchase from a file, deleted before the sync brings it again.
    file = capital_one_card_file([("2026-12-09", "QUOKKA 1", "987.65", "")])
    uploads.load_upload(connection, account, "card.csv", file, NOW.replace(tzinfo=None))
    row = connection.execute("SELECT transaction_id FROM transactions").fetchone()[0]
    deleted.delete(connection, [row])

    sync_cli.main(["run", "--database", str(path)])
    assert ", 1 left out as deleted" in capsys.readouterr().out
    sync_cli.main(["run", "--database", str(path)])
    assert "left out as deleted" not in capsys.readouterr().out
    shown = connection.execute("SELECT COUNT(*) FROM v_effective_transactions")
    assert shown.fetchone()[0] == 0
