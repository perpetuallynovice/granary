"""Tests that the code names nobody: no fixed name, no fixed id.

Who lives in the household is in the database. An id written into the code would work
for one household only, and nobody would notice, because the tests use that one.
"""

import json
import re
from pathlib import Path

import pytest

from finance import db, sample_data
from mcp_server import server

PROJECT = Path(__file__).parent.parent
FOLDERS = ("app", "finance", "mcp_server", "tools")
ENDINGS = {".py", ".sql", ".js", ".css"}
# An id as the app makes them (`p1`) or a single capital letter, as ids once were,
# between quotes or backticks; or two ids together.
FIXED_ID = re.compile(r"""(['"`])(?:p\d|[A-Z])\1|\b(?:p\d|[A-Z])\+(?:p\d|[A-Z])\b""")

# Lines that match and name nobody of a real household.
HARMLESS = {
    "app/components/accounts.py": ['.replace("T", " ")'],
    "app/components/break_up_view.py": ['.replace("T", " ")'],
    "finance/shortcuts.py": ["`U`"],
    # The first person of a new database, who is called "Me".
    "finance/schema.sql": ["'p1', 'Me'", "VALUES (1, 'p1')"],
    # How new ids are made, and the invented household.
    "finance/people.py": ["`p1`, `p2`", "`p2`", "`p3`"],
    "finance/sample_data.py": ['SAMPLE_PERSON_IDS = ("p1", "p2")'],
}


def source_files() -> list[Path]:
    """Every file of code in the four folders."""
    return [
        path
        for folder in FOLDERS
        for path in sorted((PROJECT / folder).rglob("*"))
        if path.suffix in ENDINGS and "__pycache__" not in path.parts
    ]


def test_no_file_holds_a_fixed_id() -> None:
    """Check: neither the code, nor the layout, nor the views."""
    found = []
    for path in source_files():
        name = path.relative_to(PROJECT).as_posix()
        for line in path.read_text(encoding="utf-8").splitlines():
            harmless = any(words in line for words in HARMLESS.get(name, []))
            if FIXED_ID.search(line) and not harmless:
                found.append(f"{name}: {line.strip()[:80]}")

    assert found == []


@pytest.mark.parametrize("text", ['"p1"', "'p2'", "`A`", "p1+p2", "owner = 'A+B'"])
def test_the_search_finds_a_fixed_id(text: str) -> None:
    """A search that finds nothing must be able to find something."""
    assert FIXED_ID.search(text)


def test_the_claude_app_is_told_nobodys_name_or_id(tmp_path: Path) -> None:
    """Check: in every reply the server can give about every waiting row."""
    names, ids = ("Quillon", "Zephyrine"), ("qq71", "zz82")
    path = tmp_path / "people.db"
    connection = db.connect(path)
    db.create_schema(connection)
    sample_data.create_sample_household(connection, ids)
    for person_id, name in zip(ids, names, strict=True):
        connection.execute(
            "UPDATE people SET name = ? WHERE person_id = ?", (name, person_id)
        )
    connection.commit()
    connection.close()

    waiting = server.waiting_rows_reply(path, only_new=False)
    replies = [waiting, server.categories_reply(path)]
    replies += [
        server.row_context_reply(path, row["row_id"]) for row in waiting["rows"]
    ]
    assert len(replies) > 2
    text = json.dumps(replies)
    for word in (*names, *ids):
        assert word not in text
