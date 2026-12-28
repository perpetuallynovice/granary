"""Tests that no secret can be committed, and that secrets stay in their lane.

Two kinds of guard:

1. A scan of every file git tracks for a private-key header and for an address
   with a password inside it. It works on invented text only.
2. Rules about WHERE code may touch secrets: only `finance/web.py` may reveal
   one, only `finance/credentials.py` may open the secrets folder, and the MCP
   server may reach neither credentials nor sync code.

The patterns are built from pieces so this file never matches itself.
"""

import re
import subprocess
from pathlib import Path

import pytest

from finance import app_name

PROJECT_FOLDER = Path(__file__).resolve().parent.parent

# A private key file starts with "-----BEGIN ... PRIVATE KEY-----".
PRIVATE_KEY_PATTERN = re.compile(
    "-----" + "BEGIN" + r"[A-Z ]*" + "PRIVATE" + " KEY-----"
)

# An address with a password: "https://" then name:password@host. (This
# comment splits the example so the file never matches itself.) Addresses on the
# reserved `.invalid` top-level name can never exist, so the tests and
# documents use them for invented examples; those are not secrets.
ADDRESS_WITH_PASSWORD_PATTERN = re.compile(
    r"https?://[^\s/:@]+:[^\s/@]+@(?![^\s/]*\.invalid\b)"
)

CODE_FOLDERS = ("finance", "app", "mcp_server")


def find_secrets_in_text(text: str) -> list[str]:
    """Helper: name each kind of secret found in some text."""
    problems = []
    if PRIVATE_KEY_PATTERN.search(text):
        problems.append("private key")
    if ADDRESS_WITH_PASSWORD_PATTERN.search(text):
        problems.append("address with a password")
    return problems


def tracked_files() -> list[Path]:
    """Helper: every file git tracks; skip the test if git cannot say."""
    try:
        listing = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=PROJECT_FOLDER,
            capture_output=True,
            check=True,
        ).stdout
    except OSError, subprocess.CalledProcessError:
        pytest.skip("git is not available or this is not a git folder")
    names = [name for name in listing.decode("utf-8").split("\0") if name]
    return [PROJECT_FOLDER / name for name in names]


def read_text_or_none(path: Path) -> str | None:
    """Helper: a file's text, or None when it is missing or not UTF-8 text."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def python_files_in_code_folders() -> list[Path]:
    """Helper: every `.py` file under finance/, app/ and mcp_server/."""
    found: list[Path] = []
    for folder in CODE_FOLDERS:
        found.extend(sorted((PROJECT_FOLDER / folder).rglob("*.py")))
    return found


def files_containing(pattern: re.Pattern[str], allowed: set[str]) -> list[str]:
    """Helper: code files (not in `allowed`) whose text matches the pattern."""
    offenders = []
    for path in python_files_in_code_folders():
        relative = path.relative_to(PROJECT_FOLDER).as_posix()
        text = read_text_or_none(path)
        if text is not None and pattern.search(text) and relative not in allowed:
            offenders.append(relative)
    return offenders


def test_no_tracked_file_holds_a_key_or_an_address_with_a_password() -> None:
    """Check: nothing git tracks looks like a private key or a password address."""
    offenders = []
    for path in tracked_files():
        text = read_text_or_none(path)
        if text is None:
            continue
        for problem in find_secrets_in_text(text):
            offenders.append(f"{path.relative_to(PROJECT_FOLDER)}: {problem}")
    assert offenders == []


def test_the_scanner_finds_a_planted_key_and_a_planted_address(
    tmp_path: Path,
) -> None:
    """Check: each kind of secret is reported; invented `.invalid` ones are not."""
    key_file = tmp_path / "key.txt"
    key_file.write_text("-----" + "BEGIN" + " RSA PRIVATE" + " KEY-----\nabc\n")
    address_file = tmp_path / "address.txt"
    address_file.write_text("https://" + "someone:hunter2" + "@bridge.example.net/x\n")
    invented_file = tmp_path / "invented.txt"
    invented_file.write_text(
        "https://" + "user:invented-password" + "@bank.invalid/x\n"
    )

    assert find_secrets_in_text(key_file.read_text()) == ["private key"]
    assert find_secrets_in_text(address_file.read_text()) == ["address with a password"]
    assert find_secrets_in_text(invented_file.read_text()) == []


def test_only_web_py_reveals_a_secret() -> None:
    """Check: the text `.reveal(` appears in no code file except finance/web.py."""
    offenders = files_containing(re.compile(r"\.reveal\("), {"finance/web.py"})
    assert offenders == []


def test_only_credentials_py_knows_the_secrets_folder() -> None:
    """Check: the folder's name and its constant appear only where they belong."""
    # The folder name counts only when it is a path part (not in the daily job's
    # label, which has a letter before the dot).
    folder_name = re.escape(app_name.SECRETS_FOLDER_NAME)
    folder_pattern = re.compile(rf"(?<![A-Za-z0-9-]){folder_name}|SECRETS_FOLDER")
    offenders = files_containing(
        folder_pattern, {"finance/credentials.py", "finance/app_name.py"}
    )
    assert offenders == []


def test_the_mcp_server_cannot_reach_credentials_or_sync_code() -> None:
    """Check: nothing under mcp_server/ imports finance.credentials or finance.sync."""
    import_pattern = re.compile(
        r"^\s*(from|import)\s+finance(\.|\s+import\s+)(credentials|sync)\b",
        re.MULTILINE,
    )
    offenders = []
    for path in sorted((PROJECT_FOLDER / "mcp_server").rglob("*.py")):
        text = read_text_or_none(path)
        if text is not None and import_pattern.search(text):
            offenders.append(path.relative_to(PROJECT_FOLDER).as_posix())
    assert offenders == []
