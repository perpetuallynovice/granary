"""Tests that a kept answer is used only while nothing has changed.

The rule that matters most: an old figure is never shown. So the second half changes a
database in every way the household can and asks the same question again.

All data is invented.
"""

import datetime
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pandas as pd
import pytest
from conftest import capital_one_card_file, copy_of, store_rates

from finance import (
    backup,
    category_changes,
    db,
    kept_results,
    queries,
    records,
    refund_links,
    rules,
    settings,
    uploads,
)
from finance.kept_results import ChangeWatcher, KeptResults
from finance.queries import Filters

MARCH = datetime.date(2025, 3, 12)
APRIL = datetime.date(2025, 4, 2)
SPRING = Filters(datetime.date(2025, 3, 1), datetime.date(2025, 4, 30))


@pytest.fixture
def path(tmp_path: Path, empty_template: sqlite3.Connection) -> Path:
    """An invented database with a purchase, a refund and a row in euros."""
    database_path = tmp_path / "kept.db"
    connection = copy_of(empty_template, database_path)
    card = records.add_account(
        connection, "Card", "Test Bank", "p1", "USD", account_type="credit_card"
    )
    euro_card = records.add_account(
        connection, "Euro Card", "Test Bank", "p2", "EUR", account_type="credit_card"
    )
    records.add_transaction(connection, card, MARCH, -12000, "USD", "SHOES")
    records.add_transaction(connection, card, APRIL, 4000, "USD", "SHOES")
    records.add_transaction(connection, euro_card, APRIL, -1000, "EUR", "BROT")
    # Money into checking is income, unless its category is a refund category.
    checking = records.add_account(
        connection, "Checking", "Test Bank", "p1", "USD", account_type="checking"
    )
    row = records.add_transaction(connection, checking, APRIL, 500, "USD", "CASHBACK")
    records.set_override(connection, row, category="gifts")
    # An account that takes uploads.
    records.add_account(
        connection, "Upload Card", "Capital One", "p1", "USD", "capital_one_card"
    )
    connection.close()
    return database_path


@pytest.fixture
def watcher(path: Path) -> Iterator[ChangeWatcher]:
    """A watcher on that database."""
    new_watcher = ChangeWatcher(path)
    yield new_watcher
    new_watcher.close()


@pytest.fixture
def kept(watcher: ChangeWatcher) -> KeptResults:
    """Nothing kept yet."""
    return KeptResults(watcher)


class Counter:
    """A question that counts how often it was really asked."""

    def __init__(self) -> None:
        """Start at zero."""
        self.times = 0

    def __call__(self) -> int:
        """Answer with how often it was asked, this time included."""
        self.times += 1
        return self.times


def save_something(path: Path, note: str = "changed") -> None:
    """Helper: save a change through a connection of its own."""
    connection = db.connect(path)
    records.set_override(connection, 1, notes=note)
    connection.close()


# --- Keeping -----------------------------------------------------------------------


def test_the_same_question_is_read_once(kept: KeptResults) -> None:
    """Check: the second answer comes from memory; another key is read."""
    question = Counter()

    assert [kept.get("a", question), kept.get("a", question)] == [1, 1]
    assert kept.get("b", question) == 2


def test_another_day_is_another_question(kept: KeptResults) -> None:
    """Check: with today's date in the key, midnight makes the answer new."""
    question = Counter()
    kept.get(("map", datetime.date(2026, 12, 31)), question)

    assert kept.get(("map", datetime.date(2027, 1, 1)), question) == 2


def test_threads_that_ask_together_read_once(kept: KeptResults) -> None:
    """Check: the second thread waits for the first one's answer."""
    started, go_on = threading.Event(), threading.Event()
    question = Counter()
    answers = []

    def slow_question() -> int:
        """Answer only when the test says so."""
        started.set()
        assert go_on.wait(timeout=10)
        return question()

    def ask() -> None:
        """Ask in a thread."""
        answers.append(kept.get("a", slow_question))

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for thread in threads:
        thread.start()
    assert started.wait(timeout=10)
    go_on.set()
    for thread in threads:
        thread.join(timeout=10)

    assert answers == [1, 1, 1, 1]
    # And no lock is left behind.
    assert kept._turns == {}


def test_an_error_is_not_kept(kept: KeptResults) -> None:
    """Check: the caller sees the error, and the next request tries again."""

    def fail() -> int:
        """Fail like a busy database."""
        raise sqlite3.OperationalError("database is locked")

    with pytest.raises(sqlite3.OperationalError):
        kept.get("a", fail)

    assert len(kept) == 0
    assert kept.get("a", lambda: 7) == 7


def test_only_so_many_answers_are_kept(watcher: ChangeWatcher) -> None:
    """Check: the one unused for the longest time goes first."""
    kept = KeptResults(watcher, most=2)
    question = Counter()
    for key in ("a", "b", "a", "c"):
        kept.get(key, question)

    assert len(kept) == 2
    assert kept.get("a", question) == 1
    assert kept.get("b", question) == 4


def test_a_caller_cannot_change_what_is_kept(kept: KeptResults) -> None:
    """Check: a table, a list of rows and a dict all come as copies."""
    for key, answer in (
        ("table", pd.DataFrame({"cents": [1]})),
        ("rows", [{"cents": 1}]),
        ("dict", {"cents": [1]}),
    ):
        # Spoil the first answer (which was just read) and the second (kept) one.
        for _ in range(2):
            given = kept.get(key, lambda answer=answer: answer)
            if key == "table":
                given.loc[0, "cents"] = 99
            elif key == "rows":
                given[0]["cents"] = 99
            else:
                given["cents"].append(99)
        last = kept.get(key, lambda: None)
        assert str(last) == str(answer)
        assert "99" not in str(last)


# --- Noticing ----------------------------------------------------------------------


def test_nothing_happens_and_the_state_stays(watcher: ChangeWatcher, path) -> None:
    """Check: reading is not a change."""
    before = watcher.state()
    connection = db.connect(path)
    queries.get_monthly_figures(connection, SPRING)
    connection.close()

    assert watcher.state() == before


def test_a_change_during_the_read_is_not_missed(kept: KeptResults, path: Path) -> None:
    """Check: the answer read during a change does not count later."""
    question = Counter()

    def read_while_something_is_saved() -> int:
        """Answer, but only after somebody else saved a change."""
        answer = question()
        save_something(path)
        return answer

    assert kept.get("a", read_while_something_is_saved) == 1
    assert kept.get("a", question) == 2


def test_without_a_state_nothing_is_kept(tmp_path: Path) -> None:
    """Check: when the file cannot be asked, every request reads."""
    kept = KeptResults(ChangeWatcher(tmp_path / "missing.db"))
    question = Counter()

    assert [kept.get("a", question), kept.get("a", question)] == [1, 2]
    assert len(kept) == 0


def test_clear_forgets_everything(kept: KeptResults) -> None:
    """Check: after `clear` the question is asked again."""
    question = Counter()
    kept.get("a", question)
    kept.clear()

    assert kept.get("a", question) == 2


# --- Every way the data can change -------------------------------------------------


def figures(path: Path) -> list[dict]:
    """Helper: the spending per category, read from the file now."""
    connection = db.connect(path)
    try:
        frame = queries.get_spending_by_category(connection, SPRING)
        months = queries.get_monthly_figures(connection, SPRING)
    finally:
        connection.close()
    return frame.to_dict("records") + months.to_dict("records")


def change_a_category(connection: sqlite3.Connection, _path: Path) -> None:
    """File a row by hand."""
    records.set_override(connection, 1, category="food")


def add_a_rule(connection: sqlite3.Connection, _path: Path) -> None:
    """Add a rule that decides two rows."""
    rules.add_rule(connection, "SHOES", "shopping")


def rename_a_category(connection: sqlite3.Connection, _path: Path) -> None:
    """Rename a category, as the Categories page does."""
    category_changes.rename_category(connection, "gifts", "presents")
    settings.set_refund_categories(connection, ["presents"])


def change_a_setting(connection: sqlite3.Connection, _path: Path) -> None:
    """Say on the Settings page that "gifts" holds refunds."""
    settings.set_refund_categories(connection, ["gifts"])


def link_a_refund(connection: sqlite3.Connection, _path: Path) -> None:
    """Link the refund to its purchase, which moves it to another month."""
    refund_links.link(connection, (2, None), (1, None))


def add_a_rate(connection: sqlite3.Connection, _path: Path) -> None:
    """Store the rate the euro row was waiting for."""
    store_rates(connection, {("2025-04-02", "USD"): 1_100_000})


def upload_a_file(connection: sqlite3.Connection, _path: Path) -> None:
    """Load a bank file with one new row."""
    account = connection.execute(
        "SELECT account_id FROM accounts WHERE name = 'Upload Card'"
    ).fetchone()["account_id"]
    file = capital_one_card_file([("2025-04-10", "NEW SHOP", "12.34", "")])
    uploads.load_upload(connection, account, "bank.csv", file)


def save_in_another_program(_connection: sqlite3.Connection, path: Path) -> None:
    """Save a row from a separate Python program, as the timed bank sync does."""
    program = (
        "import datetime, sys\n"
        "from finance import db, records\n"
        "connection = db.connect(sys.argv[1])\n"
        "day = datetime.date(2025, 4, 20)\n"
        "records.add_transaction(connection, 1, day, -777, 'USD', 'SYNCED')\n"
        "connection.close()\n"
    )
    project = Path(kept_results.__file__).parent.parent
    subprocess.run([sys.executable, "-c", program, str(path)], check=True, cwd=project)


def restore_a_backup(connection: sqlite3.Connection, path: Path) -> None:
    """Go back to a backup, with the app's own restore."""
    backup.restore(path.parent / "older.db", path, path.parent / "safety")


def replace_the_file(connection: sqlite3.Connection, path: Path) -> None:
    """Move another file to its place: the same name, but a new file."""
    connection.close()
    replacement = path.parent / "replacement.db"
    shutil.copyfile(path.parent / "older.db", replacement)
    for ending in ("-wal", "-shm"):
        path.with_name(path.name + ending).unlink(missing_ok=True)
    os.replace(replacement, path)


def copy_over_the_file(connection: sqlite3.Connection, path: Path) -> None:
    """Copy another file's contents over it, as `cp` in Terminal does.

    The constitution forbids this for backups, but an old figure must not follow it.
    """
    connection.close()
    path.write_bytes((path.parent / "older.db").read_bytes())


WAYS_TO_CHANGE = [
    change_a_category,
    add_a_rule,
    rename_a_category,
    change_a_setting,
    link_a_refund,
    add_a_rate,
    upload_a_file,
    save_in_another_program,
    restore_a_backup,
    replace_the_file,
    copy_over_the_file,
]


def make_an_older_file(path: Path) -> None:
    """Helper: a backup that has one purchase less than the database."""
    older = path.parent / "older.db"
    with sqlite3.connect(path) as source, sqlite3.connect(older) as target:
        source.backup(target)
        target.execute("DELETE FROM transactions WHERE transaction_id = 3")
        target.execute(
            "UPDATE transactions SET amount_cents = -5 WHERE amount_cents < 0"
        )
    source.close()
    target.close()


@pytest.mark.parametrize("change", WAYS_TO_CHANGE)
def test_no_old_figure_after_a_change(
    kept: KeptResults, path: Path, change: Callable
) -> None:
    """Check: after each kind of change the new figures are given."""
    make_an_older_file(path)
    before = kept.get("figures", lambda: figures(path))
    # They really are kept: asking again does not read.
    assert kept.get("figures", lambda: pytest.fail("read again")) == before

    connection = db.connect(path)
    change(connection, path)
    connection.close()

    after = kept.get("figures", lambda: figures(path))
    assert after == figures(path)
    assert after != before
