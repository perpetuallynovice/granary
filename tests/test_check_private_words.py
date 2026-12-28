"""Tests of the word check, on an invented word list and a small repository of its own.

The household's real list is never opened: each test writes a list of invented words.
The repository is made anew for each test in a temporary folder, with a second one
beside it that plays the remote.
"""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from tools import check_private_words as word_check

# Invented words that stand nowhere else.
WORD_LIST = """# family
Quendelbach
=Zul
Blaue Möwe

Órla Vintner
kontonummer 5566 7788
"""
LINE_OF_TOWN = 2
LINE_OF_SHORT_WORD = 3
LINE_OF_SHOP = 4
LINE_OF_PERSON = 6
LINE_OF_NUMBER = 7

# None of these may ever be printed, in any spelling.
SECRET_PARTS = ("quendel", "zul", "möwe", "mowe", "vintner", "5566")

PNG_START = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def git(folder: Path, *arguments: str) -> str:
    """Helper: run git in the test's own repository, under an invented name."""
    settings = ["-c", "user.name=Somebody", "-c", "user.email=somebody@example.com"]
    settings += ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
    answer = subprocess.run(
        ["git", "-C", str(folder), *settings, *arguments],
        capture_output=True,
        check=True,
        text=True,
    )
    return answer.stdout


def commit(folder: Path, message: str = "a step", *options: str) -> None:
    """Helper: commit everything that changed."""
    git(folder, "add", "-A")
    git(folder, "commit", "--allow-empty", "-m", message, *options)


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A repository with one pushed commit, and its word list, which git ignores."""
    remote = tmp_path / "remote.git"
    folder = tmp_path / "project"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git(folder, "init", "-q", "-b", "main")
    (folder / ".gitignore").write_text("data/\n")
    (folder / "readme.md").write_text("Nothing special.\n")
    (folder / "data").mkdir()
    (folder / "data" / "private-words.txt").write_text(WORD_LIST, encoding="utf-8")
    commit(folder, "the start")
    git(folder, "remote", "add", "origin", str(remote))
    push(folder)
    return folder


def push(folder: Path) -> None:
    """Helper: send everything to the pretend remote in the temporary folder."""
    git(folder, "push", "-q", "origin", "main")


def run(folder: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    """Helper: run the command, and check on the way that it prints no word."""
    code = word_check.main([], project=folder)
    printed = capsys.readouterr()
    output = printed.out + printed.err
    for part in SECRET_PARTS:
        assert part not in output.lower()
    return code, output


def lines_found(text: str, tmp_path: Path) -> list[int]:
    """Helper: the list's lines of the words found in a text."""
    list_file = tmp_path / "words.txt"
    list_file.write_text(WORD_LIST, encoding="utf-8")
    words = word_check.read_words(list_file)
    return [word_line for _, word_line in word_check.words_in_text(text, words)]


# --- what counts as the same word -------------------------------------------------


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("we live in QUENDELBACH now", LINE_OF_TOWN),
        ("the Quendelbacher Bank", LINE_OF_TOWN),
        ("quendel-bach", LINE_OF_TOWN),
        ("blaue_mowe", LINE_OF_SHOP),
        ("BlaueMöwe", LINE_OF_SHOP),
        ("die Blaue\n    # Möwe", LINE_OF_SHOP),
        ("Blaue Mo\u0308we", LINE_OF_SHOP),
        (json.dumps({"shop": "Blaue Möwe"}), LINE_OF_SHOP),
        ("Blaue M&ouml;we", LINE_OF_SHOP),
        ("orla-vintner@example.com", LINE_OF_PERSON),
        ("Kontonummer 55667788", LINE_OF_NUMBER),
        ("Zul paid", LINE_OF_SHORT_WORD),
        ("paid_by_zul", LINE_OF_SHORT_WORD),
        (json.dumps("lunch\nZul"), LINE_OF_SHORT_WORD),
        ("orla.vintner@example.com", LINE_OF_PERSON),
    ],
)
def test_other_spellings_are_found(text: str, line: int, tmp_path: Path) -> None:
    """Check: capitals, accents, separators, line breaks and letter codes."""
    assert lines_found(text, tmp_path) == [line]


@pytest.mark.parametrize(
    "text",
    ["the Zulu coast", "a blue gull", "Orla alone", "# family", "quendel or bach"],
)
def test_other_words_are_left_alone(text: str, tmp_path: Path) -> None:
    """Check: a whole-word entry inside a longer word, half a name, a remark."""
    assert lines_found(text, tmp_path) == []


def test_two_words_that_only_touch_are_no_find(tmp_path: Path) -> None:
    """Check: the end of one word and the start of the next do not make a name."""
    list_file = tmp_path / "words.txt"
    list_file.write_text("lena\n")
    words = word_check.read_words(list_file)

    assert word_check.words_in_text("the module name", words) == []
    assert word_check.words_in_text("le-na", words) == [(1, 1)]


# --- the files --------------------------------------------------------------------


def test_a_clean_repository_passes(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: exit code 0, and the ignored list itself is no find."""
    code, output = run(repository, capsys)

    assert code == 0
    assert "None of the 5 words was found" in output


def test_a_word_in_a_text_is_named_by_line(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: file, line and the word's line, also before anything is committed."""
    (repository / "readme.md").write_text("Nothing.\nFrom Quendelbach.\n")

    code, output = run(repository, capsys)

    assert code == 1
    assert f"readme.md, line 2: the word on line {LINE_OF_TOWN} of the list" in output


def test_a_word_in_a_file_name_is_found_and_not_shown(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: the folder is named, the telling part is hidden."""
    (repository / "docs").mkdir()
    (repository / "docs" / "blaue-möwe.md").write_text("x\n")
    commit(repository)
    push(repository)

    code, output = run(repository, capsys)

    assert code == 1
    assert "docs/(name hidden), in the file's name" in output


@pytest.mark.parametrize(
    ("name", "contents", "line"),
    [
        ("a.png", PNG_START + b"\x00tEXtAuthor\x00Quendelbach\xff\xfe", LINE_OF_TOWN),
        ("b.png", PNG_START + b"\x00\x09tEXtAuthor\x00Zul\x00\xff", LINE_OF_SHORT_WORD),
        ("c.ttf", b"\x00\x01\x00\xff" + "Órla Vintner".encode("utf-16-be"), 6),
        ("d.ttf", b"\x00\x01\xff" + "Blaue Möwe".encode("utf-16-le"), LINE_OF_SHOP),
        ("e.jpg", b"\xff\xd8\xff\x00" + "Blaue Möwe".encode(), LINE_OF_SHOP),
    ],
)
def test_a_word_in_a_picture_or_font_is_found(
    repository: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    contents: bytes,
    line: int,
) -> None:
    """Check: its bytes are read in every way text may be written in them."""
    (repository / name).write_bytes(contents)
    commit(repository)
    push(repository)

    code, output = run(repository, capsys)

    assert code == 1
    assert f"{name}, in its data: the word on line {line} of the list" in output


@pytest.mark.parametrize("text", ["für Zul", "für die Blaue Möwe"])
def test_a_text_in_an_older_spelling_is_read_as_text(
    repository: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    """Check: a bank's file is often not UTF-8, and a short line in it still counts."""
    (repository / "f.csv").write_bytes(b"x\n" + text.encode("latin-1"))
    git(repository, "add", "-A")

    code, output = run(repository, capsys)

    assert code == 1
    assert "f.csv, line 2: the word on line" in output


def test_a_text_with_a_control_character_is_still_a_text(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: a saved Terminal output holds such characters for its colors."""
    (repository / "saved.txt").write_text("\x1b[0m\nZul\n")
    git(repository, "add", "-A")

    code, output = run(repository, capsys)

    assert code == 1
    assert f"saved.txt, line 2: the word on line {LINE_OF_SHORT_WORD}" in output


def test_a_short_word_in_random_bytes_is_no_find(tmp_path: Path) -> None:
    """Check: three letters between unreadable bytes are chance, not a name."""
    list_file = tmp_path / "words.txt"
    list_file.write_text(WORD_LIST, encoding="utf-8")
    words = word_check.read_words(list_file)

    assert word_check.words_in_bytes(b"\x01\x02 Zul \x03\x04\xff", words) == []


def test_an_untracked_file_is_not_looked_at(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: a push does not send it."""
    (repository / "notes.txt").write_text("Quendelbach\n")

    assert run(repository, capsys)[0] == 0


# --- the commits ------------------------------------------------------------------


def test_an_unpushed_message_is_searched_and_a_pushed_one_not(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: once a message is public, the check cannot help any more."""
    commit(repository, "lunch in Quendelbach")

    code, output = run(repository, capsys)
    assert code == 1
    assert "its message" in output

    push(repository)
    assert run(repository, capsys)[0] == 0


def test_the_author_is_searched(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: the name git writes into every commit."""
    commit(repository, "a step", "--author", "Orla Vintner <o@example.com>")

    code, output = run(repository, capsys)

    assert code == 1
    assert f"its author: the word on line {LINE_OF_PERSON}" in output


@pytest.mark.parametrize("name", ["readme.md", "picture.png"])
def test_a_line_taken_out_again_is_still_found(
    repository: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """Check: the history keeps it, in a text and in a picture."""
    path = repository / name
    before = path.read_bytes() if path.exists() else b"\x00\xff"
    path.write_bytes(before + b"\nfrom Quendelbach\n")
    commit(repository)
    path.write_bytes(before)
    commit(repository)

    code, output = run(repository, capsys)

    assert code == 1
    assert f"added to {name}: the word on line {LINE_OF_TOWN}" in output


def test_a_file_name_that_is_gone_again_is_still_found(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: even an empty file leaves its name in the history."""
    (repository / "quendelbach.txt").touch()
    commit(repository)
    (repository / "quendelbach.txt").unlink()
    commit(repository)

    code, output = run(repository, capsys)

    assert code == 1
    assert "added to (name hidden)" in output


def test_an_accented_file_name_that_is_gone_is_found_and_not_shown(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: git would write such a name in codes, and `run` sees no word printed."""
    path = repository / "Blaue-Möwe.csv"
    path.write_text("from Quendelbach\n")
    commit(repository)
    path.unlink()
    commit(repository)

    code, output = run(repository, capsys)

    assert code == 1
    assert f"added to (name hidden): the word on line {LINE_OF_SHOP} of" in output
    assert f"added to (name hidden): the word on line {LINE_OF_TOWN} of" in output


def test_another_branch_and_every_name_are_searched(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: commits of a branch not in use, names, and the message of a tag."""
    git(repository, "switch", "-q", "-c", "other")
    commit(repository, "for Orla Vintner")
    git(repository, "switch", "-q", "main")
    git(repository, "branch", "quendelbach")
    git(repository, "tag", "-a", "v1", "-m", "Blaue Möwe")

    code, output = run(repository, capsys)

    assert code == 1
    assert f"its message: the word on line {LINE_OF_PERSON}" in output
    place = "a branch or tag: the word on line"
    assert f"{place} {LINE_OF_TOWN}" in output
    assert f"{place} {LINE_OF_SHOP}" in output


def test_who_made_a_tag_is_searched(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: a tag with a message keeps the name of its maker, as a commit does."""
    maker = ("-c", "user.name=Orla Vintner")
    git(repository, *maker, "tag", "-a", "v1", "-m", "the first")

    code, output = run(repository, capsys)

    assert code == 1
    assert f"a branch or tag: the word on line {LINE_OF_PERSON}" in output


def test_odd_settings_and_odd_messages_hide_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: a first commit git was told not to show, and a separator in a message."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "log.showRoot", "false")
    (tmp_path / "gone.txt").write_text("Quendelbach\n")
    commit(tmp_path, "one \x1e two \x1f three")
    (tmp_path / "gone.txt").unlink()
    (tmp_path / ".gitignore").write_text("data/\n")
    commit(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "private-words.txt").write_text(WORD_LIST, encoding="utf-8")

    code, output = run(tmp_path, capsys)

    assert code == 1
    assert "added to gone.txt" in output


def test_taking_out_a_pushed_word_is_no_find(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: only what a commit adds counts, not what it removes."""
    (repository / "readme.md").write_text("From Quendelbach.\n")
    (repository / "quendelbach.txt").write_text("x\n")
    commit(repository)
    push(repository)
    (repository / "readme.md").write_text("From somewhere.\n")
    (repository / "quendelbach.txt").unlink()
    commit(repository)

    assert run(repository, capsys)[0] == 0


def test_what_a_picture_hides_behind_a_separator_is_searched(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: the byte that parts git's answer may stand in a picture too."""
    (repository / "a.png").write_bytes(b"\x00\xff\x1e\x00Quendelbach\x00")
    commit(repository)
    (repository / "a.png").unlink()
    commit(repository)

    assert run(repository, capsys)[0] == 1


def test_a_repository_without_commits_and_without_remote_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: the state in which the public repository begins."""
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".gitignore").write_text("data/\n")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "private-words.txt").write_text(WORD_LIST, encoding="utf-8")
    git(tmp_path, "add", "-A")
    assert run(tmp_path, capsys)[0] == 0

    commit(tmp_path, "from Quendelbach")
    assert run(tmp_path, capsys)[0] == 1


# --- when it cannot check, and what it leaves behind ------------------------------


@pytest.mark.parametrize("contents", [None, "", "\n  \n", "# only a remark\n", "=\n"])
def test_without_words_it_fails(
    repository: Path, capsys: pytest.CaptureFixture[str], contents: str | None
) -> None:
    """Check: no list, and a list without a word, are never good news."""
    list_file = repository / "data" / "private-words.txt"
    list_file.unlink()
    if contents is not None:
        list_file.write_text(contents)

    code, output = run(repository, capsys)

    assert code == 1
    assert "Do not push yet." in output


def test_outside_a_repository_it_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: when git has no answer, nothing is proven."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "private-words.txt").write_text(WORD_LIST, encoding="utf-8")

    code, output = run(tmp_path, capsys)

    assert code == 1
    assert "nothing is proven" in output


def test_it_changes_nothing(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check: every file, those of git too, has the same bytes afterwards."""
    (repository / "readme.md").write_text("From Quendelbach.\n")
    commit(repository)

    def fingerprints() -> dict[str, str]:
        """Helper: a short sum of every file's bytes."""
        files = (path for path in repository.rglob("*") if path.is_file())
        return {
            str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in files
        }

    before = fingerprints()
    run(repository, capsys)

    assert fingerprints() == before
