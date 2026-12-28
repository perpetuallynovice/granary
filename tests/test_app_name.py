"""Tests that the app's name stands in one place, and that its few copies agree.

`finance/app_name.py` holds the name. Some files cannot read it, because they are not
Python: the project settings, Claude's permission rules and a few documents. They are
listed here with what each has to say. After a change of the name these tests fail
until all of them are changed as well.
"""

import re
from pathlib import Path

import pytest

from finance import app_name

PROJECT_FOLDER = Path(__file__).resolve().parent.parent
NAME_FILE = "finance/app_name.py"

SECRETS_PATH = f"~/{app_name.SECRETS_FOLDER_NAME}/"

# Each file that has to say the name itself, and the words it must hold.
OTHER_FILES = {
    "pyproject.toml": [f'name = "{app_name.USER_AGENT}"'],
    ".claude/settings.json": [f"Read({SECRETS_PATH}**)", f"Edit({SECRETS_PATH}**)"],
    ".specify/memory/constitution.md": [app_name.APP_TITLE, f"{SECRETS_PATH}secrets/"],
    "app/assets/brand/manifest.json": [f'"name": "{app_name.APP_TITLE}"'],
    "CLAUDE.md": [app_name.APP_TITLE],
    "README.md": [app_name.APP_TITLE],
    "docs/PRIVACY.md": [f"{SECRETS_PATH}secrets/"],
    "docs/SETUP.md": [f"{SECRETS_PATH}secrets/"],
    ".gitignore": [f"{SECRETS_PATH}secrets/"],
    # The entry's name in the settings file of the Claude app.
    "mcp_server/SETUP.md": [f'"{app_name.SECRETS_FOLDER_NAME.lstrip(".")}"'],
}

# Where to look for a copy of the name nobody listed. These are the kinds of file
# somebody writes by hand; pictures and fonts are not among them.
FOLDERS_TO_SEARCH = ("app", "finance", "mcp_server", "tools", "tests", ".claude")
KINDS_TO_SEARCH = {".py", ".sql", ".js", ".css", ".md", ".json", ".toml", ".txt"}

# The pictures of the logo carry the name in their own file names. So the code that
# shows them may say such a file name, but nothing else.
BRAND_FOLDER = PROJECT_FOLDER / "app" / "assets" / "brand"


@pytest.mark.parametrize("file_name", OTHER_FILES)
def test_the_other_files_say_the_same_name(file_name: str) -> None:
    """Check: every listed file holds the name as `app_name.py` has it."""
    text = (PROJECT_FOLDER / file_name).read_text(encoding="utf-8")

    missing = [words for words in OTHER_FILES[file_name] if words not in text]

    assert missing == []


def name_pattern() -> re.Pattern[str]:
    """Helper: finds the name with a space, `-`, `_` or nothing between its words."""
    words = re.split(r"[^A-Za-z0-9]+", app_name.APP_TITLE)
    return re.compile(r"[-_ ]?".join(map(re.escape, words)), re.IGNORECASE)


def without_brand_files(text: str) -> str:
    """Helper: a text without the file names of the logo's pictures."""
    for picture in BRAND_FOLDER.glob(f"{app_name.APP_TITLE.lower()}-*"):
        text = text.replace(picture.name, "")
    return text


def test_no_other_file_holds_the_name() -> None:
    """Check: a copy of the name in any file that is not listed is found."""
    pattern = name_pattern()
    found = []
    for folder in FOLDERS_TO_SEARCH:
        for path in sorted((PROJECT_FOLDER / folder).rglob("*")):
            name = path.relative_to(PROJECT_FOLDER).as_posix()
            if path.suffix not in KINDS_TO_SEARCH or name in OTHER_FILES:
                continue
            text = without_brand_files(path.read_text(encoding="utf-8"))
            if name != NAME_FILE and pattern.search(text):
                found.append(name)

    assert found == []


def test_the_secrets_folder_is_hidden_and_the_label_is_one_word() -> None:
    """Check: values macOS needs in a certain shape have it."""
    assert re.fullmatch(r"\.[a-z0-9-]+", app_name.SECRETS_FOLDER_NAME)
    assert re.fullmatch(r"[a-z0-9.-]+", app_name.DAILY_JOB_LABEL)
    assert re.fullmatch(r"[a-z0-9-]+", app_name.USER_AGENT)
