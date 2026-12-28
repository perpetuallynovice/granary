"""Tests for finance/credentials.py: saving and reading secrets safely.

Every secret value here is invented. Each test points `SECRETS_FOLDER` at a
temporary folder, so the real secrets folder is never touched.
"""

import stat
from pathlib import Path

import pytest

from finance import credentials

INVENTED_VALUE = "https://bankuser:invented-password@bank.invalid/sim"


@pytest.fixture
def secrets_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the module at a folder inside the test's temporary folder."""
    folder = tmp_path / "home" / "secrets"
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", folder)
    return folder


def mode_of(path: Path) -> int:
    """Helper: the permission bits of a file or folder."""
    return stat.S_IMODE(path.stat().st_mode)


def test_a_saved_secret_is_owner_only_and_reads_back(secrets_folder: Path) -> None:
    """Check: folder mode 700, file mode 600, value stripped on the way back."""
    credentials.save_secret("simplefin_access_url", f"  {INVENTED_VALUE}\n")

    assert mode_of(secrets_folder) == 0o700
    assert mode_of(secrets_folder / "simplefin_access_url") == 0o600
    secret = credentials.read_secret("simplefin_access_url", "SimpleFIN")
    assert secret.reveal() == INVENTED_VALUE


def test_a_secret_never_prints_its_value(secrets_folder: Path) -> None:
    """Check: repr, str and an f-string all give the hidden text."""
    credentials.save_secret("simplefin_access_url", INVENTED_VALUE)
    secret = credentials.read_secret("simplefin_access_url", "SimpleFIN")

    for shown in (repr(secret), str(secret), f"{secret}", f"{[secret]}"):
        assert "invented-password" not in shown
        assert "Secret(<hidden>)" in shown


@pytest.mark.parametrize(
    ("what_to_open", "mode", "chmod_hint"),
    [("folder", 0o755, "chmod 700"), ("file", 0o644, "chmod 600")],
)
def test_loose_permissions_are_refused_without_showing_the_value(
    secrets_folder: Path, what_to_open: str, mode: int, chmod_hint: str
) -> None:
    """Check: a folder at 755 or a file at 644 is refused, naming the fix."""
    credentials.save_secret("simplefin_access_url", INVENTED_VALUE)
    secret_file = secrets_folder / "simplefin_access_url"
    target = secrets_folder if what_to_open == "folder" else secret_file
    target.chmod(mode)

    with pytest.raises(credentials.UnsafeSecretError) as caught:
        credentials.read_secret("simplefin_access_url", "SimpleFIN")

    message = str(caught.value)
    assert str(target) in message
    assert chmod_hint in message
    assert "invented-password" not in message
    assert "bank.invalid" not in message
    target.chmod(0o700 if what_to_open == "folder" else 0o600)


def test_a_missing_empty_or_blank_secret_is_not_set_up(secrets_folder: Path) -> None:
    """Check: no folder, no file, an empty file and a blank file."""
    with pytest.raises(credentials.MissingSecretError, match="SimpleFIN is not set up"):
        credentials.read_secret("simplefin_access_url", "SimpleFIN")

    credentials.save_secret("other_secret", "x")
    with pytest.raises(credentials.MissingSecretError, match="SimpleFIN is not set up"):
        credentials.read_secret("simplefin_access_url", "SimpleFIN")

    for text in ("", "   \n\t "):
        credentials.save_secret("simplefin_access_url", text)
        with pytest.raises(
            credentials.MissingSecretError, match="SimpleFIN is not set up"
        ):
            credentials.read_secret("simplefin_access_url", "SimpleFIN")


@pytest.mark.parametrize("bad_name", ["../x", "A", "a-b", "", "a/b", "a.b"])
def test_a_bad_name_is_refused_before_any_file_is_touched(
    secrets_folder: Path, bad_name: str
) -> None:
    """Check: names that could climb out of the folder raise ValueError."""
    with pytest.raises(ValueError, match="secret name"):
        credentials.read_secret(bad_name, "SimpleFIN")
    with pytest.raises(ValueError, match="secret name"):
        credentials.save_secret(bad_name, "value")
    assert not secrets_folder.exists()


def test_saving_again_replaces_the_secret_and_keeps_mode_600(
    secrets_folder: Path,
) -> None:
    """Check: a second save over the first leaves the new value, owner-only."""
    credentials.save_secret("simplefin_access_url", "first")
    credentials.save_secret("simplefin_access_url", "second")

    secret_file = secrets_folder / "simplefin_access_url"
    assert mode_of(secret_file) == 0o600
    assert credentials.read_secret("simplefin_access_url", "X").reveal() == "second"
    # No temporary file is left behind.
    assert [path.name for path in secrets_folder.iterdir()] == ["simplefin_access_url"]


# --- key files, comparing and deleting ------------------------------------------


def accept(_secret: credentials.Secret) -> None:
    """Helper: a check that finds nothing wrong."""


def test_matches_compares_without_showing_anything() -> None:
    """Check: equal text only; other letters, case and lengths do not match."""
    secret = credentials.Secret("Invented-Väl")
    assert secret.matches("Invented-Väl")
    for other in ("invented-väl", "Invented-Vä", "", "Invented-Väl "):
        assert not secret.matches(other)


def test_a_key_file_is_saved_owner_only_and_the_original_stays(
    secrets_folder: Path, tmp_path: Path
) -> None:
    """Check: mode 700/600, the text stripped, the download untouched."""
    download = tmp_path / "download.pem"
    download.write_text("  invented key text\n")

    credentials.import_secret_file("invented_key", download, accept)

    assert mode_of(secrets_folder) == 0o700
    assert mode_of(secrets_folder / "invented_key") == 0o600
    saved = credentials.read_secret("invented_key", "X")
    assert saved.reveal() == "invented key text"
    assert download.exists()


def test_a_refused_key_file_leaves_the_earlier_secret(
    secrets_folder: Path, tmp_path: Path
) -> None:
    """Check: the check runs before saving, on the secret itself."""
    credentials.save_secret("invented_key", "earlier")
    download = tmp_path / "download.pem"
    download.write_text("bad key")
    seen = []

    def refuse(secret: credentials.Secret) -> None:
        seen.append(secret.reveal())
        raise RuntimeError("refused")

    with pytest.raises(RuntimeError, match="refused"):
        credentials.import_secret_file("invented_key", download, refuse)

    assert seen == ["bad key"]
    assert credentials.read_secret("invented_key", "X").reveal() == "earlier"


@pytest.mark.parametrize("content", [None, b"", b"  \n", b"\xff\xfeinvented"])
def test_a_file_that_is_missing_empty_or_not_text_is_refused(
    secrets_folder: Path, tmp_path: Path, content: bytes | None
) -> None:
    """Check: one fixed message, with no earlier error attached."""
    download = tmp_path / "download.pem"
    if content is not None:
        download.write_bytes(content)

    with pytest.raises(credentials.SecretFileError) as caught:
        credentials.import_secret_file("invented_key", download, accept)

    assert str(caught.value) == credentials.SECRET_FILE_MESSAGE
    assert caught.value.__context__ is None
    assert not secrets_folder.exists()


def test_a_deleted_secret_is_gone_and_deleting_twice_is_fine(
    secrets_folder: Path,
) -> None:
    """Check: only the named file goes; bad names are refused."""
    credentials.save_secret("first", "1")
    credentials.save_secret("second", "2")

    credentials.delete_secret("first")
    credentials.delete_secret("first")

    assert [path.name for path in secrets_folder.iterdir()] == ["second"]
    with pytest.raises(ValueError, match="secret name"):
        credentials.delete_secret("../second")
