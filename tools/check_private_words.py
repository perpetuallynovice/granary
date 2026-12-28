"""Look for private words before a push.

    .venv/bin/python tools/check_private_words.py

This repository is public: whatever is pushed can be read by anybody, for good. So each
household keeps a list of its own private words (names, home towns, employers, account
names, email addresses) in `data/private-words.txt`, which git ignores. This command
looks for them in everything a push would show:

* the name and the contents of every file git tracks;
* every commit that is on no remote yet, on any branch: its message, the name and email
  address of its author, and what it added to files. A word that a later commit took out
  again is still in the history;
* the names of branches and tags, and the message and maker of a tag.

It changes nothing, and it never prints a word: a find names the place and the line of
the word in the list. The answer is also its exit code: 0 when nothing was found, 1
otherwise, also when there is no list.

The list holds one word a line, or several words that belong together. A line starting
with `=` is found only as a whole word, which short words need: `=Al` leaves "always"
alone. A line starting with `#` is a remark. Capitals and accents make no difference,
nor does a space, `-`, `_`, a dot or nothing between two parts. Other spellings do: list
"Mueller" as well as "Müller".

What it cannot do: see what a picture shows, or read text packed inside a picture or
font (their other bytes are searched). Look at every picture yourself. In such files a
word of two or three letters can turn up by chance.

Words for a beginner: git *tracks* the files it has been told about. A *commit* is one
saved step. A *remote* is a copy on another computer, such as GitHub, and pushing sends
commits there.
"""

import argparse
import html
import itertools
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

PROJECT_FOLDER = Path(__file__).resolve().parent.parent
WORDS_FILE = Path("data") / "private-words.txt"

WHOLE_WORD_MARK = "="
REMARK_MARK = "#"

# What may stand between two parts of a word. The longer form also holds the marks that
# begin a comment line, because a name can be broken over two lines of a comment.
SEPARATOR = r"[\s_.-]"
WIDE_SEPARATOR = r"[\s_.\-#*/>]{0,20}"

# The edges of a whole word: no letter or digit beside it. `_` counts as an edge, and so
# does a line break or tab written as a code: its `n`, `r` or `t` is no letter.
EDGE_BEFORE = r"(?:(?<![^\W_])|(?<=\\[nrt]))"
EDGE_AFTER = r"(?![^\W_])"

# In a picture's bytes a word this short turns up by chance, so it counts only within a
# stretch of readable characters.
SHORT_WORD_LETTERS = 3
READABLE_STRETCH = re.compile(r"[\x00\x20-\x7e\xa0-\xff]{10,}")

# A letter written as a code, such as \u00fc in a JSON file.
LETTER_CODE = re.compile(r"\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})")

HIDDEN_NAME = "(name hidden)"
# Bytes that tell a picture or font from a text in an older spelling of letters.
UNREADABLE_BYTES = re.compile(rb"[\x00-\x08\x0e-\x1f]")

COMMIT_START = b"\x1e"
FIELD_END = b"\x1f"
SHORT_COMMIT_LENGTH = 9


class CheckError(Exception):
    """The check could not be made. The message says why, without any word."""


@dataclass(frozen=True)
class PrivateWord:
    """One line of the list.

    Attributes:
        line: Its line number, the only thing ever printed about it.
        pattern: What finds it in simplified text (see `simplified`).
        is_short: Whether it is short enough to turn up by chance in a picture.
    """

    line: int
    pattern: re.Pattern[str]
    is_short: bool


@dataclass(frozen=True)
class Find:
    """One private word in one place.

    Attributes:
        place: Where, in words, such as "docs/a.md, line 3".
        word_line: The line of the word in the list.
    """

    place: str
    word_line: int


# --- the search: a word list and some text, nothing about git --------------------


def simplified(text: str) -> str:
    """Take capitals, accents and letter codes out of a text.

    Line breaks stay where they are, so a place in the result has the same line number
    as in the original.

    Args:
        text: Any text.

    Returns:
        The same text in small letters without accents.
    """

    def letter(match: re.Match[str]) -> str:
        """Turn a letter code into its letter; leave codes for line breaks alone."""
        character = chr(int(match.group(1) or match.group(2), 16))
        return character if character.isprintable() else match.group()

    plain = html.unescape(LETTER_CODE.sub(letter, text))
    # "NFKD" takes a letter and its accent apart, so that the accent can be dropped.
    taken_apart = unicodedata.normalize("NFKD", plain)
    without_accents = "".join(
        character for character in taken_apart if not unicodedata.combining(character)
    )
    return without_accents.casefold()


def _pattern_for(word: str, whole_word: bool) -> re.Pattern[str]:
    """Build what finds one word.

    Args:
        word: The word, simplified.
        whole_word: Whether it must not be part of a longer word.

    Returns:
        The pattern.
    """
    parts = [re.escape(part) for part in re.split(rf"{SEPARATOR}+", word) if part]
    listed = WIDE_SEPARATOR.join(parts)
    if whole_word:
        return re.compile(EDGE_BEFORE + listed + EDGE_AFTER)

    # "maxmuster" in the list also finds "max_muster". Only with edges on both sides:
    # without them, "lena" would be found in "module name".
    letters = [re.escape(letter) for letter in re.sub(SEPARATOR, "", word)]
    spread = EDGE_BEFORE + f"{SEPARATOR}?".join(letters) + EDGE_AFTER
    return re.compile(f"{listed}|{spread}")


def read_words(words_file: Path) -> list[PrivateWord]:
    """Read the list of private words.

    Args:
        words_file: The list.

    Returns:
        Its words, in order.

    Raises:
        CheckError: If there is no list, it cannot be read, or it holds no word. An
            empty list would find nothing and look like good news.
    """
    try:
        text = words_file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CheckError(f"There is no word list at {words_file}.") from None
    except OSError, UnicodeDecodeError:
        raise CheckError(f"The word list at {words_file} cannot be read.") from None

    words = []
    for number, line in enumerate(text.split("\n"), start=1):
        entry = line.strip()
        if not entry or entry.startswith(REMARK_MARK):
            continue
        whole_word = entry.startswith(WHOLE_WORD_MARK)
        word = simplified(entry.removeprefix(WHOLE_WORD_MARK)).strip()
        letters = re.sub(SEPARATOR, "", word)
        if not letters:
            raise CheckError(f"Line {number} of the word list holds no word.")
        is_short = len(letters) <= SHORT_WORD_LETTERS
        words.append(PrivateWord(number, _pattern_for(word, whole_word), is_short))
    if not words:
        raise CheckError(f"The word list at {words_file} is empty.")
    return words


def words_in_text(text: str, words: list[PrivateWord]) -> list[tuple[int, int]]:
    """Look for every word in a text.

    Args:
        text: The text.
        words: The private words.

    Returns:
        A pair for each find: the line in the text, the line in the list. One line is
        named once for each word, however often the word stands in it.
    """
    plain = simplified(text)
    found = {
        (plain.count("\n", 0, match.start()) + 1, word.line)
        for word in words
        for match in word.pattern.finditer(plain)
    }
    return sorted(found)


def _readings(contents: bytes) -> list[str]:
    """Read the bytes of a picture or font in each way text may be written in them."""
    readings = [contents.decode("utf-8", "replace"), contents.decode("latin-1")]
    # Two bytes for each letter, as fonts have it. It may begin at an odd place.
    for start in (0, 1):
        for order in ("utf-16-le", "utf-16-be"):
            readings.append(contents[start:].decode(order, "replace"))
    return readings


def words_in_bytes(contents: bytes, words: list[PrivateWord]) -> list[int]:
    """Look for every word in the bytes of a picture, a font or the like.

    Args:
        contents: The bytes.
        words: The private words.

    Returns:
        The list's line of each word found.
    """
    found = set()
    for reading in _readings(contents):
        everything = simplified(reading)
        readable = simplified("\n".join(READABLE_STRETCH.findall(reading)))
        for word in words:
            if word.pattern.search(readable if word.is_short else everything):
                found.add(word.line)
    return sorted(found)


def shown_name(name: str, words: list[PrivateWord]) -> str:
    """Write a file's name so that it shows no private word.

    Args:
        name: The path inside the project.
        words: The private words.

    Returns:
        The name, with every part that holds a private word hidden.
    """
    if not words_in_text(name, words):
        return name
    parts = [
        HIDDEN_NAME if words_in_text(part, words) else part for part in name.split("/")
    ]
    shown = "/".join(parts)
    # A word can also reach over a slash, as in "max/muster".
    return HIDDEN_NAME if words_in_text(shown, words) else shown


def search_contents(name: str, contents: bytes, words: list[PrivateWord]) -> list[Find]:
    """Look for every word in a file's name and in what it holds.

    Args:
        name: The path inside the project.
        contents: The file's bytes.
        words: The private words.

    Returns:
        The finds.
    """
    shown = shown_name(name, words)
    finds = [
        Find(f"{shown}, in the file's name", word_line)
        for _, word_line in words_in_text(name, words)
    ]
    try:
        text = contents.decode("utf-8")
        is_utf8 = True
        is_text = b"\0" not in contents
    except UnicodeDecodeError:
        text = contents.decode("latin-1")
        is_utf8 = False
        is_text = UNREADABLE_BYTES.search(contents) is None
    if is_text:
        in_text = words_in_text(text, words)
        finds += [Find(f"{shown}, line {line}", word) for line, word in in_text]
    # Also a text in an older spelling of letters: part of it may be written otherwise.
    if not (is_text and is_utf8):
        in_data = words_in_bytes(contents, words)
        finds += [Find(f"{shown}, in its data", line) for line in in_data]
    return finds


# --- the command: what a push would show -----------------------------------------


def _git(project: Path, *arguments: str) -> bytes:
    """Ask git something that changes nothing.

    Args:
        project: The repository's folder.
        *arguments: What to ask.

    Returns:
        What git answered.

    Raises:
        CheckError: If git refuses.
    """
    # Without this setting, git may write down small notes for itself while reading.
    environment = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    # Names with their accents, not as codes, and the first commit with its files.
    settings = ["-c", "core.quotePath=false", "-c", "log.showRoot=true"]
    try:
        answer = subprocess.run(
            ["git", "-C", str(project), "--no-pager", *settings, *arguments],
            capture_output=True,
            check=True,
            env=environment,
        )
    except OSError, subprocess.CalledProcessError:
        raise CheckError(
            f"git could not answer `git {arguments[0]}`, so nothing is proven."
        ) from None
    return answer.stdout


def search_tracked_files(project: Path, words: list[PrivateWord]) -> list[Find]:
    """Look in every file git tracks, as it is on the disk now.

    Args:
        project: The repository's folder.
        words: The private words.

    Returns:
        The finds.

    Raises:
        CheckError: If a file cannot be read.
    """
    finds = []
    for raw_name in _git(project, "ls-files", "-z").split(b"\0"):
        name = os.fsdecode(raw_name)
        path = project / name
        if not name or not os.path.lexists(path):
            continue  # The end of git's answer, or a file deleted since.
        try:
            # Of a link, git keeps only where it leads.
            is_link = path.is_symlink()
            contents = os.fsencode(os.readlink(path)) if is_link else path.read_bytes()
        except OSError:
            shown = shown_name(name, words)
            raise CheckError(f"{shown} cannot be read, so nothing is proven.") from None
        finds.extend(search_contents(name, contents, words))
    return finds


def _unpushed(project: Path, *options: str) -> bytes:
    """Ask git about the commits that are on no remote, whatever branch they are on."""
    commits = ("HEAD", "--branches", "--tags", "--not", "--remotes")
    return _git(project, "log", "--no-show-signature", *options, *commits)


def search_messages(project: Path, words: list[PrivateWord]) -> list[Find]:
    """Look in the message and the people of every commit that is not pushed yet.

    Args:
        project: The repository's folder.
        words: The private words.

    Returns:
        The finds.
    """
    # The commit, its author, who committed it, and its message.
    layout = "--format=%H%x00%an <%ae>%x00%cn <%ce>%x00%B"
    # Byte 0 also ends each commit (`-z`). It is the one byte no message can hold.
    fields = _unpushed(project, "-z", layout).split(b"\0")
    finds = []
    for number, author, committer, message in itertools.batched(
        fields[:-1], 4, strict=True
    ):
        shown = f"commit {number.decode()[:SHORT_COMMIT_LENGTH]}"
        places = {"author": author + b"\n" + committer, "message": message}
        for place, contents in places.items():
            text = contents.decode("utf-8", "replace")
            word_lines = sorted({word for _, word in words_in_text(text, words)})
            finds.extend(Find(f"{shown}, its {place}", line) for line in word_lines)
    return finds


def added_by(changes: bytes) -> dict[str, bytes]:
    """Read out of git's answer what one commit added to each file.

    Git writes a few lines about each file, then `@@`, then the changed lines with a
    `+` or `-` in front.

    Args:
        changes: Git's text about one commit.

    Returns:
        What was added, for each file by git's own line about it. A file that was only
        deleted is left out.
    """
    added: dict[str, list[bytes]] = {}
    file_line = ""
    is_about_file = True
    for line in changes.split(b"\n"):
        if line.startswith(b"diff --git "):
            file_line, is_about_file = line.decode("utf-8", "replace"), True
            added[file_line] = []
        elif is_about_file and line.startswith(b"deleted file mode"):
            added.pop(file_line, None)
        elif line.startswith(b"@@"):
            is_about_file = False
        elif not is_about_file and line.startswith(b"+") and file_line in added:
            added[file_line].append(line[1:])
    return {name: b"\n".join(lines) for name, lines in added.items()}


def search_added_lines(project: Path, words: list[PrivateWord]) -> list[Find]:
    """Look in what the commits that are not pushed yet added to files.

    Args:
        project: The repository's folder.
        words: The private words.

    Returns:
        The finds. They name the commit and the file, not the line: the file may have
        changed since.
    """
    # `--text` shows pictures as well, `-m` what a merge brought, `-U0` no line around.
    options = ("-p", "--text", "-m", "-U0", "--no-color", "--no-renames")
    options += ("--no-ext-diff", "--no-textconv", "--format=%x1e%H%x1f")
    finds = []
    for commit in _unpushed(project, *options).split(COMMIT_START)[1:]:
        # A picture may hold the byte that separates commits. What follows it then
        # belongs to the commit before, and is searched like any other bytes.
        number, end, changes = commit.partition(FIELD_END)
        if not end or not re.fullmatch(rb"[0-9a-f]{40,64}", number):
            finds.extend(
                Find("a commit that is not pushed, in a file's data", line)
                for line in words_in_bytes(commit, words)
            )
            continue
        shown = f"commit {number.decode()[:SHORT_COMMIT_LENGTH]}"
        for file_line, contents in added_by(changes).items():
            word_lines = {
                find.word_line for find in search_contents("", contents, words)
            }
            word_lines |= {word for _, word in words_in_text(file_line, words)}
            place = f"{shown}, added to {_file_of(file_line, words)}"
            finds.extend(Find(place, line) for line in sorted(word_lines))
    return finds


def _file_of(file_line: str, words: list[PrivateWord]) -> str:
    """Take the file's name out of git's `diff --git a/<name> b/<name>`."""
    return shown_name(file_line.rpartition(" b/")[2], words)


def search_branches_and_tags(project: Path, words: list[PrivateWord]) -> list[Find]:
    """Look in the names of branches and tags, and in who made a tag and its message.

    Args:
        project: The repository's folder.
        words: The private words.

    Returns:
        The finds. They show no name, because the name may be the find.
    """
    # Only a tag with a message is an object of its own; else the message is a commit's.
    message = "%(if:equals=tag)%(objecttype)%(then)%(contents)%(end)"
    maker = "%(taggername) %(taggeremail)"
    layout = f"--format=%(refname:short)%00{maker}%00{message}%00"
    answer = _git(project, "for-each-ref", layout, "refs/heads", "refs/tags")
    text = answer.decode("utf-8", "replace")
    word_lines = sorted({word for _, word in words_in_text(text, words)})
    return [Find("a branch or tag", line) for line in word_lines]


def _has_commits(project: Path) -> bool:
    """Say whether the repository has a commit at all; a new one has none."""
    return bool(_git(project, "rev-list", "--all", "--max-count=1").strip())


def check(project: Path, words: list[PrivateWord]) -> list[Find]:
    """Look in everything a push from this folder would show.

    Args:
        project: The repository's folder.
        words: The private words.

    Returns:
        The finds.
    """
    finds = search_tracked_files(project, words)
    if _has_commits(project):
        finds += search_messages(project, words)
        finds += search_added_lines(project, words)
        finds += search_branches_and_tags(project, words)
    return finds


def print_finds(finds: list[Find]) -> None:
    """Print each find with its place, and the word only by its line in the list."""
    for find in finds:
        print(f"{find.place}: the word on line {find.word_line} of the list")


def main(argv: list[str] | None = None, project: Path = PROJECT_FOLDER) -> int:
    """Run the check.

    Args:
        argv: The words after the command; None takes them from Terminal.
        project: The repository to look in. Tests name another one.

    Returns:
        The exit code: 0 when nothing was found, 1 otherwise.
    """
    parser = argparse.ArgumentParser(
        description="Look for private words before a push."
    )
    parser.add_argument("--words", type=Path, default=project / WORDS_FILE)
    arguments = parser.parse_args(argv)
    try:
        words = read_words(arguments.words)
        finds = check(project, words)
    except CheckError as problem:
        print(f"{problem} Do not push yet.")
        return 1
    print_finds(finds)
    if finds:
        print(f"{len(finds)} finds. Do not push yet.")
        return 1
    print(f"None of the {len(words)} words was found. Look at new pictures yourself.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
