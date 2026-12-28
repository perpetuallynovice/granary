"""Tests for rounding, exchange rates, and conversion (invented data only).

No test reaches the internet: fetching is tested with a fake `download`
function that records the addresses it is asked for and returns invented
replies. All rates here are made up.
"""

import datetime
import json
import logging
import re
import sqlite3
import urllib.error

import pytest
from conftest import store_rates

from finance import db, fx, money, records
from finance.fx import FetchResult, RateBook, RateRequest
from finance.sync import snapshots

NOW = datetime.datetime(2026, 10, 31, 9, 0, 0)


def day(month: int, number: int, year: int = 2025) -> datetime.date:
    """Helper: a date in 2025 unless said otherwise."""
    return datetime.date(year, month, number)


# --- Rounding -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("numerator", "denominator", "expected"),
    [(7, 2, 4), (-7, 2, -4), (5, 3, 2), (-5, 3, -2), (4, 2, 2), (0, 5, 0)],
)
def test_division_rounds_halves_away_from_zero(
    numerator: int, denominator: int, expected: int
) -> None:
    """Check: the rounding rule for halves and ordinary remainders."""
    assert money.divide_rounding_half_away(numerator, denominator) == expected


def test_division_refuses_bad_input() -> None:
    """Check: zero or negative divisors and floats are refused."""
    with pytest.raises(ValueError):
        money.divide_rounding_half_away(5, 0)
    with pytest.raises(ValueError):
        money.divide_rounding_half_away(5, -2)
    with pytest.raises(TypeError):
        money.divide_rounding_half_away(5.0, 2)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        money.divide_rounding_half_away(5, 2.0)  # type: ignore[arg-type]


# --- Converting one amount ----------------------------------------------------


def test_an_example_worked_out_by_hand() -> None:
    """Check: 100.00 NZD at 1.8 into USD at 1.08 is exactly 60.00."""
    assert fx.convert_cents(10000, 1_800_000, 1_080_000) == 6000


def test_half_cent_rounds_away_from_zero() -> None:
    """Check: 0.125 style ties go away from zero, both signs."""
    assert fx.convert_cents(25, 2_000_000, 1_000_000) == 13
    assert fx.convert_cents(-25, 2_000_000, 1_000_000) == -13


def test_odd_cents_convert_by_hand_worked_numbers() -> None:
    """Check: -84.51 NZD into USD, worked by hand.

    -8451 * 1_080_000 / 1_800_000 = -5070.6 -> -5071.
    """
    assert fx.convert_cents(-8451, 1_800_000, 1_080_000) == -5071


def test_foreign_jpy_rate_both_ways() -> None:
    """Check: a JPY-sized rate (about 162 per euro) converts exactly."""
    jpy = 162_000_000
    usd = 1_080_000
    # 1,000 USD cents -> yen: 1000 * 162e6 / 1.08e6 = 150000 exactly.
    assert fx.convert_cents(1000, usd, jpy) == 150_000
    assert fx.convert_cents(150_000, jpy, usd) == 1000


def test_same_rate_in_and_out_is_unchanged() -> None:
    """Check: converting at the same rate both ways changes nothing."""
    assert fx.convert_cents(12345, 1_234_567, 1_234_567) == 12345


# --- Reading the service's reply ------------------------------------------------------


def reply(rates: dict, base: str = "EUR") -> str:
    """Helper: an invented Frankfurter-shaped reply."""
    return json.dumps({"base": base, "rates": rates})


def test_parse_rates_response() -> None:
    """Check: a good reply gives (date, millionths) with no float."""
    text = (
        '{"base":"EUR","start_date":"2025-06-10","end_date":"2025-06-11",'
        '"rates":{"2025-06-10":{"NZD":1.8936},"2025-06-11":{"NZD":1.9}}}'
    )
    parsed = fx.parse_rates_response(text, "NZD")
    assert parsed == [(day(6, 10), 1_893_600), (day(6, 11), 1_900_000)]
    assert all(type(millionths) is int for _, millionths in parsed)


def test_six_decimals_accepted_seven_refused() -> None:
    """Check: a rate is never rounded, so 7 decimals fail."""
    assert fx.parse_rates_response(reply({"2025-06-10": {"NZD": 1.123456}}), "NZD") == [
        (day(6, 10), 1_123_456)
    ]
    with pytest.raises(ValueError):
        fx.parse_rates_response(reply({"2025-06-10": {"NZD": 1.1234567}}), "NZD")


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '{"base":"EUR"}',
        '{"base":"USD","rates":{}}',
        "[]",
        '{"base":"EUR","rates":{"2025-06-10":5}}',
        '{"base":"EUR","rates":{"2025-06-10":{"NZD":0}}}',
        '{"base":"EUR","rates":{"2025-06-10":{"NZD":1e-7}}}',
    ],
)
def test_bad_replies_raise_value_error(text: str) -> None:
    """Check: replies in the wrong shape are refused."""
    with pytest.raises(ValueError):
        fx.parse_rates_response(text, "NZD")


def test_a_day_without_the_currency_is_skipped() -> None:
    """Check: days that do not list the currency are left out."""
    text = reply({"2025-06-10": {"AUD": 1.6}, "2025-06-11": {"NZD": 1.9}})
    assert fx.parse_rates_response(text, "NZD") == [(day(6, 11), 1_900_000)]


# --- The rate book ------------------------------------------------------------


def book() -> RateBook:
    """Helper: NZD rates on Fri 2025-06-06 and Mon 2025-06-16 only."""
    return RateBook({"NZD": [day(6, 6), day(6, 16)]}, {"NZD": [1_800_000, 1_900_000]})


def test_exact_date_and_missing_day_use_the_earlier_rate() -> None:
    """Check: a Saturday uses Friday's rate."""
    assert book().rate_on("NZD", day(6, 6)) == 1_800_000
    saturday = day(6, 7)
    assert saturday.weekday() == 5
    assert book().rate_on("NZD", saturday) == 1_800_000


def test_the_gap_limit_is_seven_days() -> None:
    """Check: 7 days old is used, 8 days old is not, a later rate never is."""
    assert book().rate_on("NZD", day(6, 13)) == 1_800_000
    assert book().rate_on("NZD", day(6, 14)) is None
    assert book().rate_on("NZD", day(6, 5)) is None


def test_euro_and_unknown_currencies() -> None:
    """Check: EUR is always one million; an unknown currency has no rate."""
    assert book().rate_on("EUR", day(1, 1)) == fx.EURO_RATE_MILLIONTHS
    assert book().rate_on("CHF", day(6, 6)) is None


def test_load_rate_book_reads_stored_rates(connection: sqlite3.Connection) -> None:
    """Check: stored rates come back sorted and usable."""
    store_rates(
        connection, {("2025-06-10", "NZD"): 1_900_000, ("2025-06-06", "NZD"): 1_800_000}
    )
    loaded = fx.load_rate_book(connection, {"NZD", "EUR"})
    assert loaded.rate_on("NZD", day(6, 9)) == 1_800_000
    assert loaded.rate_on("NZD", day(6, 10)) == 1_900_000


# --- Converting rows ----------------------------------------------------------


def full_book() -> RateBook:
    """Helper: invented NZD and USD rates on 2025-06-10 (and USD only on 06-11)."""
    return RateBook(
        {"NZD": [day(6, 10)], "USD": [day(6, 10), day(6, 11)]},
        {"NZD": [1_800_000], "USD": [1_080_000, 1_080_000]},
    )


def whole_row(cents: int, currency: str = "NZD", when: str = "2025-06-10") -> dict:
    """Helper: an effective whole row as a dict."""
    return {
        "transaction_id": 1,
        "split_id": None,
        "txn_date": when,
        "currency": currency,
        "amount_cents": cents,
        "original_amount_cents": cents,
    }


def test_same_currency_row_needs_no_rate() -> None:
    """Check: a row in the reporting currency is copied unchanged."""
    rows = [whole_row(-1234, "USD", "2030-01-01")]
    converted = fx.add_reporting_amounts(rows, [], "USD", RateBook())
    assert converted[0]["reporting_amount_cents"] == -1234
    assert converted[0]["reporting_currency"] == "USD"


def test_foreign_row_is_converted_and_inputs_are_not_changed() -> None:
    """Check: an NZD row gets the hand-worked USD amount."""
    rows = [whole_row(10000)]
    converted = fx.add_reporting_amounts(rows, [], "USD", full_book())
    assert converted[0]["reporting_amount_cents"] == 6000
    assert "reporting_amount_cents" not in rows[0]


def test_no_rate_gives_none() -> None:
    """Check: a row with no rate has no converted amount."""
    rows = [whole_row(10000, when="2025-08-01")]
    converted = fx.add_reporting_amounts(rows, [], "USD", full_book())
    assert converted[0]["reporting_amount_cents"] is None


def piece(split_id: int, cents: int, receipt_cents: int = -10000) -> dict:
    """Helper: one piece of a 100.00 NZD receipt."""
    return {
        "transaction_id": 7,
        "split_id": split_id,
        "txn_date": "2025-06-10",
        "currency": "NZD",
        "amount_cents": cents,
        "original_amount_cents": receipt_cents,
    }


@pytest.mark.parametrize("sign", [1, -1])
def test_foreign_split_pieces_add_up(sign: int) -> None:
    """Check: pieces add up exactly to the converted receipt."""
    # An awkward rate pair, so the converted total does not divide evenly.
    awkward = RateBook(
        {"NZD": [day(6, 10)], "USD": [day(6, 10)]},
        {"NZD": [1_777_777], "USD": [1_083_333]},
    )
    pieces = [piece(1, sign * 3333), piece(2, sign * 3333), piece(3, sign * 3334)]
    for one in pieces:
        one["original_amount_cents"] = sign * 10000
    converted = fx.add_reporting_amounts(list(pieces), pieces, "USD", awkward)

    expected_total = fx.convert_cents(sign * 10000, 1_777_777, 1_083_333)
    amounts = [row["reporting_amount_cents"] for row in converted]
    assert sum(amounts) == expected_total
    assert all(amount * sign >= 0 for amount in amounts)


def test_foreign_split_piece_without_a_rate_is_none() -> None:
    """Check: a receipt with no rate leaves all its pieces without a rate."""
    pieces = [piece(1, -5000), piece(2, -5000)]
    for one in pieces:
        one["txn_date"] = "2025-09-01"
    converted = fx.add_reporting_amounts(list(pieces), pieces, "USD", full_book())
    assert [row["reporting_amount_cents"] for row in converted] == [None, None]


# --- Planning what to fetch ---------------------------------------------------


def test_dates_already_covered_are_not_asked_for() -> None:
    """Check: a stored rate within 7 days covers a date."""
    needed = [("NZD", day(6, 8)), ("NZD", day(6, 13))]
    assert fx.plan_rate_requests(needed, book()) == []


def test_unmet_dates_close_together_make_one_request() -> None:
    """Check: dates 0-7 days apart form one request from first-7 to last."""
    needed = [("USD", day(8, 1)), ("USD", day(8, 8)), ("USD", day(8, 3))]
    requests = fx.plan_rate_requests(needed, RateBook())
    assert requests == [RateRequest("USD", day(7, 25), day(8, 8))]


def test_dates_eight_or_more_days_apart_make_two_requests() -> None:
    """Check: a gap of 8 days splits the request."""
    needed = [("USD", day(8, 1)), ("USD", day(8, 9))]
    requests = fx.plan_rate_requests(needed, RateBook())
    assert requests == [
        RateRequest("USD", day(7, 25), day(8, 1)),
        RateRequest("USD", day(8, 2), day(8, 9)),
    ]


def test_the_euro_is_never_requested() -> None:
    """Check: EUR needs no rate row."""
    assert fx.plan_rate_requests([("EUR", day(8, 1))], RateBook()) == []


# --- Fetching (with a fake download) ------------------------------------------

URL_PATTERN = re.compile(
    r"^https://api\.frankfurter\.dev/v1/\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}"
    r"\?symbols=[A-Z]{3}$"
)


class FakeDownload:
    """A stand-in for `web.download_text` that records what it is asked for."""

    def __init__(self, replies: dict[str, str | Exception]) -> None:
        """Remember the reply (or error) to give for each currency code."""
        self.replies = replies
        self.urls: list[str] = []

    def __call__(self, url: str) -> str:
        """Record the address, then return or raise the invented outcome."""
        self.urls.append(url)
        symbol = url.rsplit("=", 1)[1]
        outcome = self.replies[symbol]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture
def nzd_rows(connection: sqlite3.Connection) -> None:
    """Invented NZD rows (and a USD row) on two dates."""
    nz = records.add_account(connection, "NZ Account", "Test Bank", "p2", "NZD")
    us = records.add_account(connection, "US Account", "Test Bank", "p1", "USD")
    for when in (day(6, 10), day(6, 11)):
        records.add_transaction(connection, nz, when, -5000, "NZD", "TEST SHOP")
    records.add_transaction(connection, us, day(6, 10), -700, "USD", "TEST SHOP")


GOOD_REPLIES = {
    "NZD": reply({"2025-06-10": {"NZD": 1.8}, "2025-06-11": {"NZD": 1.81}}),
    "USD": reply({"2025-06-10": {"USD": 1.08}, "2025-06-11": {"USD": 1.09}}),
}


def test_fetch_stores_what_is_needed_and_sends_only_dates_and_codes(
    connection, nzd_rows
) -> None:
    """Check: every address holds only dates and one currency code."""
    fake = FakeDownload(dict(GOOD_REPLIES))
    result = fx.fetch_missing_rates(connection, "USD", download=fake, now=NOW)

    assert result == FetchResult(4, [])
    assert sorted(fake.urls) == [
        "https://api.frankfurter.dev/v1/2025-06-03..2025-06-11?symbols=NZD",
        "https://api.frankfurter.dev/v1/2025-06-03..2025-06-11?symbols=USD",
    ]
    for url in fake.urls:
        assert URL_PATTERN.match(url)
    stored = connection.execute(
        "SELECT * FROM fx_rates WHERE currency = 'NZD' ORDER BY rate_date"
    ).fetchall()
    assert [row["per_euro_millionths"] for row in stored] == [1_800_000, 1_810_000]
    assert stored[0]["source"] == fx.RATE_SOURCE
    assert stored[0]["fetched_at"] == "2026-10-31T09:00:00"


def test_a_second_fetch_asks_for_nothing(connection, nzd_rows) -> None:
    """Check: rates already stored are not requested again."""
    fx.fetch_missing_rates(connection, "USD", FakeDownload(dict(GOOD_REPLIES)), NOW)
    second = FakeDownload({})
    assert fx.fetch_missing_rates(connection, "USD", second, NOW) == FetchResult(0, [])
    assert second.urls == []


def test_a_stored_rate_is_never_overwritten(connection, nzd_rows) -> None:
    """Check: a different number from the service for a stored day is ignored."""
    connection.execute(
        "INSERT INTO fx_rates VALUES ('2025-06-10', 'NZD', 1700000, 'old', 'old')"
    )
    fx.fetch_missing_rates(connection, "USD", FakeDownload(dict(GOOD_REPLIES)), NOW)
    kept = connection.execute(
        "SELECT per_euro_millionths, source FROM fx_rates"
        " WHERE currency = 'NZD' AND rate_date = '2025-06-10'"
    ).fetchone()
    assert (kept[0], kept[1]) == (1_700_000, "old")


def test_offline_keeps_working(connection, nzd_rows, caplog) -> None:
    """Check: no internet gives a result, not an exception, and logs nothing."""
    offline = FakeDownload(
        {"NZD": urllib.error.URLError("offline"), "USD": urllib.error.URLError("x")}
    )
    with caplog.at_level(logging.DEBUG):
        result = fx.fetch_missing_rates(connection, "USD", offline, NOW)
    assert result == FetchResult(0, ["NZD", "USD"])
    assert caplog.records == []
    assert connection.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0] == 0


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.HTTPError("u", 404, "not found", {}, None),  # type: ignore[arg-type]
        "this is not json",
        reply({"2025-06-10": {"NZD": 1.1234567}}),
        TimeoutError(),
    ],
)
def test_one_failing_currency_does_not_stop_the_others(
    connection, nzd_rows, failure
) -> None:
    """Check: the failed currency is named; the other is still stored."""
    replies = dict(GOOD_REPLIES)
    replies["NZD"] = failure
    result = fx.fetch_missing_rates(connection, "USD", FakeDownload(replies), NOW)
    assert result.failed_currencies == ["NZD"]
    assert result.rates_stored == 2
    currencies = connection.execute("SELECT DISTINCT currency FROM fx_rates").fetchall()
    assert [row[0] for row in currencies] == ["USD"]


def test_fetching_with_only_reporting_currency_rows_asks_for_nothing(
    connection,
) -> None:
    """Check: no foreign rows means no requests."""
    us = records.add_account(connection, "US Account", "Test Bank", "p1", "USD")
    records.add_transaction(connection, us, day(6, 10), -700, "USD", "TEST SHOP")
    fake = FakeDownload({})
    assert fx.fetch_missing_rates(connection, "USD", fake, NOW) == FetchResult(0, [])
    assert fake.urls == []


# --- Flight costs ------------------------------------------------------------


def add_flight_with_manual_cost(
    connection: sqlite3.Connection, currency: str | None, cents: int | None
) -> None:
    """Store two invented airports and one flight with an optional manual cost."""
    connection.execute(
        "INSERT OR IGNORE INTO airports (code, name, latitude, longitude)"
        " VALUES ('AAA', 'Airport A', 1, 1), ('BBB', 'Airport B', 2, 2)"
    )
    connection.execute(
        "INSERT INTO flights (origin_code, destination_code, kind, depart_date,"
        " manual_cost_cents, manual_cost_currency, travelers)"
        " VALUES ('AAA', 'BBB', 'one_way', '2026-03-14', ?, ?, 'p1+p2')",
        (cents, currency),
    )


def test_rates_needed_includes_a_manual_flight_cost(connection) -> None:
    """A manual NZD cost needs NZD and USD rates on the departure date."""
    add_flight_with_manual_cost(connection, "NZD", 10000)
    needed = fx._rates_needed(connection, "USD")
    assert ("NZD", datetime.date(2026, 3, 14)) in needed
    assert ("USD", datetime.date(2026, 3, 14)) in needed


def test_a_manual_cost_in_the_reporting_currency_needs_nothing(connection) -> None:
    """No conversion, so no rates are asked for."""
    add_flight_with_manual_cost(connection, "USD", 10000)
    assert fx._rates_needed(connection, "USD") == []


def test_convert_on_date_uses_that_dates_rate(connection) -> None:
    """100.00 NZD at 1.8 into USD at 1.08 is 60.00; a later date has its own rate."""
    store_rates(
        connection,
        {
            ("2026-03-14", "USD"): 1_080_000,
            ("2026-03-14", "NZD"): 1_800_000,
            ("2026-03-20", "USD"): 1_000_000,
            ("2026-03-20", "NZD"): 2_000_000,
        },
    )
    march_14 = datetime.date(2026, 3, 14)
    march_20 = datetime.date(2026, 3, 20)
    assert fx.convert_on_date(connection, 10000, "NZD", march_14, "USD") == 6000
    assert fx.convert_on_date(connection, 10000, "NZD", march_20, "USD") == 5000


def test_convert_on_date_same_currency_and_no_rate(connection) -> None:
    """The same currency needs no rate; a missing rate gives None."""
    when = datetime.date(2026, 3, 14)
    assert fx.convert_on_date(connection, 1234, "USD", when, "USD") == 1234
    assert fx.convert_on_date(connection, 1234, "NZD", when, "USD") is None


def test_fetching_asks_for_a_manual_flight_costs_dates(connection) -> None:
    """The fetch plan includes the flight's currency and departure date."""
    add_flight_with_manual_cost(connection, "NZD", 10000)
    requested: list[str] = []

    def fake_download(url: str) -> str:
        requested.append(url)
        raise urllib.error.URLError("no network in tests")

    fx.fetch_missing_rates(connection, "USD", download=fake_download, now=NOW)
    assert any("NZD" in url and "2026-03-14" in url for url in requested)


def test_rates_needed_includes_brokerage_rows_in_another_currency(connection) -> None:
    """Point 8: a brokerage row's date needs rates when its currency differs."""
    from conftest import load_sample_brokerage

    load_sample_brokerage(connection)

    # USD rows under a USD reporting currency need nothing.
    assert fx._rates_needed(connection, "USD") == []

    # Under EUR, the first deposit's date needs the USD and EUR rates.
    needed = fx._rates_needed(connection, "EUR")
    assert ("USD", datetime.date(2025, 1, 10)) in needed
    assert ("EUR", datetime.date(2025, 1, 10)) in needed


# --- Looking a rate up with its date -----------------------------------------------


def invented_rate_book() -> RateBook:
    """Helper: USD rates for Friday 2025-06-06 and Monday 2025-06-09 only."""
    dates = [datetime.date(2025, 6, 6), datetime.date(2025, 6, 9)]
    return RateBook(
        dates_by_currency={"USD": dates},
        rates_by_currency={"USD": [1_080_000, 1_090_000]},
    )


def test_lookup_on_a_saturday_returns_fridays_rate_and_date() -> None:
    """Check: the weekend rule gives the date of the rate that was really used."""
    found = invented_rate_book().lookup("USD", datetime.date(2025, 6, 7))
    assert found == fx.RateFound(datetime.date(2025, 6, 6), 1_080_000)


def test_lookup_on_a_stored_date_returns_that_date() -> None:
    """Check: an exact date wins over an earlier one."""
    found = invented_rate_book().lookup("USD", datetime.date(2025, 6, 9))
    assert found == fx.RateFound(datetime.date(2025, 6, 9), 1_090_000)


def test_lookup_more_than_a_week_after_the_last_rate_is_none() -> None:
    """Check: 8 days after the last stored rate is too old."""
    assert invented_rate_book().lookup("USD", datetime.date(2025, 6, 17)) is None
    assert invented_rate_book().lookup("USD", datetime.date(2025, 6, 16)) is not None


def test_lookup_before_the_first_rate_is_none() -> None:
    """Check: a later rate is never used for an earlier date."""
    assert invented_rate_book().lookup("USD", datetime.date(2025, 6, 5)) is None


def test_lookup_of_the_euro_is_always_found_on_the_date_asked() -> None:
    """Check: the euro needs no stored rate."""
    on_date = datetime.date(2025, 1, 1)
    found = invented_rate_book().lookup("EUR", on_date)
    assert found == fx.RateFound(on_date, 1_000_000)


def test_lookup_of_an_unknown_currency_is_none() -> None:
    """Check: a currency with no stored rates has no rate."""
    assert invented_rate_book().lookup("NZD", datetime.date(2025, 6, 9)) is None


def test_rate_on_still_returns_just_the_rate() -> None:
    """Check: `rate_on` is unchanged for its callers."""
    assert invented_rate_book().rate_on("USD", datetime.date(2025, 6, 7)) == 1_080_000


# --- Rates that transfer matching needs ----------------------------------------------


def test_rates_needed_covers_every_money_out_date_across_currencies(
    connection,
) -> None:
    """Check: with USD and EUR accounts, each money-out date needs USD, even for USD."""
    from conftest import add_brokerage_row

    usd = records.add_account(connection, "US Account", "Test Bank", "p1", "USD")
    records.add_account(connection, "EU Account", "Test Bank", "p2", "EUR")
    brokerage = records.add_account(
        connection,
        "US Brokerage",
        "Test Brokerage",
        "p1",
        "USD",
        export_format="schwab_brokerage",
    )
    records.add_transaction(connection, usd, day(6, 10), -100000, "USD", "WIRE OUT")
    add_brokerage_row(connection, brokerage, "2025-06-12", "Wire Sent", -50000)
    # A money-in row does not need a rate for matching.
    records.add_transaction(connection, usd, day(6, 20), 700, "USD", "SOMETHING IN")

    needed = fx._rates_needed(connection, "USD")
    assert ("USD", day(6, 10)) in needed
    assert ("USD", day(6, 12)) in needed
    assert ("USD", day(6, 20)) not in needed

    asked = FakeDownload({"USD": reply({"2025-06-10": {"USD": 1.08}})})
    fx.fetch_missing_rates(connection, "USD", download=asked, now=NOW)
    assert any("symbols=USD" in url for url in asked.urls)


def test_rates_needed_asks_for_nothing_extra_with_one_currency(connection) -> None:
    """Check: only one account currency means no matching rates are needed."""
    usd = records.add_account(connection, "US Account", "Test Bank", "p1", "USD")
    records.add_transaction(connection, usd, day(6, 10), -100000, "USD", "WIRE OUT")
    assert fx._rates_needed(connection, "USD") == []
    fake = FakeDownload({})
    assert fx.fetch_missing_rates(connection, "USD", fake, NOW) == FetchResult(0, [])
    assert fake.urls == []


# --- the fetch after a sync ---------------------------------------------------------

WEDNESDAY = datetime.date(2026, 12, 16)
SYNC_TIME = datetime.datetime(2026, 12, 16, 12, 0, tzinfo=datetime.UTC)


def save_euro_balance(connection, as_of: datetime.date) -> None:
    """Helper: an invented EUR account with one saved balance and holding."""
    account = records.add_account(connection, "Euro", "Test Bank", "p2", "EUR")
    fund = snapshots.HoldingReading("AAA1", "FUND", 1, 500, None, "EUR")
    found = snapshots.AccountSnapshot("EUR", as_of, 500, None, [fund])
    with db.write_transaction(connection):
        snapshots.insert_snapshot(
            connection, account, None, "simplefin", found, True, SYNC_TIME
        )


def store(connection, *days: datetime.date) -> None:
    """Helper: an invented dollar rate on each day."""
    fx.store_rates(connection, "USD", [(day, 1_080_000) for day in days], "now")


def usd_reply(*days: datetime.date) -> str:
    """Helper: the service's reply with a dollar rate on each day."""
    return reply({day.isoformat(): {"USD": 1.09} for day in days})


def test_a_saved_balances_day_is_asked_for(connection) -> None:
    """Check: one request, holding only dates and a code."""
    save_euro_balance(connection, WEDNESDAY)
    fake = FakeDownload({"USD": usd_reply(WEDNESDAY)})

    assert fx.fetch_rates_after_sync(connection, fake, SYNC_TIME) == FetchResult(1, [])

    assert fake.urls == [
        "https://api.frankfurter.dev/v1/2026-12-09..2026-12-16?symbols=USD"
    ]
    assert URL_PATTERN.match(fake.urls[0])
    again = FakeDownload({})
    assert fx.fetch_rates_after_sync(connection, again, SYNC_TIME) == FetchResult(0, [])
    assert again.urls == []


def test_dollar_rows_get_rates_for_showing_euros(connection) -> None:
    """Check: both currencies amounts can be shown in."""
    us = records.add_account(connection, "US", "Test Bank", "p1", "USD")
    records.add_transaction(connection, us, WEDNESDAY, -700, "USD", "TEST")
    fake = FakeDownload({"USD": usd_reply(WEDNESDAY)})
    assert fx.fetch_rates_after_sync(connection, fake, SYNC_TIME).rates_stored == 1


def test_a_borrowed_rate_is_replaced_once_the_days_own_rate_is_out(connection) -> None:
    """Check: a morning sync's rate from the day before is not kept for good."""
    save_euro_balance(connection, WEDNESDAY)
    store(connection, WEDNESDAY - datetime.timedelta(days=1))
    book = fx.load_rate_book(connection, {"USD"})
    assert book.lookup("USD", WEDNESDAY).rate_date != WEDNESDAY

    fake = FakeDownload({"USD": usd_reply(WEDNESDAY)})
    fx.fetch_rates_after_sync(connection, fake, SYNC_TIME)

    book = fx.load_rate_book(connection, {"USD"})
    assert book.lookup("USD", WEDNESDAY).rate_date == WEDNESDAY


def test_a_weekend_is_happy_with_fridays_rate(connection) -> None:
    """Check: no request for a day that never gets a rate."""
    sunday = datetime.date(2026, 12, 13)
    save_euro_balance(connection, sunday)
    store(connection, datetime.date(2026, 12, 11))
    fake = FakeDownload({})
    fx.fetch_rates_after_sync(connection, fake, SYNC_TIME)
    assert fake.urls == []


def test_a_bank_holiday_is_not_asked_for_for_ever(connection) -> None:
    """Check: after ten days the borrowed rate is accepted."""
    holiday = datetime.date(2026, 12, 2)
    save_euro_balance(connection, holiday)
    store(connection, holiday - datetime.timedelta(days=1))
    ten_days_on = SYNC_TIME - datetime.timedelta(days=4)
    for when, requests in ((ten_days_on, 1), (SYNC_TIME, 0)):
        fake = FakeDownload({"USD": usd_reply()})
        fx.fetch_rates_after_sync(connection, fake, when)
        assert len(fake.urls) == requests


def test_a_future_flight_asks_for_nothing_until_its_day(connection) -> None:
    """Check: nobody has published the rate of a day that has not come yet."""
    add_flight_with_manual_cost(connection, "USD", 30000)
    before = datetime.datetime(2026, 1, 10, 12, 0, tzinfo=datetime.UTC)
    fake = FakeDownload({})
    assert fx.fetch_rates_after_sync(connection, fake, before) == FetchResult(0, [])
    assert fake.urls == []

    departure = datetime.date(2026, 3, 14)
    fake = FakeDownload({"USD": usd_reply(departure - datetime.timedelta(days=1))})
    after = datetime.datetime(2026, 3, 16, 12, 0, tzinfo=datetime.UTC)
    assert fx.fetch_rates_after_sync(connection, fake, after) == FetchResult(1, [])


def test_a_reply_without_the_rates_counts_as_failed(connection) -> None:
    """Check: a past day still has no usable rate, however polite the answer."""
    save_euro_balance(connection, WEDNESDAY)
    fake = FakeDownload({"USD": usd_reply()})
    result = fx.fetch_rates_after_sync(connection, fake, SYNC_TIME)
    assert result == FetchResult(0, ["USD"])
