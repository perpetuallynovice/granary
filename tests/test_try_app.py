"""Tests for `tools/try_app.py`, which opens the app on invented data.

The script changes things that hold for a whole Python process (it refuses connections
for good), so it runs in a process of its own here.
"""

import subprocess
import sys
from pathlib import Path

from tools import try_app

PROJECT = Path(__file__).resolve().parent.parent

# What runs in place of the wait for Ctrl+C: it looks around while the app is open.
LOOK_AROUND = """
import socket, sys, threading, urllib.request
from app import database
from finance import credentials, db, real_database, sample_data, web
from tools import try_app

def look():
    path = database._database_path
    assert not real_database.is_real_database(path)
    assert path.parent == credentials.SECRETS_FOLDER.parent
    assert not credentials.SECRETS_FOLDER.exists()
    connection = db.connect(path)
    banks = connection.execute("SELECT DISTINCT bank FROM accounts").fetchall()
    connection.close()
    assert [row[0] for row in banks] == [sample_data.SAMPLE_BANK]
    assert not [one.name for one in threading.enumerate() if "sync" in one.name.lower()]
    with socket.socket() as plain:
        plain.settimeout(1)
        try:
            plain.connect(("192.0.2.1", 443))
        except ConnectionRefusedError as refused:
            print("REFUSED", refused)
    # A lookup shows its usual message, as without internet.
    try:
        web.download_text("https://example.invalid/")
    except web.FETCH_ERRORS as refused:
        print("LOOKUP", refused)
    print("FOLDER", path.parent)
    raise KeyboardInterrupt

sys.exit(try_app.main([], look))
"""


def test_it_opens_only_invented_data_and_leaves_nothing() -> None:
    """Check: no real database, no secrets, no outside connection, no files left."""
    done = subprocess.run(
        [sys.executable, "-c", LOOK_AROUND],
        cwd=PROJECT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "Open http://127.0.0.1:" in done.stdout
    assert "REFUSED trying the app never uses the internet" in done.stdout
    assert "LOOKUP" in done.stdout
    assert done.stdout.count("never uses the internet") == 2
    assert "Stopped. The invented data is gone." in done.stdout
    [folder] = [
        line.removeprefix("FOLDER ")
        for line in done.stdout.splitlines()
        if line.startswith("FOLDER ")
    ]
    assert not Path(folder).exists()


def test_no_database_can_be_named(capsys) -> None:
    """Check: anything typed after the command is refused, and nothing opens."""
    for typed in (["--database", "x.db"], ["x.db"], ["--help"]):
        assert try_app.main(typed, lambda: None) == 2
    assert try_app.NO_OPTIONS_MESSAGE in capsys.readouterr().err
