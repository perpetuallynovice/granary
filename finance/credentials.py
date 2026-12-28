"""Reading and saving the secrets a bank-data service needs.

A *secret* here is anything that lets someone act as an account's owner at a bank
service: an access address that holds a password, a private key, a token. This
is the ONLY module that opens the secrets folder (constitution, PRIVACY).

How it fits the app:

* Secrets live in one folder OUTSIDE the project (`SECRETS_FOLDER`, under the
  home folder), so they can never be committed to git, copied into a backup of
  the project, or reached by the MCP server.
* The folder and each file must be readable by this user only (permission
  mode 700 for the folder, 600 for a file). If anyone else could read them,
  `read_secret` refuses, because a secret that others could read must be
  treated as leaked: revoke it at the service and make a new one.
* A secret is handed around wrapped in a `Secret` object. Printing it, putting
  it in an f-string, or showing it in an error message gives
  `Secret(<hidden>)`. Only `finance/web.py` ever asks for the real text, when
  it sends a request.

A beginner's note: a file's *permission mode* is a number such as 600 (octal)
that says who may read and write it. In 600 the first digit is the owner
(read + write) and the other two digits, for the group and for everyone else,
are 0 (nothing). `chmod 600 file` sets it from the terminal.

If a secret may have leaked (it was pasted somewhere, or its file was readable
by others), revoke it at the service and save a replacement with
`save_secret`. Never try to "clean up" the old one.

Two kinds of secret need a little more:

* A private key arrives as a downloaded file. `import_secret_file` reads it,
  lets the caller check it works, and only then saves the app's own copy.
* The check code of a bank login must be compared with one a person pastes.
  `Secret.matches` compares without giving the code out, and `delete_secret`
  removes it once used, so it works one time only.
"""

import hmac
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path

from finance.app_name import SECRETS_FOLDER_NAME

# Where the secrets live. Tests point this at a temporary folder.
SECRETS_FOLDER = Path.home() / SECRETS_FOLDER_NAME / "secrets"

# A secret's name becomes a file name, so it may hold only these characters.
# That makes "../something" impossible: no dots and no slashes.
SECRET_NAME_PATTERN = re.compile(r"[a-z0-9_]+")

# Permission modes (octal numbers): owner only.
OWNER_ONLY_FOLDER_MODE = 0o700
OWNER_ONLY_FILE_MODE = 0o600

# The permission bits that belong to the group and to everyone else. If any of
# them is set on the folder or the file, other people could read the secret.
OTHERS_PERMISSION_BITS = 0o077

HIDDEN_TEXT = "Secret(<hidden>)"


class Secret:
    """Text that must never be shown, such as a password or a token.

    `repr()`, `str()` and f-strings all give `Secret(<hidden>)`, so a secret
    that ends up in a log line, an error message or a table shows nothing.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        """Wrap a secret value.

        Args:
            value: The secret text.
        """
        self._value = value

    def __repr__(self) -> str:
        """Show that a secret is here, never what it is."""
        return HIDDEN_TEXT

    def __str__(self) -> str:
        """Show that a secret is here, never what it is."""
        return HIDDEN_TEXT

    def reveal(self) -> str:
        """Give back the real text.

        Only `finance/web.py` may call this, when it sends a request (a test
        checks that no other file does).

        Returns:
            The secret text.
        """
        return self._value

    def matches(self, text: str) -> bool:
        """Say whether some text is exactly this secret, revealing nothing.

        `hmac.compare_digest` takes the same time wherever the first
        difference is, so nobody can guess a secret letter by letter from how
        long the answer took.

        Args:
            text: The text to compare.

        Returns:
            True when they are equal.
        """
        # "surrogatepass" lets any pasted text be turned into bytes; without it,
        # a broken character would raise an error that quotes the text.
        return hmac.compare_digest(
            self._value.encode("utf-8", "surrogatepass"),
            text.encode("utf-8", "surrogatepass"),
        )


class MissingSecretError(Exception):
    """A secret is not saved yet (no file, or the file is empty)."""


class UnsafeSecretError(Exception):
    """A secret's folder or file can be read by someone other than its owner."""


class SecretFileError(Exception):
    """A file that should hold a secret cannot be read. Its message is fixed."""


SECRET_FILE_MESSAGE = "That file could not be opened as text. Nothing was saved."


def _check_name(name: str) -> None:
    """Refuse a secret name that could point outside the secrets folder.

    Args:
        name: The proposed secret name.

    Raises:
        ValueError: If the name is not lower-case letters, digits and
            underscores.
    """
    if not SECRET_NAME_PATTERN.fullmatch(name):
        raise ValueError(
            "a secret name may hold only lower-case letters, digits and underscores"
        )


def _check_owner_only(path: Path, required_mode: int) -> None:
    """Refuse a folder or file that anyone but this user could read.

    Args:
        path: The folder or file to check (it must exist).
        required_mode: The mode to suggest in the message (700 or 600).

    Raises:
        UnsafeSecretError: If the group or others have any permission, or the
            owner is another user. The message names the path and the fix,
            never any content.
    """
    details = path.stat()
    owned_by_someone_else = details.st_uid != os.getuid()
    open_to_others = bool(stat.S_IMODE(details.st_mode) & OTHERS_PERMISSION_BITS)
    if not (owned_by_someone_else or open_to_others):
        return
    raise UnsafeSecretError(
        f"{path} can be read by other users. Run: chmod {required_mode:o} {path}"
        " (and if it may have been exposed, replace the secret at the service)"
    )


def _read_text(path: Path, purpose: str) -> str:
    """Read a secret file's text, stripped of surrounding whitespace.

    Args:
        path: The secret file.
        purpose: The service label for the "not set up" message.

    Returns:
        The text, never empty.

    Raises:
        MissingSecretError: If the file is missing, empty or only whitespace.
    """
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise MissingSecretError(f"{purpose} is not set up yet") from None
    if not text:
        raise MissingSecretError(f"{purpose} is not set up yet")
    return text


def read_secret(name: str, purpose: str) -> Secret:
    """Read one saved secret, after checking nobody else could read it.

    Args:
        name: The secret's name (lower-case letters, digits, underscores),
            for example `simplefin_access_url`.
        purpose: The service's label for messages, for example `SimpleFIN`.

    Returns:
        The secret, wrapped so it prints as hidden.

    Raises:
        ValueError: If the name is not allowed (nothing is touched).
        MissingSecretError: If the folder or file is missing or empty.
        UnsafeSecretError: If the folder or file is open to other users.
    """
    _check_name(name)

    # Check the folder first: a folder others can list or write into is as
    # unsafe as an open file (they could swap the file for their own).
    if not SECRETS_FOLDER.is_dir():
        raise MissingSecretError(f"{purpose} is not set up yet")
    _check_owner_only(SECRETS_FOLDER, OWNER_ONLY_FOLDER_MODE)

    secret_path = SECRETS_FOLDER / name
    if not secret_path.is_file():
        raise MissingSecretError(f"{purpose} is not set up yet")
    _check_owner_only(secret_path, OWNER_ONLY_FILE_MODE)
    return Secret(_read_text(secret_path, purpose))


def _make_private_folder(folder: Path) -> None:
    """Create a folder (if missing) that only this user can open.

    Args:
        folder: The folder to create.
    """
    if not folder.exists():
        folder.mkdir(mode=OWNER_ONLY_FOLDER_MODE)
    # `mkdir` obeys the "umask" (a default that removes permissions), so set
    # the mode again explicitly to be sure.
    folder.chmod(OWNER_ONLY_FOLDER_MODE)


def save_secret(name: str, value: str) -> None:
    """Save a secret, replacing any earlier one with the same name.

    The value is written to a temporary file that is created owner-only from
    its first moment (so it is never readable by others, even briefly), then
    moved over the real name in one step.

    Args:
        name: The secret's name (lower-case letters, digits, underscores).
        value: The secret text.

    Raises:
        ValueError: If the name is not allowed (nothing is written).
    """
    _check_name(name)
    _make_private_folder(SECRETS_FOLDER.parent)
    _make_private_folder(SECRETS_FOLDER)

    final_path = SECRETS_FOLDER / name
    temporary_path = SECRETS_FOLDER / f"{name}.tmp"
    # O_EXCL means "fail if it already exists", so a leftover temporary file
    # from an earlier crash is removed first.
    temporary_path.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    file_descriptor = os.open(temporary_path, flags, OWNER_ONLY_FILE_MODE)
    with os.fdopen(file_descriptor, "w", encoding="utf-8") as secret_file:
        secret_file.write(value)
    os.replace(temporary_path, final_path)


def import_secret_file(name: str, path: Path, check: Callable[[Secret], None]) -> None:
    """Save the content of a file as a secret, once it has passed a check.

    The original file stays where it is: the caller tells the person to delete
    it, because a second copy of a key is a second chance to lose it.

    Args:
        name: The secret's name (lower-case letters, digits, underscores).
        path: The file to read, such as a downloaded key.
        check: Called with the secret before anything is saved. It raises an
            error of its own to refuse it, and any earlier secret then stays.

    Raises:
        ValueError: If the name is not allowed (nothing is read).
        SecretFileError: If the file cannot be read, is not text, or is empty.
    """
    _check_name(name)
    text = ""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError, UnicodeDecodeError:
        # Only noted here: a decoding error keeps a copy of the file's bytes,
        # so the fresh error below must not be linked to it.
        pass
    if not text:
        raise SecretFileError(SECRET_FILE_MESSAGE)

    secret = Secret(text)
    check(secret)
    save_secret(name, text)


def delete_secret(name: str) -> None:
    """Delete a saved secret. One that is not there is fine.

    Args:
        name: The secret's name (lower-case letters, digits, underscores).

    Raises:
        ValueError: If the name is not allowed (nothing is touched).
    """
    _check_name(name)
    (SECRETS_FOLDER / name).unlink(missing_ok=True)
