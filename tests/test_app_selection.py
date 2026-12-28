"""Tests for selecting a part: the label's words and the transactions behind it.

The most important one is `test_every_part_opens_its_own_figure`: whatever part
of whatever chart is clicked, the list that opens has the same total, to the cent.
"""

import dataclasses
import datetime
import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import dash
import pytest
from household import SAMPLE
from plotly.utils import PlotlyJSONEncoder

from app import database
from app.components import drill_down, transactions_grid
from app.components.filter_bar import SETTINGS_ID
from app.components.map_view import net_text
from app.figures import who_paid
from app.visuals import catalog, page, reading, selection
from app.visuals.visual import DrawContext, PlaceSettings, Visual
from finance import db, queries, records, transfers
from finance.account_totals import BalancePart
from finance.money import format_money
from finance.queries import ChartTarget
from tools import screenshots

# Opening every part of every chart takes long, so these run only in the full check.
# Side by side, one worker runs them all, because they share the rows they read.
pytestmark = [pytest.mark.slow, pytest.mark.xdist_group("selection")]

FIRST, SECOND = SAMPLE.person_ids
BOTH = SAMPLE.everyone_id
RANGE = ("2025-01-01", "2026-12-31")
BAR = {"person": FIRST, "currency": "USD", "start_date": RANGE[0], "end_date": RANGE[1]}


@pytest.fixture(scope="module")
def sample_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the invented household once for this file."""
    folder = tmp_path_factory.mktemp("selection")
    return screenshots.build_sample(folder, datetime.date.today())


class RememberedRows(list):
    """Rows that were read before, with the two ways the app takes them."""

    def fetchall(self) -> list[sqlite3.Row]:
        """Give every row."""
        return list(self)

    def fetchone(self) -> sqlite3.Row | None:
        """Give the first row. The app never asks for a second one this way."""
        return self[0] if self else None


@pytest.fixture(scope="module")
def answers() -> dict[tuple, RememberedRows]:
    """The answers read so far from this file's one household."""
    return {}


@pytest.fixture
def reads_once(
    sample: Path, answers: dict[tuple, RememberedRows], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ask the database each question only once, however many parts are opened.

    Hundreds of parts open the same rows of the same file, and reading them is nearly
    all the time these tests take. Only SQLite's answer is kept: choosing, converting
    and adding up the rows still runs for every part. The connection refuses to write,
    so a kept answer can never be out of date.
    """

    class ReadingOnce(sqlite3.Connection):
        """A connection that remembers what each SELECT found."""

        def execute(self, sql: str, parameters: object = ()) -> object:
            """Answer from memory when this was asked before."""
            if not sql.lstrip().upper().startswith(("SELECT", "WITH")):
                return super().execute(sql, parameters)
            values = parameters.items() if isinstance(parameters, dict) else parameters
            question = (sql, tuple(values))
            if question not in answers:
                answers[question] = RememberedRows(super().execute(sql, parameters))
            return answers[question]

    real_connect = sqlite3.connect
    monkeypatch.setattr(
        db.sqlite3,
        "connect",
        lambda *all_, **named: real_connect(*all_, **named, factory=ReadingOnce),
    )
    real_open = db.connect

    def connect_to_read(path: Path) -> sqlite3.Connection:
        """Open the household for reading only."""
        assert path == sample
        connection = real_open(path)
        connection.execute("PRAGMA query_only = ON")
        return connection

    monkeypatch.setattr(db, "connect", connect_to_read)


@pytest.fixture
def sample(sample_file: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the app at the invented household for one test."""
    monkeypatch.setattr(database, "_database_path", sample_file)
    yield sample_file


@pytest.mark.parametrize(
    ("part", "place", "expected"),
    [
        ({"kind": "spending", "category_group": "Food"}, None, "Food"),
        (
            {"kind": "spending", "category": "Groceries", "category_group": "Food"},
            None,
            "Groceries",
        ),
        ({"kind": "spending", "month": "2026-03"}, None, "Spending, March 2026"),
        ({"kind": "income", "month": "2026-03"}, None, "Income, March 2026"),
        (
            {
                "kind": "income",
                "person": FIRST,
                "source": "Wages",
                "month": "2026-03",
            },
            None,
            "Kira, Wages, March 2026",
        ),
        (
            {"kind": "spending", "counted_person": SECOND, "month": "2026-03"},
            None,
            "Paid by Lennox, March 2026",
        ),
        ({"kind": "net", "place_id": 1, "level": "city"}, "Lisbon", "Lisbon"),
        (
            {"kind": "spending", "place_id": 1, "level": "country"},
            "Portugal",
            "Portugal (country)",
        ),
        (
            {"kind": "spending", "place_id": 1, "level": "city"},
            None,
            "a place that no longer exists",
        ),
    ],
)
def test_the_words_on_the_label(part: dict, place: str | None, expected: str) -> None:
    """The words for every part that can be clicked."""
    assert selection.words(ChartTarget.from_point(part), SAMPLE, place) == expected


@pytest.mark.parametrize(
    "junk", [None, "x", {}, {"place": "one"}, {"place": 3, "part": {"kind": "income"}}]
)
def test_junk_is_no_selection(junk: object) -> None:
    """The Store may hold anything."""
    assert selection.Selection.from_store(junk, SAMPLE) is None


@pytest.mark.parametrize(
    ("part", "name", "expected"),
    [
        (BalancePart(FIRST, 3), "K Brokerage", "K Brokerage"),
        (BalancePart(SECOND), None, "Lennox"),
        (BalancePart(BOTH), None, "Kira and Lennox"),
        # An account that is gone has no words, and then the label hides.
        (BalancePart(FIRST, 999), None, None),
    ],
)
def test_the_words_for_a_balance(
    part: BalancePart, name: str | None, expected: str | None
) -> None:
    """Check: the words for a balance."""
    assert selection.words(part, SAMPLE, name) == expected


def test_a_balance_is_a_selection_but_opens_nothing() -> None:
    """Also for a request made by hand."""
    data = {"place": "one", "part": {"kind": "balance", "person": FIRST}}
    chosen = selection.Selection.from_store(data, SAMPLE)

    assert chosen.part == BalancePart(FIRST)
    visual = catalog.find("account-totals")
    settings = PlaceSettings.usual(visual)
    today = datetime.date.today()
    found = selection.address(chosen.part, visual, settings, "with_purchase", today)
    assert found is None


@pytest.mark.parametrize(
    ("part", "expected"),
    [
        ({"kind": "balance", "person": SECOND}, (False, "Lennox", True)),
        (
            {"kind": "balance", "person": FIRST, "account_id": 1},
            (False, "K Checking", True),
        ),
        ({"kind": "balance", "person": FIRST, "account_id": 999}, (True, "", False)),
    ],
)
def test_the_label_of_a_balance_has_no_link(
    sample: Path, part: dict, expected: tuple
) -> None:
    """The words and the x, and neither the link nor its dot."""
    found = page.show_label(
        {"place": "one", "part": part}, [], "with_purchase", True, []
    )

    hidden, words, _address, is_link_hidden = found
    assert (hidden, words, is_link_hidden) == expected


def test_the_address_carries_what_the_place_shows() -> None:
    """Dates, person and refund choice of the chart that was clicked."""
    visual = catalog.find("money-flow")
    settings = PlaceSettings(
        "last_month", person=SECOND, controls={"spending": "group"}
    )
    part = ChartTarget("spending", category_group='<b>"Fun" & more</b>')
    today = datetime.date(2026, 12, 24)
    address = selection.address(part, visual, settings, "on_arrival", today)
    values = {name: v[0] for name, v in parse_qs(urlsplit(address).query).items()}
    assert values == {
        "kind": "spending",
        "category_group": '<b>"Fun" & more</b>',
        "start": "2026-11-01",
        "end": "2026-11-30",
        "who": SECOND,
        "currency": "USD",
        "refunds": "on_arrival",
    }


# --- Every part opens its own figure ----------------------------------------------


def figures_of_groups(data: object, _view: str) -> dict[ChartTarget, int]:
    """The ring: each group's spending."""
    return {
        ChartTarget("spending", category_group=line.name): line.cents
        for line in data.groups
    }


def figures_of_who_paid(data: object, view: str) -> dict[ChartTarget, int]:
    """Each dot of Who paid: one person's month, or the whole month."""
    return {
        part: cents
        for line in who_paid.lines(data, view == "combined", SAMPLE)
        for part, cents in zip(line.parts, line.cents, strict=True)
    }


def figures_of_income(data: object, _view: str) -> dict[ChartTarget, int]:
    """Each bar of Income by month."""
    return {
        part: cents
        for one in data.series
        for part, cents in zip(one.parts, one.cents, strict=True)
        if cents
    }


def figures_of_streams(data: object, _view: str) -> dict[ChartTarget, int]:
    """Each stream of the Sankey, the joined ones among them."""
    streams = (*data.all_incoming, *data.all_outgoing)
    return {one.target: one.cents for one in streams if one.target}


def figures_of_places(data: object, level: str) -> dict[ChartTarget, int]:
    """Each bubble's total, not its average per week."""
    return {
        ChartTarget("spending", place_id=row["place_id"], level=level): row[
            "spend_cents"
        ]
        for row in data.bubbles.to_dict("records")
    }


def figures_of_cities(data: object, _view: str) -> dict[ChartTarget, int]:
    """The Map on Cities."""
    return figures_of_places(data, "city")


def figures_of_countries(data: object, _view: str) -> dict[ChartTarget, int]:
    """The Map on Countries."""
    return figures_of_places(data, "country")


def drawn_parts(visual: Visual, data: object, context: DrawContext) -> set[ChartTarget]:
    """Collect the parts a visual really puts on the page, as the browser gets them."""
    found = set()

    def look(value: object) -> None:
        """Look through nested dicts and lists for the notes that say what a part is."""
        if isinstance(value, dict):
            part = ChartTarget.from_point(value) if "kind" in value else None
            if part is not None:
                found.add(part)
            # The Map writes its parts into the note the browser draws from.
            for note in ("data-part", "data-map"):
                if note in value:
                    look(json.loads(value[note]))
            for inner in value.values():
                look(inner)
        elif isinstance(value, list):
            for inner in value:
                look(inner)

    drawn = visual.draw(data, context)
    look(json.loads(json.dumps(drawn, cls=PlotlyJSONEncoder)))
    return found


CLICKABLE = [
    ("where-money-went", {}, figures_of_groups),
    ("who-paid", {"view": "person"}, figures_of_who_paid),
    ("who-paid", {"view": "combined"}, figures_of_who_paid),
    ("income-by-month", {"view": "both"}, figures_of_income),
    ("income-by-month", {"view": "person"}, figures_of_income),
    ("money-flow", {"income": "person", "spending": "category"}, figures_of_streams),
    ("money-flow", {"income": "source", "spending": "group"}, figures_of_streams),
    ("map-places", {"level": "city"}, figures_of_cities),
    ("map-places", {"level": "country"}, figures_of_countries),
]


def total_line(address: str) -> str:
    """Open an address the way the Transactions page does, and read its total."""
    page = sys.modules[dash.page_registry["pages.transactions"]["module"]]
    values = {name: v[0] for name, v in parse_qs(urlsplit(address).query).items()}
    store = drill_down.narrowing_from_address(values, SAMPLE).as_store()
    settings = drill_down.bar_to_restore(store, BAR, SAMPLE) or BAR
    show = drill_down.show_for(drill_down.Narrowing.from_store(store, SAMPLE), None)
    line, _hidden = page.show_total_line(None, None, settings, None, show, store)
    return line


def amount_words(part: ChartTarget, cents: int) -> str:
    """Write a figure the way the total line does."""
    if part.kind == "net":
        return f"Net spend: {net_text(cents, 'USD')}."
    word = "Spending" if part.kind == "spending" else "Income"
    return f"{word}: {format_money(cents, 'USD')}"


@pytest.mark.parametrize("person", ("everyone", *SAMPLE.person_ids))
@pytest.mark.parametrize("refunds", ["with_purchase", "on_arrival"])
@pytest.mark.parametrize(("key", "controls", "figures_of"), CLICKABLE)
def test_every_part_opens_its_own_figure(
    dash_app: dash.Dash,
    reads_once: None,
    key: str,
    controls: dict,
    figures_of: object,
    refunds: str,
    person: str,
) -> None:
    """The total above the opened list is the clicked figure, to the cent."""
    visual = catalog.find(key)
    if person != queries.EVERYONE and not visual.has_person:
        return
    start, end = (datetime.date.fromisoformat(text) for text in RANGE)
    settings = PlaceSettings("custom", start, end, person, controls)
    today = datetime.date.today()
    data = reading.read_visual(
        visual, settings.filters(visual, today, refunds), settings.controls
    )
    view = controls.get("view", "")
    figures = figures_of(data, view)
    assert figures
    context = DrawContext(
        place="one",
        title=visual.title,
        period_text="",
        filters=settings.filters(visual, today, refunds),
        controls=settings.controls,
        group_numbers=reading.read_group_numbers(),
        household=SAMPLE,
    )
    # What can be clicked is what is checked below.
    clickable = drawn_parts(visual, data, context)
    assert clickable and clickable <= set(figures)
    for part, cents in figures.items():
        address = selection.address(part, visual, settings, refunds, today)
        line = total_line(address)
        # A month without any row has a point at zero and an empty list.
        if cents == 0 and line.startswith("Nothing matches"):
            continue
        assert amount_words(part, cents) in line, (part, line)


def test_every_clickable_chart_is_in_the_list_above() -> None:
    """A new chart with a click hint has to prove its figures too."""
    with_hint = {visual.key for visual in catalog.CATALOG if visual.hint}
    assert with_hint | {"where-money-went", "money-flow"} <= {
        key for key, _, _ in CLICKABLE
    }


def test_no_chart_gained_a_hint_line() -> None:
    """The click hint stands where one stood before, and nowhere else."""
    without = ("where-money-went", "money-flow", "person-totals", "person-transfers")
    # The Sankey's streams are clickable, but like the ring it has no hint line.
    assert [catalog.find(key).hint for key in without] == [None] * len(without)


def test_the_page_uses_the_store_of_the_bar(dash_app: dash.Dash) -> None:
    """The restored settings go into the Store every page reads."""
    dash_app.server.test_client().get("/")
    keys = [key for key in dash_app.callback_map if "filter-currency.value" in key]
    assert len(keys) == 1
    assert SETTINGS_ID in keys[0]


def test_an_edited_row_keeps_the_refund_choice_of_its_list(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note typed at a refund does not move the refund to its purchase's day."""
    path = screenshots.build_sample(tmp_path, datetime.date.today())
    monkeypatch.setattr(database, "_database_path", path)
    today = datetime.date.today()
    visual = catalog.find("money-flow")
    settings = PlaceSettings("custom", *(map(datetime.date.fromisoformat, RANGE)))
    part = ChartTarget("spending")
    address = selection.address(part, visual, settings, "on_arrival", today)
    values = {name: v[0] for name, v in parse_qs(urlsplit(address).query).items()}
    store = drill_down.narrowing_from_address(values, SAMPLE).as_store()
    bar = drill_down.bar_to_restore(store, BAR, SAMPLE) or BAR

    filters = settings.filters(visual, today, "on_arrival")
    with database.open_connection() as connection:
        listed = queries.get_transactions(
            connection, dataclasses.replace(filters, target=part)
        )
    linked = listed[listed["refund_link_id"].notna() & listed["split_id"].isna()]
    row = linked.iloc[0].to_dict()
    data = {**row, "split_id": None, "transaction_id": int(row["transaction_id"])}
    change = {"colId": "notes", "value": "SAMPLE NOTE", "oldValue": None, "data": data}

    page = sys.modules[dash.page_registry["pages.transactions"]["module"]]
    update, messages, _rows = page.save_cell_edit([change], bar, None, "all", store)
    saved = update["update"][0]
    assert messages == []
    assert saved["notes"] == "SAMPLE NOTE"
    assert saved["counts_on"] == row["counts_on"] == row["txn_date"]


# --- Who paid with money sent between people ---------------------------------------


def send_money(path: Path, day: datetime.date, cents: int) -> None:
    """Add an invented transfer from Kira's checking account to Lennox's."""
    connection = db.connect(path)
    try:
        accounts = {
            owner: connection.execute(
                "SELECT account_id FROM accounts WHERE owner = ? "
                "AND account_type = ? AND currency = ? ORDER BY account_id",
                (owner, "checking", "USD"),
            ).fetchone()[0]
            for owner in (FIRST, SECOND)
        }
        for owner, amount in ((FIRST, -cents), (SECOND, cents)):
            records.add_transaction(
                connection, accounts[owner], day, amount, "USD", "SAMPLE SENT"
            )
        transfers.detect_transfers(connection)
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize("refunds", ["with_purchase", "on_arrival"])
def test_a_dot_with_a_transfer_opens_its_own_figure(
    dash_app: dash.Dash,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refunds: str,
) -> None:
    """Also for a month the transfer takes below zero."""
    today = datetime.date.today()
    path = screenshots.build_sample(tmp_path, today)
    monkeypatch.setattr(database, "_database_path", path)
    day = datetime.date(2026, 3, 10)
    send_money(path, day, 987_654_32)

    visual = catalog.find("who-paid")
    start, end = (datetime.date.fromisoformat(text) for text in RANGE)
    settings = PlaceSettings("custom", start, end, controls={"view": "person"})
    data = reading.read_visual(
        visual, settings.filters(visual, today, refunds), settings.controls
    )
    assert data.cents[SECOND]["2026-03"] < 0 < data.cents[FIRST]["2026-03"]
    for person in (FIRST, SECOND):
        part = ChartTarget("spending", month="2026-03", counted_person=person)
        line = total_line(selection.address(part, visual, settings, refunds, today))
        paid = format_money(data.cents[person]["2026-03"], "USD")
        name = {FIRST: "Kira", SECOND: "Lennox"}[person]
        assert line.startswith(f"Paid by {name}: {paid}."), line


@pytest.mark.parametrize("refunds", ["with_purchase", "on_arrival"])
@pytest.mark.parametrize(
    "focus",
    [
        ChartTarget("spending", category_group="Food"),
        ChartTarget("spending", category="Groceries", category_group="Food"),
    ],
)
def test_every_focused_bar_opens_its_own_figure(
    dash_app: dash.Dash, sample: Path, focus: ChartTarget, refunds: str
) -> None:
    """The bars of one group or category, month by month."""
    visual = catalog.find("income-by-month")
    start, end = (datetime.date.fromisoformat(text) for text in RANGE)
    settings = PlaceSettings("custom", start, end, controls={"view": "both"})
    today = datetime.date.today()
    data = reading.read_visual(
        visual, settings.filters(visual, today, refunds), settings.controls, focus
    )
    (series,) = data.series
    assert any(series.cents)
    for part, cents in zip(series.parts, series.cents, strict=True):
        if cents:
            line = total_line(selection.address(part, visual, settings, refunds, today))
            assert amount_words(part, cents) in line, (part, line)


def test_an_edited_transfer_keeps_its_words(
    dash_app: dash.Dash, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note typed in a dot's list leaves "Received from Kira" there."""
    today = datetime.date.today()
    path = screenshots.build_sample(tmp_path, today)
    monkeypatch.setattr(database, "_database_path", path)
    send_money(path, datetime.date(2026, 3, 10), 150_000)
    filters = dataclasses.replace(
        queries.Filters.for_year(2026),
        target=ChartTarget("spending", month="2026-03", counted_person=SECOND),
    )
    with database.open_connection() as connection:
        listed = queries.get_transactions(connection, filters)
    rows = transactions_grid.transaction_rows(listed, SAMPLE)
    row = next(one for one in rows if one["paid_words"])
    change = {"colId": "notes", "value": "SAMPLE NOTE", "oldValue": None, "data": row}

    page = sys.modules[dash.page_registry["pages.transactions"]["module"]]
    bar = {**BAR, "person": "everyone"}
    update, messages, _rows = page.save_cell_edit([change], bar, None, "all", None)

    assert messages == []
    assert update["update"][0]["paid_words"] == "Received from Kira"
