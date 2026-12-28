"""Tests for the People section: figure and tables.

Every frame is hand-made with the columns that `finance/queries.py`
promises, so these tests need no database.
"""

from decimal import Decimal

import pandas as pd
from household import TWO

from app import theme
from app.components import people_view
from app.figures import who_paid
from finance import queries
from finance.money import format_money


def _text_of(component: object) -> str:
    """Collect all the text inside a Dash component, in reading order."""
    if component is None:
        return ""
    if isinstance(component, (str, int, float)):
        return str(component)
    if isinstance(component, (list, tuple)):
        return " ".join(_text_of(part) for part in component)
    return _text_of(getattr(component, "children", None))


def _rows_of(table_wrapper: object) -> list[list[str]]:
    """List the cell texts of each body row in a table component."""
    body_rows: list[list[str]] = []

    def walk(component: object) -> None:
        if isinstance(component, (list, tuple)):
            for part in component:
                walk(part)
            return
        if component is None or isinstance(component, (str, int, float)):
            return
        if type(component).__name__ == "Tbody":
            for row in component.children:
                body_rows.append([_text_of(cell) for cell in row.children])
            return
        walk(getattr(component, "children", None))

    walk(table_wrapper)
    return body_rows


def _headers_of(table_wrapper: object) -> list[str]:
    """List the header texts of a table component."""
    headers: list[str] = []

    def walk(component: object) -> None:
        if isinstance(component, (list, tuple)):
            for part in component:
                walk(part)
            return
        if component is None or isinstance(component, (str, int, float)):
            return
        if type(component).__name__ == "Th":
            headers.append(_text_of(component))
            return
        walk(getattr(component, "children", None))

    walk(table_wrapper)
    return headers


def _totals_frame(with_joint: bool = True) -> pd.DataFrame:
    """Totals for p1, p2, and optionally a p1+p2 line.

    Columns: person, earned, spent, sent, received, paid,
    rows left out, rows counted. p1 sent 870.50 and p2 sent nothing, so p2
    received 870.50 and p1 received 0.
    """
    rows = [
        ("p1", 500000, 15000 + 5000, 87050, 0, 107050, 0, 12),
        ("p2", 400000, 8000 + 2000, 0, 87050, -77050, 1, 7),
    ]
    if with_joint:
        rows.append(("p1+p2", 0, 3000, 0, 0, 3000, 0, 3))
    return pd.DataFrame(
        rows,
        columns=[
            "person",
            "earned_cents",
            "spent_cents",
            "sent_cents",
            "received_cents",
            "paid_cents",
            "rows_left_out",
            "rows_counted",
        ],
    ).assign(currency="NZD", gift_cents=0)


def _transfers_frame() -> pd.DataFrame:
    """Four transfers: one each way, one with no rate, one cross-currency."""
    return pd.DataFrame(
        {
            "txn_date": ["2026-01-05", "2026-01-09", "2026-01-12", "2026-01-15"],
            "from_person": ["p1", "p2", "p1", "p1"],
            "to_person": ["p2", "p1", "p2", "p2"],
            "from_account_name": ["K Checking", "L Checking", "K Checking", "K Broker"],
            "to_account_name": ["L Checking", "K Checking", "L Savings", "L Euro"],
            "out_amount_cents": [10000, 2500, 4000, 100000],
            "out_currency": ["NZD", "NZD", "NZD", "USD"],
            "in_amount_cents": [10000, 2500, 4000, 87050],
            "in_currency": ["NZD", "NZD", "NZD", "EUR"],
            "reporting_amount_cents": pd.array(
                [10000, 2500, None, 87050], dtype="Int64"
            ),
            "reporting_currency": ["NZD", "NZD", None, "NZD"],
            "refund_counts_on": [None, None, None, None],
        }
    )


def test_a_refund_among_the_transfers_says_what_it_is() -> None:
    """Check: no account to name, so the line says whose refund came to whom."""
    frame = (
        _transfers_frame()
        .head(1)
        .assign(from_account_name=None, refund_counts_on="2025-12-30")
    )
    row = _rows_of(people_view.transfers_section(frame, TWO))[0]
    assert row[3] == "money of Kira's refund, arrived with Lennox"
    assert row[4] == "L Checking"


def test_totals_table_lists_p1_then_p2_with_the_sent_and_received_columns() -> None:
    """Check: p1 above p2, the new headers, no p1+p2 row, no totals or shares."""
    table = people_view.totals_table(_totals_frame(), TWO)

    headers = _headers_of(table)
    assert headers == [
        "Person",
        "Income",
        "Spent",
        "Sent to other",
        "Received from other",
        "Paid",
    ]
    rows = _rows_of(table)
    assert [row[0] for row in rows] == ["Kira", "Lennox"]
    assert rows[0][1:] == [
        format_money(500000, "NZD"),
        format_money(20000, "NZD"),
        format_money(87050, "NZD"),
        format_money(0, "NZD"),
        format_money(107050, "NZD"),
    ]
    everything = _text_of(table).lower()
    for banned in ("total", "difference", "share of", "net "):
        assert banned not in everything


def test_received_from_other_is_shown_negative_and_zero_is_plain() -> None:
    """Check: 87050 received reads -870.50; nothing received reads 0.00."""
    rows = _rows_of(people_view.totals_table(_totals_frame(), TWO))
    assert rows[1][4] == "-870.50 NZD"
    assert rows[0][4] == "0.00 NZD"


def test_the_paid_formula_sentence_is_under_the_totals_table() -> None:
    """Check: one sentence says how Paid is made."""
    text = _text_of(people_view.totals_table(_totals_frame(), TWO))
    assert (
        "Paid is what each person spent, plus money sent to the other person, "
        "minus money received from them."
    ) in text


def test_joint_rows_note_counts_or_is_empty() -> None:
    """Check: the p1+p2 row count is named; none gives an empty string."""
    assert "3" in people_view.joint_rows_note(_totals_frame(), TWO)
    assert people_view.joint_rows_note(_totals_frame(with_joint=False), TWO) == ""


def test_transfers_section_rows_totals_and_sentences() -> None:
    """Check: rows, a total per direction, the new sentence, no rate, no net."""
    section = people_view.transfers_section(_transfers_frame(), TWO)

    assert len(_rows_of(section)) == 4
    text = _text_of(section)
    assert format_money(10000, "NZD") in text
    assert "Kira to Lennox" in text and "Lennox to Kira" in text
    assert (
        "Each transfer counts toward what the sender paid and is taken off what "
        "the receiver paid, so the two totals still add up to your spending."
    ) in text
    assert "not counted in what each person paid" not in text
    assert "no rate" in text.lower()
    assert "1 transfer" in text
    assert "net" not in text.lower()


def test_transfers_table_headers_and_amounts_columns() -> None:
    """Check: the headers, one amount for same currency, two for different."""
    section = people_view.transfers_section(_transfers_frame(), TWO)

    assert _headers_of(section) == [
        "Date",
        "From",
        "To",
        "From account",
        "To account",
        "Amounts",
        "Moved",
    ]
    rows = _rows_of(section)
    assert rows[0][5] == "100.00 NZD"
    assert rows[3][5] == "1,000.00 USD → 870.50 EUR"
    assert rows[3][6] == "870.50 NZD"
    assert rows[2][6] == "no rate"


def test_transfers_section_empty_is_a_plain_message() -> None:
    """Check: no transfers gives the message and no table."""
    section = people_view.transfers_section(_transfers_frame().iloc[0:0], TWO)

    assert people_view.NO_TRANSFERS_MESSAGE in _text_of(section)
    assert _rows_of(section) == []


def _ids_in(component: object) -> list[object]:
    """Collect every `id` in a component tree, in order."""
    found: list[object] = []
    if isinstance(component, (list, tuple)):
        for part in component:
            found.extend(_ids_in(part))
        return found
    if component is None or isinstance(component, (str, int, float)):
        return found
    if getattr(component, "id", None) is not None:
        found.append(component.id)
    found.extend(_ids_in(getattr(component, "children", None)))
    return found


# --- The uncategorized income warning -------------------------------------------


def _uncategorized_frame(rows: list[dict]) -> pd.DataFrame:
    """Make a table shaped like `queries.get_uncategorized_income`."""
    columns = ["person", "row_count", "amount_cents", "currency", "rows_left_out"]
    return pd.DataFrame(rows, columns=columns)


def test_the_warning_shows_per_person_with_count_amount_and_a_review_link() -> None:
    """One line per person, with the count, amount and a link to Review."""
    frame = _uncategorized_frame(
        [
            {
                "person": "p2",
                "row_count": 3,
                "amount_cents": 300000,
                "currency": "EUR",
                "rows_left_out": 0,
            }
        ]
    )
    note = people_view.uncategorized_income_note(frame, TWO)
    text = _text_of(note)
    assert "Lennox: 3 rows (3,000.00 EUR) of money into a checking account" in text
    assert "have no category and count as income." in text
    assert "Sort them on Review." in text
    link = note.children[0].children[1]
    assert link.href == "/review"


def test_the_warning_uses_the_singular_for_one_row() -> None:
    """One row reads naturally."""
    frame = _uncategorized_frame(
        [
            {
                "person": "p1",
                "row_count": 1,
                "amount_cents": 1000,
                "currency": "USD",
                "rows_left_out": 0,
            }
        ]
    )
    text = _text_of(people_view.uncategorized_income_note(frame, TWO))
    assert "Kira: 1 row (10.00 USD)" in text
    assert "has no category" in text


def test_no_such_rows_gives_no_warning() -> None:
    """An empty table gives an empty box."""
    note = people_view.uncategorized_income_note(_uncategorized_frame([]), TWO)
    assert _text_of(note) == ""


def test_the_warning_mentions_rows_with_no_exchange_rate() -> None:
    """Rows that could not be converted are named, not silently dropped."""
    frame = _uncategorized_frame(
        [
            {
                "person": "p2",
                "row_count": 2,
                "amount_cents": 1000,
                "currency": "USD",
                "rows_left_out": 1,
            }
        ]
    )
    text = _text_of(people_view.uncategorized_income_note(frame, TWO))
    assert "Lennox: 2 rows (10.00 USD, 1 with no exchange rate)" in text


# --- Who paid: the figure -----------------------------------------------------------


def _who_paid(
    cents: dict[str, list[int]], moves: tuple = (), months: int = 2
) -> queries.WhoPaid:
    """Invented payments for the first months of 2026."""
    names = [f"2026-{number:02d}" for number in range(1, months + 1)]
    by_month = {
        person: dict(zip(names, amounts, strict=True))
        for person, amounts in cents.items()
    }
    return queries.WhoPaid("USD", names, list(cents), by_month, list(moves), 0)


def test_there_is_a_line_and_a_clickable_dot_per_person_and_shared_money() -> None:
    """Check: unseen month bars carry nothing; the dots carry the person's month."""
    data = _who_paid({"p1": [170000, 0], "p2": [120000, 500], "p1+p2": [30000, 0]})
    figure = who_paid.build_who_paid_figure(data, False, TWO)

    areas, kira, lennox, shared = figure.data
    assert areas.customdata is None
    assert areas.marker.color == theme.TRANSPARENT
    assert [line.name for line in (kira, lennox, shared)] == [
        "Kira",
        "Lennox",
        "Joint: Kira and Lennox",
    ]
    assert shared.line.color == theme.SHARED_COLOR
    expected = queries.ChartTarget("spending", month="2026-01", counted_person="p1")
    assert kira.customdata[0] == expected.as_point()
    assert kira.hovertext[0] == (
        "<b>Jan 2026</b><br>Kira $1,700<br>Lennox $1,200<br>"
        "Joint: Kira and Lennox $300<br>Total $3,200"
    )
    assert areas.hovertext == kira.hovertext
    assert figure.layout.hovermode == theme.CLICKABLE_HOVER_MODE
    assert figure.layout.xaxis.spikedash == "dash"
    assert not figure.layout.showlegend


def test_combined_has_one_line_and_only_the_total() -> None:
    """Check: a dot of "Combined" opens the whole month."""
    data = _who_paid({"p1": [170000, 0], "p2": [120000, 500]})
    figure = who_paid.build_who_paid_figure(data, True, TWO)

    _areas, together = figure.data
    assert list(together.y) == [Decimal("2900.00"), Decimal("5.00")]
    assert together.hovertext[0] == "<b>Jan 2026</b><br>Total $2,900"
    expected = queries.ChartTarget("spending", month="2026-01")
    assert together.customdata[0] == expected.as_point()


def test_the_box_says_which_transfers_an_amount_holds() -> None:
    """Check: sent, received, and both ways."""
    move = queries.Move
    data = _who_paid(
        {"p1": [230000, 210000], "p2": [-90000, 5]},
        (
            move("2026-01", "p1", "p2", 150000),
            move("2026-02", "p1", "p2", 50000),
            move("2026-02", "p2", "p1", 20000),
        ),
    )
    first, second = who_paid.build_who_paid_figure(data, False, TWO).data[0].hovertext

    assert "Kira $2,300, with $1,500 sent to Lennox<br>" in first
    assert "Lennox \u2212$900, after $1,500 from Kira<br>" in first
    assert "Kira $2,100, with $500 sent to Lennox, after $200 from Lennox" in second


def test_a_month_below_zero_is_whole_and_its_zero_line_is_stronger() -> None:
    """Check: one month and three lines work too."""
    data = _who_paid({"p1": [100000], "p2": [-90000], "p1+p2": [1]}, months=1)
    figure = who_paid.build_who_paid_figure(data, False, TWO)

    low, high = figure.layout.yaxis.range
    assert low < Decimal("-900") and high > Decimal("1000")
    assert figure.layout.yaxis.zerolinecolor == theme.CHART_NEUTRAL_COLOR
    assert len(figure.data) == 4

    above = who_paid.build_who_paid_figure(_who_paid({"p1": [1, 2]}), False, TWO)
    assert above.layout.yaxis.range[0] == 0
    assert above.layout.yaxis.zerolinecolor == theme.LINE_COLOR


def test_an_axis_of_zeros_is_still_in_dollars() -> None:
    """Check: a month whose only money is a transfer, shown combined."""
    figure = who_paid.build_who_paid_figure(_who_paid({"p1": [0, 0]}), True, TWO)

    assert figure.layout.yaxis.range[1] >= Decimal("10")
