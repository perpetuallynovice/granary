"""Tests for saving and checking an Enable Banking sample.

Every reply is invented. What matters most: the saved file is private, and the
check prints counts and fixed words, never anything out of the reply.
"""

import datetime
import json
import sqlite3
from pathlib import Path

import enable_banking_replies as replies
import pytest
from conftest import copy_of

from finance.sync import __main__ as sync_cli
from finance.sync import consents, enable_banking_sample
from finance.sync.consents import ConsentAccount

TODAY = datetime.date(2026, 12, 18)
FILE_NAME = "enable_banking_2026-12-18.json"

# Texts of the invented replies that must never be printed.
PRIVATE = (
    replies.HOLDER_NAME,
    replies.INVENTED_IBAN,
    replies.ACCOUNT_HASH,
    "Invented note",
    "INVENTED SHOP",
    "Invented balance name",
    "ref-1",
    "uid-1",
    "changes-every-time",
    "12.34",
    "1234.56",
    "Girokonto",
)


def sample(
    rows: list[str] | None = None, balances: str | None = None, **changes: object
) -> str:
    """Helper: the text of a sample file with one invented account."""
    entry = {
        "number": 1,
        "currency": "EUR",
        "kind": "CACC",
        "balances": balances or replies.balances_reply(replies.balance()),
        "balances_problem": None,
        "transactions": [replies.page(replies.entry())] if rows is None else rows,
        "transactions_problem": None,
        **changes,
    }
    return json.dumps({"service": "enable_banking", "accounts": [entry]})


def check(text: str) -> list[str]:
    """Helper: check a sample and make sure nothing private is in the lines."""
    lines = enable_banking_sample.check_lines(text, TODAY)
    for private in PRIVATE:
        assert private not in "\n".join(lines)
    return lines


def test_a_good_account_is_described_in_counts() -> None:
    """Check: contracts, every line of the check."""
    card_note = ("2026-12-08T14:32 Debitk.1",)
    first = replies.page(
        replies.entry("a"), replies.entry("b", note=card_note), marker="m"
    )
    second = replies.page(
        replies.entry("c", transaction_date="2026-12-09"),
        replies.entry(None, status="PDNG"),
        replies.entry("d", status="RJCT"),
        replies.entry("e", amount="0.00"),
        replies.entry(
            "f",
            note=("2026-12-04T09:05 Debitk.1",),
            bank_transaction_code={"description": "Invented note"},
        ),
    )
    balances = replies.balances_reply(
        replies.balance("CLBD"), replies.balance("ITAV", reference_date=None)
    )
    assert check(sample([first, second], balances)) == [
        "account 1 | EUR | CACC",
        "  rows: BOOK 5, PDNG 1, RJCT 1",
        "  booked rows of 0.00 (left out, as from the CSV): 1",
        "  booked rows without a lasting reference: 0",
        "  amounts with a sign of their own: 0",
        "  booked rows dated: 2026-12-04 to 2026-12-10",
        "  dates taken from: booking date 2, purchase time in the note 2",
        "  notes that start with a purchase time: on card payments 1,"
        " on other payments 1",
        "  card payments without a purchase time: 2",
        "  most days from a purchase time to its booking: on card payments 2,"
        " on other payments 6",
        "  transaction day is not the booking day: on card payments 1",
        "  result: ok, 4 rows would be read",
        "  balances: CLBD with a date, ITAV without a date",
        "  balance: ok, dated 2026-12-17",
    ]


def test_missing_references_are_counted_and_the_refusal_is_named() -> None:
    """Check: the line says a sync would refuse the rows."""
    page = replies.page(replies.entry(None), replies.entry("a"), replies.entry(""))
    lines = check(sample([page]))
    assert (
        "  booked rows without a lasting reference: 2"
        " (a sync would refuse this account's rows)"
    ) in lines
    [result] = [line for line in lines if line.startswith("  result:")]
    assert "REFUSED" in result
    assert "no lasting reference number" in result


def test_every_kind_of_bad_row_is_counted_not_only_the_first() -> None:
    """Check: enough to correct the reader from, with no value in it."""
    page = replies.page(
        replies.entry("a", amount="-12.34"),
        replies.entry("b", amount="-99.00"),
        replies.entry("c", status=replies.HOLDER_NAME),
        "not an object",
    )
    lines = check(sample([page]))
    assert "  rows: (unreadable) 2, BOOK 2" in lines
    assert "  amounts with a sign of their own: 2" in lines
    assert "  unreadable: has an amount with its own minus sign x 2" in lines
    assert "  unreadable: has a status the app does not know x 1" in lines


def test_an_unknown_balance_kind_is_not_quoted() -> None:
    """Check: only the service's four-letter codes are printed."""
    balances = replies.balances_reply(replies.balance(replies.HOLDER_NAME))
    lines = check(sample(balances=balances))
    assert "  balances: (unreadable) with a date" in lines
    assert "  balance: NOT READ: no booked balance was sent" in lines


def test_a_part_that_was_not_fetched_says_why() -> None:
    """Check: a reason saved in the file becomes the app's own sentence."""
    lines = check(sample(rows=[], transactions_problem="bank_try_later"))
    assert "could not read this account just now" in lines[1]

    text = json.loads(sample(rows=[], transactions_problem=replies.HOLDER_NAME))
    text["accounts"][0]["balances"] = None
    text["accounts"][0]["balances_problem"] = "bank_pause"
    lines = check(json.dumps(text))
    assert lines[1] == "  rows: not fetched: no reason was saved"
    assert "wants a pause" in lines[2]


def test_pages_and_balances_of_the_wrong_shape_are_named() -> None:
    """Check: no crash, and the account's other half is still described."""
    lines = check(sample(["INVENTED HOLDER NAME"], '{"balances": 5}'))
    assert lines[1].startswith("  rows: REFUSED: ")
    assert lines[2].startswith("  balances: REFUSED: ")


@pytest.mark.parametrize(
    "text", ["", "INVENTED HOLDER NAME", "[]", '{"accounts": 1}', '{"accounts": [{}]}']
)
def test_any_other_file_is_refused(text: str) -> None:
    """Check: one fixed message, nothing attached."""
    with pytest.raises(enable_banking_sample.SampleError) as caught:
        check(text)
    assert str(caught.value) == enable_banking_sample.NOT_A_SAMPLE_MESSAGE
    assert caught.value.__context__ is None


# --- the commands ---------------------------------------------------------------


@pytest.fixture
def database(
    tmp_path: Path, empty_template: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, sqlite3.Connection]:
    """A database file with a key saved and the sample folder moved away."""
    replies.save_invented_key(monkeypatch, tmp_path)
    monkeypatch.setattr(sync_cli, "REAL_SAMPLE_FOLDER", tmp_path / "bank-files")
    monkeypatch.setattr(sync_cli, "_today", lambda: TODAY)
    path = tmp_path / "cli.db"
    return path, copy_of(empty_template, path)


def give_consent(connection: sqlite3.Connection, bank: str = "Bank", end: int = 90):
    """Helper: a permission for one account; `end` is in days from now."""
    now = datetime.datetime.now().astimezone()
    return consents.save_consent(
        connection,
        bank,
        "DE",
        now + datetime.timedelta(days=end),
        [ConsentAccount(replies.ACCOUNT_HASH, "uid-1", "Girokonto", "EUR", "CACC")],
        now,
    )


def run(path: Path) -> int:
    """Helper: run the save command."""
    return sync_cli.main(["enable-banking-save-sample", "--database", str(path)])


def test_save_sample_keeps_the_replies_as_they_came(
    database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: a private file, every page, and counts on screen."""
    path, connection = database
    give_consent(connection)
    pages = [replies.page(replies.entry("a"), marker="m"), replies.page()]
    balances = replies.balances_reply(replies.balance())
    fake = replies.FakeBank({"/balances": balances, "/transactions": list(pages)})
    replies.use_bank(monkeypatch, fake)

    assert run(path) == 0

    saved = tmp_path / "bank-files" / FILE_NAME
    assert saved.stat().st_mode & 0o777 == 0o600
    [entry] = json.loads(saved.read_text())["accounts"]
    assert entry["transactions"] == pages
    assert entry["balances"] == balances
    assert fake.requests[1].query["date_from"] == "2026-11-18"
    output = capsys.readouterr().out
    assert output.startswith(f"Saved: {saved}\naccount 1 | EUR | CACC\n")
    for private in PRIVATE:
        assert private not in output

    # The same file again, through the check command.
    assert sync_cli.main(["enable-banking-check-sample", str(saved)]) == 0
    assert capsys.readouterr().out == output.partition("\n")[2]

    stored = connection.execute("SELECT DISTINCT purpose FROM sync_requests").fetchall()
    assert [row["purpose"] for row in stored] == ["sample"]
    assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


def test_save_sample_never_overwrites(
    database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: refused before anything is sent."""
    path, connection = database
    give_consent(connection)
    existing = tmp_path / "bank-files" / FILE_NAME
    existing.parent.mkdir()
    existing.write_text("earlier")
    fake = replies.use_bank(monkeypatch, replies.FakeBank({}))

    assert run(path) == 1
    assert "already exists" in capsys.readouterr().out
    assert existing.read_text() == "earlier"
    assert fake.requests == []


@pytest.mark.parametrize("end", [None, -1])
def test_save_sample_needs_a_running_permission(
    database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    end: int | None,
) -> None:
    """Check: none at all, or one that has ended; nothing is sent or saved."""
    path, connection = database
    if end is not None:
        give_consent(connection, end=end)
    fake = replies.use_bank(monkeypatch, replies.FakeBank({}))

    assert run(path) == 1
    assert "No bank permission is running" in capsys.readouterr().out
    assert fake.requests == []
    assert not (tmp_path / "bank-files").exists()


def test_save_sample_saves_nothing_when_nothing_arrives(
    database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: an empty file would only look like a sample."""
    path, connection = database
    give_consent(connection)
    broken = replies.service_error("ASPSP_ERROR")
    replies.use_bank(
        monkeypatch, replies.FakeBank({"/balances": broken, "/transactions": broken})
    )
    assert run(path) == 1
    assert "Nothing was saved" in capsys.readouterr().out
    assert not (tmp_path / "bank-files").exists()


def test_save_sample_without_a_key_names_enable_banking(
    database: tuple[Path, sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check: the sentence is about the right service."""
    path, _ = database
    replies.use_secrets_folder(monkeypatch, tmp_path / "empty")
    assert run(path) == 1
    assert capsys.readouterr().out == "Enable Banking is not set up yet.\n"


def test_check_sample_refuses_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: exit code 1 with a fixed sentence."""
    missing = str(tmp_path / "missing.json")
    assert sync_cli.main(["enable-banking-check-sample", missing]) == 1
    assert "Could not open" in capsys.readouterr().out


def test_check_month_says_when_nothing_is_linked(
    database: tuple[Path, sqlite3.Connection], capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: the command reaches the check with the right service."""
    path, _ = database
    arguments = ["enable-banking-check-month", "2026-11", "--database", str(path)]
    assert sync_cli.main(arguments) == 0
    assert capsys.readouterr().out == "No accounts are linked to Enable Banking.\n"
