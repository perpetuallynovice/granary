"""The sync's command line: `python -m finance.sync <sub-command>`.

A *sub-command* is the word after the program name that picks what it does,
like `git commit`. There are eleven:

* `run`: do one sync now. This is what the daily job runs.
* `install-daily`: set up the daily job (see `daily_job.py`).
* `remove-daily`: turn the daily job off.
* `balances`: list each linked account's newest saved balance, to compare with
  the banks' own websites. No request is sent.
* `simplefin-save-sample [--demo]`: ask SimpleFIN for the last 30 days and save
  the reply as a file. One request. A real reply goes into `data/bank-files/`,
  which Claude is not allowed to read; the invented demo's reply goes into
  `data/api_samples/`, where Claude can read it to build the reader.
* `simplefin-check-sample FILE`: read a saved SimpleFIN reply and say what the
  app makes of it, in counts. No request is sent.
* `simplefin-check-month YYYY-MM`: compare one past month of SimpleFIN rows with
  the month's CSV rows. One request; nothing is stored.
* `enable-banking-save-key FILE`: save the downloaded key and the
  application ID in the secrets folder, once the key has been tried. It prints
  neither of them.
* `enable-banking-save-sample`, `enable-banking-check-sample FILE` and
  `enable-banking-check-month YYYY-MM`: the same three checks for Enable
  Banking. The sample always goes into `data/bank-files/`.

Everything printed is safe to read on a screen: account IDs, service names,
counts and reason sentences. Never a description, address, secret or a
service's transaction ID. The month check also prints each linked account's
name and monthly totals, and `balances` its name and balance, because comparing
those is their whole job.
"""

import argparse
import datetime
import getpass
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

from finance import credentials, db, migrations, money, sync_rows
from finance.sync import (
    daily_job,
    enable_banking,
    enable_banking_sample,
    enable_banking_setup,
    links,
    month_check,
    reasons,
    records,
    runner,
    simplefin,
    simplefin_reply,
    simplefin_setup,
    snapshots,
)

DEFAULT_DATABASE = Path("data/finance.db")

# A saved real reply holds real bank data. It goes into the git-ignored folder
# that Claude may not read, and only the user's own login may open it (mode 600).
REAL_SAMPLE_FOLDER = Path("data/bank-files")
# SimpleFIN's demo is invented, so its replies stay where Claude can read them.
DEMO_SAMPLE_FOLDER = Path("data/api_samples")
SAMPLE_FILE_MODE = 0o600
SAMPLE_DAYS = 30
SAMPLE_FILE_NAME = "simplefin_accounts_{day}.json"
DEMO_SAMPLE_FILE_NAME = "simplefin_demo_accounts_{day}.json"

# How long ago a month may have ended before the history might be missing.
HISTORY_NOTE_AFTER_DAYS = 90
HISTORY_DEPTH_NOTE = (
    "Note: this month ended more than 90 days ago. How far back {service} can"
    " see varies by bank, so the reply may be empty."
)
# The narrowest the figures' labels are lined up to.
MONTH_LABEL_WIDTH = 12

# The errors these commands expect. Each one has a fixed message of its own.
EXPECTED_ERRORS = (*simplefin.LIST_ERRORS, simplefin_setup.SetupError)

APPLICATION_ID_PROMPT = "Application ID (it stays hidden while you paste it): "
KEY_SAVED_LINES = (
    "Saved: the application ID and the private key.",
    "Now delete the downloaded file, so there is only one copy: {path}",
)

# `startup` belongs to the app, so the command line cannot ask for it.
COMMAND_STARTED_BY = (reasons.STARTED_BY_DAILY, reasons.STARTED_BY_BUTTON)

EXIT_OK = 0
EXIT_ERROR = 1


def build_parser() -> argparse.ArgumentParser:
    """Describe the command line.

    Returns:
        The parser, with the eleven sub-commands.
    """
    parser = argparse.ArgumentParser(prog="python -m finance.sync")
    commands = parser.add_subparsers(dest="command", required=True)

    run_parser = commands.add_parser("run", help="run one sync now")
    run_parser.add_argument(
        "--started-by", choices=COMMAND_STARTED_BY, default=reasons.STARTED_BY_DAILY
    )
    run_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)

    install_parser = commands.add_parser(
        "install-daily", help="sync every day at 06:30, even with the app closed"
    )
    install_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)

    commands.add_parser("remove-daily", help="turn the daily sync off")

    balances_parser = commands.add_parser(
        "balances", help="list each linked account's newest saved balance"
    )
    balances_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)

    check_parser = commands.add_parser(
        "simplefin-check-sample", help="check how a saved SimpleFIN reply is read"
    )
    check_parser.add_argument("file", type=Path)

    save_parser = commands.add_parser(
        "simplefin-save-sample", help="save the last 30 days from SimpleFIN as a file"
    )
    save_parser.add_argument(
        "--demo", action="store_true", help="ask SimpleFIN's demo, not your banks"
    )
    save_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)

    month_parser = commands.add_parser(
        "simplefin-check-month", help="compare a past month with its CSV rows"
    )
    month_parser.add_argument("month", type=_first_day_of_month, metavar="YYYY-MM")
    month_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    _add_enable_banking_commands(commands)
    return parser


def _add_enable_banking_commands(commands: argparse._SubParsersAction) -> None:
    """Describe the four Enable Banking commands.

    Args:
        commands: The parser's group of sub-commands, to add them to.
    """
    key_parser = commands.add_parser(
        "enable-banking-save-key", help="save the downloaded Enable Banking key"
    )
    key_parser.add_argument("file", type=Path)

    save_parser = commands.add_parser(
        "enable-banking-save-sample",
        help="save the last 30 days from Enable Banking as a file",
    )
    save_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)

    check_parser = commands.add_parser(
        "enable-banking-check-sample",
        help="check how a saved Enable Banking sample is read",
    )
    check_parser.add_argument("file", type=Path)

    month_parser = commands.add_parser(
        "enable-banking-check-month", help="compare a past month with its CSV rows"
    )
    month_parser.add_argument("month", type=_first_day_of_month, metavar="YYYY-MM")
    month_parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)


def _first_day_of_month(text: str) -> datetime.date:
    """Read a month written as `2026-11`, for argparse.

    Args:
        text: What was typed.

    Returns:
        The month's first day.

    Raises:
        ValueError: If it is not a month; argparse turns that into its usual
            "invalid value" message.
    """
    return datetime.datetime.strptime(text, "%Y-%m").date()


def _today() -> datetime.date:
    """Give today's date. A function of its own, so tests can fix the date."""
    return datetime.date.today()


def _report_lines(report: runner.SyncReport) -> list[str]:
    """Write the lines `run` prints for a finished run.

    Args:
        report: What `run_sync` returned.

    Returns:
        One line per account (by ID, never by name), then the request counts.
    """
    if report.already_running is not None:
        holder = report.already_running
        label = reasons.STARTED_BY_LABELS[holder.started_by]
        return [
            f"A sync is already running (started by {label} at"
            f" {reasons.format_local(holder.locked_at)})."
        ]

    lines = []
    for result in report.results:
        service_label = sync_rows.METHOD_LABELS[result.service]
        if result.load_result is not None:
            loaded = result.load_result
            detail = (
                f"{loaded.rows_added} added, {loaded.possible_duplicates} possible"
                f" duplicates, {loaded.pending_skipped} pending left out"
            )
            # Said only when it happened, so an ordinary line stays as it was.
            if loaded.left_out_as_deleted:
                detail += f", {loaded.left_out_as_deleted} left out as deleted"
        else:
            detail = reasons.describe(
                result.reason or "", service_label, result.try_again_after
            )
        start = f"account {result.account_id} | {service_label} | {result.outcome}"
        lines.append(f"{start} | {detail}")
    for service, count in report.requests_by_service.items():
        lines.append(f"requests: {sync_rows.METHOD_LABELS[service]} {count}")
    return lines


def _run_command(database_path: Path, started_by: str) -> int:
    """Do one sync and print what happened.

    Args:
        database_path: The SQLite file.
        started_by: `daily` or `button`.

    Returns:
        The exit code: 0 when the run finished or was refused as "already
        running"; 1 when an older version of the app made the database (no bank is
        asked for anything then), or after an unexpected error (only its type name is
        printed).
    """
    try:
        # Also brings the layout up to date, in case the job runs before the app has
        # been opened after an update.
        connection = db.open_or_create(database_path)
        try:
            report = runner.run_sync(connection, started_by)
        finally:
            connection.close()
    except migrations.OldDatabaseError as refusal:
        print(refusal)
        return EXIT_ERROR
    except Exception as error:
        print(f"Sync stopped: unexpected error ({type(error).__name__})")
        return EXIT_ERROR

    for line in _report_lines(report):
        print(line)
    return EXIT_OK


def _install_command(database_path: Path) -> int:
    """Install the daily job and tell the person what to check.

    Args:
        database_path: The database the job should sync into.

    Returns:
        The exit code (0).
    """
    python_binary = daily_job.install(database_path)
    print(f"Daily sync set up: {daily_job.job_file_path()}")
    print(
        f"It runs at {daily_job.DAILY_SYNC_HOUR:02d}:{daily_job.DAILY_SYNC_MINUTE:02d}"
        " each day (06:30), even when the app is closed."
    )
    print(
        "If macOS blocks it, allow this Python in System Settings > Privacy &"
        f" Security > Full Disk Access: {python_binary}"
    )
    return EXIT_OK


def _remove_command() -> int:
    """Turn the daily job off.

    Returns:
        The exit code (0).
    """
    daily_job.remove()
    print("Daily sync turned off.")
    return EXIT_OK


def _sample_account_line(position: int, part: simplefin_reply.ReplyAccount) -> str:
    """Write the line for one account of a saved reply.

    Args:
        position: The account's 1-based position in the reply.
        part: The account as it was read.

    Returns:
        Counts, dates and currency, or the problem phrase. No name or ID.
    """
    if part.refused:
        return f"account {position} | refused: {part.problem}"

    posted_dates = [row.txn_date for row in part.rows if row.is_posted]
    pending = len(part.rows) - len(posted_dates)
    dates = "no posted rows"
    if posted_dates:
        dates = f"posted {min(posted_dates)} to {max(posted_dates)}"
    counts = f"{len(part.rows)} rows, {pending} pending"
    return f"account {position} | {part.currency} | {counts} | {dates} | ok"


def _sample_snapshot_lines(snapshot: snapshots.AccountSnapshot | None) -> list[str]:
    """Write what the app made of one account's balance and holdings.

    Args:
        snapshot: What was read, or None when the account was not trusted.

    Returns:
        A line for the balance and one for the holdings: read or not, the date,
        a count, or the problem. Never an amount, a symbol or a name.
    """
    if snapshot is None:
        return []
    details = {problem.code: problem.detail for problem in snapshot.problems}
    balance = f"read, dated {snapshot.as_of_date}"
    if snapshots.BALANCE_UNREADABLE in details:
        balance = f"NOT READ: {details[snapshots.BALANCE_UNREADABLE]}"
    if snapshots.HOLDINGS_UNREADABLE in details:
        holdings = f"NOT READ: {details[snapshots.HOLDINGS_UNREADABLE]}"
    elif snapshot.holdings is None:
        holdings = "none sent"
    else:
        holdings = f"{len(snapshot.holdings)} read"
    return [f"  balance: {balance}", f"  holdings: {holdings}"]


def _sample_lines(text: str) -> list[str]:
    """Write everything `simplefin-check-sample` prints for one reply.

    Args:
        text: The saved reply's text.

    Returns:
        Three lines per account (its rows, balance and holdings), then a line
        per error code.

    Raises:
        simplefin_reply.ReplyError: If the reply is the wrong shape.
    """
    today = datetime.date.today()
    parts = simplefin_reply.read_reply(text, today).accounts.values()
    lines = []
    for position, part in enumerate(parts, start=1):
        lines.append(_sample_account_line(position, part))
        lines.extend(_sample_snapshot_lines(part.snapshot))
    codes = simplefin_reply.count_error_codes(text)
    for code, count in sorted(codes.items(), key=_code_sort_key):
        lines.append(f"errlist: {code} x {count}")
    return lines


def _code_sort_key(item: tuple[str, int]) -> tuple[bool, str]:
    """Sort error codes by name, with the unreadable ones last."""
    code = item[0]
    return code == simplefin_reply.UNREADABLE_CODE, code


def _check_sample_command(path: Path) -> int:
    """Read a saved reply and print what the app makes of it.

    Args:
        path: The saved reply file.

    Returns:
        The exit code: 0, or 1 when the file cannot be read.
    """
    try:
        lines = _sample_lines(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError:
        print("Could not open that file as text.")
        return EXIT_ERROR
    except simplefin_reply.ReplyError as error:
        print(error)
        return EXIT_ERROR

    for line in lines:
        print(line)
    return EXIT_OK


def _with_database(
    database_path: Path,
    action: Callable[[sqlite3.Connection], list[str]],
    describe_failure: Callable[[Exception], str] = simplefin.describe_failure,
) -> int:
    """Run one command with a database connection and print its lines.

    Args:
        database_path: The SQLite file (requests are counted in it).
        action: Does the work and returns the lines to print.
        describe_failure: Writes the sentence for an expected error. Each
            service has its own, so a message always names the right one.

    Returns:
        The exit code: 0, or 1 after an error. An expected error prints its
        fixed message; any other prints only its type name.
    """
    try:
        connection = db.open_or_create(database_path)
        try:
            lines = action(connection)
        finally:
            connection.close()
    except EXPECTED_ERRORS as error:
        print(describe_failure(error))
        return EXIT_ERROR
    except (_RefusedError, migrations.OldDatabaseError) as refusal:
        print(refusal)
        return EXIT_ERROR
    except Exception as error:
        print(f"Stopped: unexpected error ({type(error).__name__})")
        return EXIT_ERROR

    for line in lines:
        print(line)
    return EXIT_OK


class _RefusedError(Exception):
    """A command will not go ahead. Its message is safe to print."""


def _write_private_file(path: Path, text: str) -> None:
    """Create a new file only its owner can read, and write the text into it.

    Args:
        path: Where to create it. `O_EXCL` makes the system refuse if a file
            is already there, so nothing is ever overwritten.
        text: What to write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(path, flags, SAMPLE_FILE_MODE), "w") as file:
        file.write(text)


def _saved_lines(path: Path, reply: simplefin_reply.ReadReply) -> list[str]:
    """Write what `simplefin-save-sample` prints: the path and counts.

    Args:
        path: The new file.
        reply: The saved reply, read.

    Returns:
        The path, then one line per account.
    """
    lines = [f"Saved: {path}"]
    for position, part in enumerate(reply.accounts.values(), start=1):
        if part.refused:
            lines.append(f"account {position} | refused: {part.problem}")
            continue
        pending = sum(1 for row in part.rows if not row.is_posted)
        lines.append(f"account {position} | {len(part.rows)} rows, {pending} pending")
    return lines


def _save_sample(connection: sqlite3.Connection, demo: bool) -> list[str]:
    """Fetch the last 30 days and save the reply as a new file.

    Args:
        connection: An open connection from `db.connect()`.
        demo: True to ask SimpleFIN's demo instead of the real accounts.

    Returns:
        The lines to print.

    Raises:
        _RefusedError: If today's file already exists (checked before any request).
        simplefin_reply.ReplyError: If the reply is the wrong shape; nothing
            is saved then.
    """
    today = _today()
    name = DEMO_SAMPLE_FILE_NAME if demo else SAMPLE_FILE_NAME
    folder = DEMO_SAMPLE_FOLDER if demo else REAL_SAMPLE_FOLDER
    path = folder / name.format(day=today.isoformat())
    if path.exists():
        raise _RefusedError(f"{path} already exists. Move or delete it first.")

    secret_name = simplefin_setup.ACCESS_SECRET_NAME
    if demo:
        secret_name = simplefin_setup.DEMO_ACCESS_SECRET_NAME
    start = today - datetime.timedelta(days=SAMPLE_DAYS)
    text = simplefin.fetch_range(
        connection, start, None, records.PURPOSE_SAMPLE, secret_name
    )

    # Read it before saving it: a reply of the wrong shape is never stored.
    reply = simplefin_reply.read_reply(text, today)
    _write_private_file(path, text)
    return _saved_lines(path, reply)


def _balance_lines(connection: sqlite3.Connection) -> list[str]:
    """Write the newest saved balance of every linked account.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        One line per account: its name, the balance with its day and, when its
        signs are not proven, the mark saying so, and how many holdings.
    """
    account_links = links.list_links(connection)
    if not account_links:
        return ["No accounts are linked to a bank-data service."]

    balances = snapshots.latest_balances(connection)
    lines = []
    for link in account_links:
        balance = balances.get(link.account_id)
        if balance is None:
            lines.append(f"{link.account_name} | no balance saved yet")
            continue
        line = f"{link.account_name} | {snapshots.describe_balance(balance)}"
        if link.is_brokerage:
            count = balance.holding_count
            line += f" | holdings: {'none saved' if count is None else count}"
        lines.append(line)
    return lines


def _amount_text(cents: int, currency: str) -> str:
    """Write a total both ways: in cents, and as money."""
    return f"{cents} cents ({money.format_money(cents, currency)})"


def _month_line_texts(line: month_check.MonthCheckLine, service: str) -> list[str]:
    """Write the lines for one account of a month check.

    Args:
        line: The account's counts and totals.
        service: The service's label, such as "SimpleFIN".

    Returns:
        The account, then its figures, or why it could not be checked.
    """
    heading = f"account {line.account_id} | {line.account_name}"
    if line.refused is not None:
        reason = reasons.describe(line.refused, service, None)
        return [heading, f"  not checked: {reason}"]

    csv_total = _amount_text(line.csv_total_cents, line.currency)
    synced_total = _amount_text(line.synced_total_cents, line.currency)
    difference = _amount_text(
        line.synced_total_cents - line.csv_total_cents, line.currency
    )
    # Pad each label to one width, so the figures stand under each other.
    width = max(MONTH_LABEL_WIDTH, len(service) + len(":  "))
    signs = f"{line.sign_agreeing} agreeing, {line.sign_disagreeing} disagreeing"
    return [
        heading,
        f"  {'CSV:':<{width}}{line.csv_count} rows, {csv_total}",
        f"  {service + ':':<{width}}{line.synced_count} rows, {synced_total}",
        f"  {'difference:':<{width}}{difference}",
        f"  would be new: {line.would_be_new}",
        f"  sign pairs: {signs}",
    ]


def _check_month(
    connection: sqlite3.Connection, first: datetime.date, service: str
) -> list[str]:
    """Run the month check and write what it found.

    Args:
        connection: An open connection from `db.connect()`.
        first: The month's first day.
        service: The service word, such as `simplefin`.

    Returns:
        The lines to print.

    Raises:
        _RefusedError: If the month has not ended yet.
    """
    today = _today()
    _first, last = month_check.month_bounds(first.year, first.month)
    if last >= today:
        raise _RefusedError("That month has not ended yet. Pick a month that is over.")

    label = sync_rows.METHOD_LABELS[service]
    lines = []
    if (today - last).days > HISTORY_NOTE_AFTER_DAYS:
        lines.append(HISTORY_DEPTH_NOTE.format(service=label))
    checked = month_check.check_month(
        connection, first.year, first.month, service=service
    )
    if not checked:
        lines.append(f"No accounts are linked to {label}.")
    for line in checked:
        lines.extend(_month_line_texts(line, label))
    return lines


def _save_key_command(path: Path) -> int:
    """Ask for the application ID, then save it with the downloaded key.

    Args:
        path: The downloaded key file. It is read, never moved or deleted.

    Returns:
        The exit code: 0, or 1 when nothing was saved.
    """
    # `getpass` reads a line without showing it, so it is not left on screen.
    application_id = getpass.getpass(APPLICATION_ID_PROMPT)
    try:
        enable_banking_setup.save_key(application_id, path)
    except (
        enable_banking_setup.SetupError,
        credentials.SecretFileError,
        credentials.UnsafeSecretError,
    ) as error:
        # Each has a fixed message without the ID or any of the file's text.
        print(error)
        return EXIT_ERROR

    for line in KEY_SAVED_LINES:
        print(line.format(path=path))
    return EXIT_OK


def _save_enable_banking_sample(connection: sqlite3.Connection) -> list[str]:
    """Fetch the last 30 days from Enable Banking and save them as a new file.

    Args:
        connection: An open connection from `db.connect()`.

    Returns:
        The lines to print: the path, then what the check makes of it.

    Raises:
        _RefusedError: If today's file already exists (checked before any
            request), no permission is running, or nothing arrived.
    """
    today = _today()
    path = enable_banking_sample.sample_path(REAL_SAMPLE_FOLDER, today)
    if path.exists():
        raise _RefusedError(f"{path} already exists. Move or delete it first.")
    try:
        text = enable_banking_sample.fetch_sample(connection, today)
    except enable_banking_sample.SampleError as error:
        raise _RefusedError(str(error)) from None
    _write_private_file(path, text)
    return [f"Saved: {path}", *enable_banking_sample.check_lines(text, today)]


def _check_enable_banking_sample_command(path: Path) -> int:
    """Read a saved Enable Banking sample and print what the app makes of it.

    Args:
        path: The sample file.

    Returns:
        The exit code: 0, or 1 when the file cannot be read.
    """
    try:
        text = path.read_text(encoding="utf-8")
        lines = enable_banking_sample.check_lines(text, _today())
    except OSError, UnicodeDecodeError:
        print("Could not open that file as text.")
        return EXIT_ERROR
    except enable_banking_sample.SampleError as error:
        print(error)
        return EXIT_ERROR
    for line in lines:
        print(line)
    return EXIT_OK


def _enable_banking_command(arguments: argparse.Namespace) -> int:
    """Run one of the four Enable Banking commands.

    Args:
        arguments: The parsed command line.

    Returns:
        The exit code.
    """
    if arguments.command == "enable-banking-save-key":
        return _save_key_command(arguments.file)
    if arguments.command == "enable-banking-check-sample":
        return _check_enable_banking_sample_command(arguments.file)
    if arguments.command == "enable-banking-save-sample":
        action = _save_enable_banking_sample
    else:

        def action(connection: sqlite3.Connection) -> list[str]:
            """Check the chosen month."""
            return _check_month(
                connection, arguments.month, sync_rows.METHOD_ENABLE_BANKING
            )

    return _with_database(arguments.database, action, enable_banking.describe_failure)


def main(argv: list[str] | None = None) -> int:
    """Run the command line.

    Args:
        argv: The arguments (without the program name), or None for the real
            command line.

    Returns:
        The exit code.
    """
    arguments = build_parser().parse_args(argv)
    if arguments.command == "run":
        return _run_command(arguments.database, arguments.started_by)
    if arguments.command == "install-daily":
        return _install_command(arguments.database)
    if arguments.command == "balances":
        return _with_database(arguments.database, _balance_lines)
    if arguments.command == "simplefin-check-sample":
        return _check_sample_command(arguments.file)
    if arguments.command == "simplefin-save-sample":
        return _with_database(
            arguments.database,
            lambda connection: _save_sample(connection, arguments.demo),
        )
    if arguments.command == "simplefin-check-month":
        return _with_database(
            arguments.database,
            lambda connection: _check_month(
                connection, arguments.month, sync_rows.METHOD_SIMPLEFIN
            ),
        )
    if arguments.command.startswith("enable-banking-"):
        return _enable_banking_command(arguments)
    return _remove_command()


if __name__ == "__main__":
    sys.exit(main())
