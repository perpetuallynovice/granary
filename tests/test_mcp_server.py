"""Tests for the local MCP server in `mcp_server/` (invented data only).

The server is a thin bridge: every tool opens the database, calls one function
in `finance/claude_suggestions.py`, and returns plain data. These tests build a
server on a temporary database and call its tools the way the Claude app would
(`call_tool`, which is `async`, so `asyncio.run` runs it here). They prove the
exact fields that may leave, that nothing private leaves, that no network is
used, and that a bad request is refused without changing anything.
"""

import asyncio
import datetime
import json
import re
import socket
import sqlite3
from pathlib import Path

import pytest
from conftest import add_brokerage_row

from finance import (
    db,
    extra_categories,
    places,
    records,
    refund_links,
    rules,
    transfers,
)
from mcp_server import instructions, server

PROJECT_FOLDER = Path(db.__file__).resolve().parent.parent
DAY = datetime.date(2026, 2, 3)

# The keys each reply may carry, exactly (constitution, PRIVACY).
ROW_KEYS = {
    "row_id",
    "description",
    "amount",
    "currency",
    "country",
    "notes",
    "place_name",
    "date",
}
CONTEXT_ROW_KEYS = ROW_KEYS | {"category"}
PAGE_KEYS = {"total_waiting", "total_listed", "page", "page_count", "message", "rows"}
CONTEXT_KEYS = {"row_id", "same_merchant", "same_day", "same_place"}
CATEGORY_KEYS = {"name", "group", "meaning"}
SAVE_KEYS = {"row_id", "category", "settled", "message"}


# --- Helpers ---------------------------------------------------------------------


def database_path(connection: sqlite3.Connection) -> Path:
    """Helper: the file a test connection is open on."""
    row = connection.execute("PRAGMA database_list").fetchone()
    return Path(row["file"])


def call(built_server, name: str, **arguments) -> dict:
    """Helper: call a tool like the Claude app and return its reply as a dict."""
    result = asyncio.run(built_server.call_tool(name, arguments))
    assert not result.is_error
    return result.structured_content


@pytest.fixture
def card(connection: sqlite3.Connection) -> int:
    """An invented USD credit card owned by p1."""
    return records.add_account(
        connection, "ZZ Card 4321", "Test Bank", "p1", "USD", account_type="credit_card"
    )


@pytest.fixture
def built(connection: sqlite3.Connection, card: int):
    """A server on the test database, with two waiting rows and one done row."""
    records.add_transaction(connection, card, DAY, -1450, "USD", "HARBOUR FERRY CO")
    records.add_transaction(connection, card, DAY, -900, "USD", "QUIET STREAM TV")
    done = records.add_transaction(connection, card, DAY, -500, "USD", "CORNER BAKERY")
    records.save_correction(connection, done, None, "category", "dining")
    return server.build_server(database_path(connection))


# --- The tools and their exact keys ------------------------------------------------


def test_the_server_offers_exactly_four_tools_with_descriptions(built) -> None:
    """list_tools names the four tools, each with a description for Claude."""
    tools = asyncio.run(built.list_tools())
    assert sorted(tool.name for tool in tools) == [
        "get_row_context",
        "list_categories",
        "list_waiting_rows",
        "save_suggestion",
    ]
    for tool in tools:
        assert tool.description


def test_the_server_gives_claude_the_instructions(built) -> None:
    """The instructions Claude receives are the text in `instructions.py`."""
    assert built.instructions == instructions.INSTRUCTIONS


def test_each_reply_has_exactly_the_allowed_keys(built) -> None:
    """Every tool reply (and every nested row) carries exactly the agreed keys."""
    page = call(built, "list_waiting_rows")
    assert set(page) == PAGE_KEYS
    assert len(page["rows"]) == 2
    for row in page["rows"]:
        assert set(row) == ROW_KEYS

    row_id = page["rows"][0]["row_id"]
    context = call(built, "get_row_context", row_id=row_id)
    assert set(context) == CONTEXT_KEYS
    for group in ("same_merchant", "same_day", "same_place"):
        for row in context[group]:
            assert set(row) == CONTEXT_ROW_KEYS
    assert len(context["same_day"]) == 1

    listed = call(built, "list_categories")
    assert set(listed) == {"categories"}
    assert listed["categories"]
    for entry in listed["categories"]:
        assert set(entry) == CATEGORY_KEYS

    saved = call(
        built,
        "save_suggestion",
        row_id=row_id,
        category="dining",
        note="Ferry company",
        knows_merchant=True,
        deciding_clue="name",
        how_decided="Invented reason",
    )
    assert set(saved) == SAVE_KEYS
    assert saved["settled"] is True


def test_the_reply_functions_match_the_tools(built, connection) -> None:
    """Calling the reply functions directly gives the same answer as the tool."""
    path = database_path(connection)
    direct = server.waiting_rows_reply(path)
    # JSON turns the tuples inside a reply into lists, as the tool's reply is.
    assert json.loads(json.dumps(direct)) == call(built, "list_waiting_rows")
    assert set(server.categories_reply(path)) == {"categories"}


def test_a_save_through_the_server_is_seen_by_the_next_call(built, connection) -> None:
    """Every tool opens its own connection, so a later call sees an earlier save."""
    first = call(built, "list_waiting_rows")
    row_id = first["rows"][0]["row_id"]
    call(
        built,
        "save_suggestion",
        row_id=row_id,
        category="dining",
        note="Ferry company",
        knows_merchant=False,
        deciding_clue="note",
        how_decided="Invented reason",
    )
    # Not settled (Claude did not know), so it still waits but is no longer new.
    assert row_id not in [r["row_id"] for r in call(built, "list_waiting_rows")["rows"]]
    everything = call(built, "list_waiting_rows", only_new=False)
    assert row_id in [row["row_id"] for row in everything["rows"]]
    stored = connection.execute(
        "SELECT category, knows_merchant, deciding_clue FROM category_suggestions"
        " WHERE source = 'claude'"
    ).fetchall()
    assert [tuple(r) for r in stored] == [("dining", 0, "note")]


def test_instructions_cover_every_point_in_order() -> None:
    """The instructions name the tools, the clue order, honesty and page 1."""
    text = instructions.INSTRUCTIONS
    for needed in (
        "list_categories",
        "get_row_context",
        "page 1",
        "knows_merchant",
        "deciding_clue",
        "how_decided",
        "Never write an amount, an account or a person",
        "only those category names",
    ):
        assert needed in text
    # The clue order: note, then place and date, then the same day, then name.
    assert (
        text.index("note on the row")
        < text.index("place and date")
        < text.index("the same\n   day")
        < text.index("merchant's name")
    )
    assert text.index("list_categories") < text.index("list_waiting_rows")


def test_the_save_tool_asks_how_claude_decided(built, connection) -> None:
    """The argument is required, and only what Claude SENDS is new."""
    [tool] = [t for t in asyncio.run(built.list_tools()) if t.name == "save_suggestion"]
    schema = tool.input_schema
    assert set(schema["properties"]) == {
        *("row_id", "category", "note", "knows_merchant", "deciding_clue"),
        "how_decided",
    }
    assert "how_decided" in schema["required"]

    row_id = call(built, "list_waiting_rows")["rows"][0]["row_id"]
    call(
        built,
        "save_suggestion",
        row_id=row_id,
        category="dining",
        note="Ferry company",
        knows_merchant=False,
        deciding_clue="name",
        how_decided="PRIVATE WORDS on how it was decided",
    )
    stored = connection.execute(
        "SELECT how_decided FROM category_suggestions WHERE source = 'claude'"
    ).fetchone()
    assert stored[0] == "PRIVATE WORDS on how it was decided"
    # What was saved is for Review only: no reply gives it back.
    replies = [
        call(built, "list_waiting_rows", only_new=False),
        call(built, "get_row_context", row_id=row_id),
        call(built, "list_categories"),
    ]
    assert "PRIVATE WORDS" not in json.dumps(replies)
    assert "how_decided" not in json.dumps(replies)


# --- Refusals through the server -----------------------------------------------------


def test_a_bad_save_comes_back_as_an_error_and_changes_nothing(
    built, connection
) -> None:
    """A refusal reaches Claude as a failed call carrying the finance message."""
    with pytest.raises(Exception, match="is not a row id from the list"):
        asyncio.run(
            built.call_tool(
                "save_suggestion",
                {
                    "row_id": "x",
                    "category": "dining",
                    "note": "n",
                    "knows_merchant": True,
                    "deciding_clue": "name",
                    "how_decided": "Invented reason",
                },
            )
        )
    count = connection.execute("SELECT COUNT(*) FROM category_suggestions").fetchone()
    assert count[0] == 0


def python_files_under(folder: str) -> list[Path]:
    """Helper: every `.py` file in a project folder, recursively."""
    return sorted((PROJECT_FOLDER / folder).rglob("*.py"))


def imports_of(path: Path, module_name: str) -> bool:
    """Helper: does a file import `module_name` (`import x` or `from x ...`)?"""
    pattern = re.compile(rf"^\s*(import|from)\s+{module_name}\b", re.MULTILINE)
    return pattern.search(path.read_text(encoding="utf-8")) is not None


def test_only_mcp_server_imports_mcp_and_nothing_imports_mcp_server() -> None:
    """The boundaries: `mcp` only under `mcp_server/`; the app never starts it."""
    assert python_files_under("finance")
    assert python_files_under("app")
    for folder in ("finance", "app"):
        for path in python_files_under(folder):
            assert not imports_of(path, "mcp_server"), path
            assert not imports_of(path, "mcp"), path


def test_mcp_server_holds_no_sql_and_no_print() -> None:
    """The bridge has no SQL text and never prints to standard output."""
    for path in python_files_under("mcp_server"):
        text = path.read_text(encoding="utf-8")
        assert "SELECT " not in text, path
        assert "INSERT " not in text, path
        assert "print(" not in text, path


# --- Privacy ----------------------------------------------------------------------

SECRET_ACCOUNT = "ZZSECRETACCT 9876"
SECRET_SYMBOL = "ZZINVSYM"
SECRET_BALANCE_CENTS = 98765432
FORBIDDEN_KEYS = ("account", "owner", "paid_by", "funded_by", "for_whom")


@pytest.fixture
def private_server(connection: sqlite3.Connection):
    """A server on a database full of things that must never leave."""
    card = records.add_account(
        connection, SECRET_ACCOUNT, "Test Bank", "p1", "USD", account_type="credit_card"
    )
    shared = records.add_account(
        connection, "ZZ Joint 5555", "Test Bank", "p1+p2", "USD"
    )
    lennox = records.add_account(connection, "ZZ L Card 1111", "Test Bank", "p2", "USD")
    savings = records.add_account(
        connection, "ZZ Savings 2222", "Test Bank", "p1", "USD", account_type="savings"
    )
    brokerage = records.add_account(
        connection, "ZZ Brokerage 3333", "Test Bank", "p1", "USD"
    )
    harbour = places.add_place(connection, "Test Harbour", 1.0, 2.0)
    places.add_stay(connection, harbour, "p1+p2", datetime.date(2026, 1, 1))

    # Waiting rows (some with notes and places), and categorized ones.
    waiting = [
        records.add_transaction(connection, card, DAY, -1450, "USD", "ISLAND CAFE"),
        records.add_transaction(
            connection, lennox, DAY, -2200, "USD", "UNCLEAR 4410 ZZ"
        ),
        records.add_transaction(connection, shared, DAY, -700, "USD", "ISLAND CAFE"),
    ]
    records.save_correction(connection, waiting[0], None, "notes", "lunch")
    records.save_correction(connection, waiting[1], None, "paid_by", "p1")
    done = records.add_transaction(connection, card, DAY, -300, "USD", "ISLAND CAFE")
    records.save_correction(connection, done, None, "category", "dining")
    records.save_correction(connection, done, None, "funded_by", "p2")
    # Savings rows with a distinctive "balance-sized" amount, and a transfer.
    saved = records.add_transaction(
        connection, savings, datetime.date(2025, 5, 5), SECRET_BALANCE_CENTS, "USD",
        "INTEREST ZZ",
    )  # fmt: skip
    records.save_correction(connection, saved, None, "category", "gifts")
    out_id = records.add_transaction(
        connection, card, DAY, -50000, "USD", f"PAYMENT TO {SECRET_ACCOUNT}"
    )
    in_id = records.add_transaction(
        connection, savings, DAY, 50000, "USD", "TRANSFER IN"
    )
    transfers.detect_transfers(connection)
    add_brokerage_row(
        connection, brokerage, "2026-02-03", "Buy", -123456, SECRET_SYMBOL
    )
    assert out_id and in_id
    return server.build_server(database_path(connection)), waiting


def collect_replies(built_server, waiting_ids: list[int]) -> list[dict]:
    """Helper: every tool's reply on the private database, for one sweep."""
    replies = []
    for only_new in (True, False):
        page = call(built_server, "list_waiting_rows", only_new=only_new)
        replies.append(page)
    for number in waiting_ids:
        replies.append(call(built_server, "get_row_context", row_id=str(number)))
    replies.append(call(built_server, "list_categories"))
    replies.append(
        call(
            built_server,
            "save_suggestion",
            row_id=str(waiting_ids[0]),
            category="dining",
            note="Seaside cafe",
            knows_merchant=True,
            deciding_clue="name",
            how_decided="Invented reason",
        )
    )
    return replies


def all_keys(value) -> list[str]:
    """Helper: every dict key anywhere inside nested lists and dicts."""
    keys: list[str] = []
    if isinstance(value, dict):
        for key, inner in value.items():
            keys.append(key)
            keys.extend(all_keys(inner))
    elif isinstance(value, list):
        for inner in value:
            keys.extend(all_keys(inner))
    return keys


def test_no_tool_ever_shows_an_account_person_balance_or_investment(
    private_server,
) -> None:
    """The JSON of every reply holds nothing private."""
    built_server, waiting = private_server
    replies = collect_replies(built_server, waiting)
    text = json.dumps(replies)

    for secret in (
        SECRET_ACCOUNT,
        "ZZSECRETACCT",
        "9876",
        SECRET_SYMBOL,
        "ZZ Joint",
        "ZZ L Card",
        "ZZ Savings",
        "ZZ Brokerage",
        str(SECRET_BALANCE_CENTS),
        "987654.32",
        "1234.56",
        "p1+p2",
    ):
        assert secret not in text, secret
    for key in all_keys(replies):
        assert not key.startswith("account"), key
        assert key not in FORBIDDEN_KEYS, key
    row_id_pattern = re.compile(r"^\d+(-\d+)?$")
    for reply in replies:
        for row in reply.get("rows", []):
            assert row_id_pattern.match(row["row_id"])


def test_the_transfer_row_is_never_listed_or_used_as_context(private_server) -> None:
    """The confirmed transfer (its text names the secret account) never leaves."""
    built_server, waiting = private_server
    text = json.dumps(collect_replies(built_server, waiting))
    assert "PAYMENT TO" not in text
    assert "TRANSFER IN" not in text


def test_all_four_tools_work_with_the_network_cut(private_server, monkeypatch) -> None:
    """With every socket connection refused the tools still work."""

    def refuse(*_arguments, **_keywords) -> None:
        raise OSError("the network is off in this test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    built_server, waiting = private_server
    replies = collect_replies(built_server, waiting)
    assert len(replies) == 2 + len(waiting) + 2


# --- Starting up --------------------------------------------------------------------


def test_a_missing_database_is_reported_on_standard_error(tmp_path, capsys) -> None:
    """Exit 1, a message on standard error, nothing on standard output, no file."""
    missing = tmp_path / "nothing.db"
    assert server.main(["--database", str(missing)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not found" in captured.err
    assert not missing.exists()
    assert list(tmp_path.iterdir()) == []


def test_check_lists_the_tools_on_standard_error_only(connection, card, capsys) -> None:
    """`--check` exits 0 and describes the setup on standard error alone."""
    records.add_transaction(connection, card, DAY, -1450, "USD", "ISLAND CAFE")

    code = server.main(["--database", str(database_path(connection)), "--check"])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    for tool in (
        "list_waiting_rows",
        "get_row_context",
        "list_categories",
        "save_suggestion",
    ):
        assert tool in captured.err
    assert "Waiting rows: 1" in captured.err
    assert "Example row" in captured.err
    assert "Categories:" in captured.err


def test_the_default_database_is_in_the_project_not_the_current_folder(
    tmp_path, monkeypatch
) -> None:
    """The default path comes from the server file's location."""
    monkeypatch.chdir(tmp_path)
    expected = PROJECT_FOLDER / "data" / "finance.db"
    assert server.DEFAULT_DATABASE_PATH == expected
    assert server.DEFAULT_DATABASE_PATH == (
        Path(server.__file__).resolve().parent.parent / "data" / "finance.db"
    )


def test_extra_categories_change_nothing_claude_is_shown(
    private_server, connection
) -> None:
    """With extras on rows and a rule, every reply is the same."""
    built_server, waiting = private_server
    # The first sweep saves a suggestion, which itself changes the next pages.
    collect_replies(built_server, waiting)
    before = collect_replies(built_server, waiting)

    done = connection.execute(
        "SELECT transaction_id FROM overrides WHERE category = 'dining'"
    ).fetchone()["transaction_id"]
    extra_categories.save_categories(connection, done, None, "dining", ["gifts"], True)
    extra_categories.save_categories(
        connection, waiting[0], None, "dining", ["gifts"], True
    )
    rules.add_rule(connection, "UNCLEAR", "misc", needs_review=True, extras=["gifts"])
    with_rule = collect_replies(built_server, waiting)
    [rule] = connection.execute("SELECT rule_id FROM rules").fetchall()
    rules.set_rule_categories(connection, rule["rule_id"], "misc", [])

    assert collect_replies(built_server, waiting) == with_rule
    assert set(all_keys(with_rule)) == set(all_keys(before))
    for reply in with_rule:
        for row in [*reply.get("rows", []), *reply.get("same_day", [])]:
            assert "gifts" not in row.values()


def test_a_linked_refund_adds_no_field_to_what_claude_is_shown(
    private_server, connection
) -> None:
    """The same fields, and nothing says that rows are linked."""
    built_server, waiting = private_server
    collect_replies(built_server, waiting)
    before = collect_replies(built_server, waiting)

    # Money back for a decided purchase, on the same account, linked to it.
    done = connection.execute(
        "SELECT t.* FROM transactions AS t JOIN overrides AS o USING (transaction_id)"
        " WHERE o.category = 'dining' AND t.amount_cents < 0"
    ).fetchone()
    refund = records.add_transaction(
        connection,
        done["account_id"],
        datetime.date.fromisoformat(done["txn_date"]),
        100,
        done["currency"],
        done["description"],
    )
    refund_links.link(connection, (refund, None), (done["transaction_id"], None))

    after = collect_replies(built_server, waiting)
    assert set(all_keys(after)) == set(all_keys(before))
    assert "refund" not in str(after).lower()
