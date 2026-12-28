"""Tests for money helpers, accounts, transactions, and overrides."""

import datetime
import sqlite3
from decimal import Decimal

import pytest
from conftest import effective_row, raw_refund_link

from finance import (
    people,
    places,
    queries,
    records,
    rules,
    splits,
)
from finance.money import format_cents, require_whole_cents

DATE = datetime.date(2026, 10, 1)


@pytest.mark.parametrize("bad", [12.37, 12.0, Decimal("12.37"), "1237", True])
def test_require_whole_cents_refuses(bad: object) -> None:
    """Check: require whole cents refuses."""
    with pytest.raises(TypeError, match="must be a whole number of cents"):
        require_whole_cents(bad, "amount")


def test_require_whole_cents_accepts_int() -> None:
    """Check: require whole cents accepts int."""
    assert require_whole_cents(1237, "amount") == 1237


@pytest.mark.parametrize(
    ("cents", "text"),
    [(-8417, "-84.17"), (1, "0.01"), (-5, "-0.05"), (0, "0.00"), (250000, "2500.00")],
)
def test_format_cents(cents: int, text: str) -> None:
    """Check: format cents."""
    assert format_cents(cents) == text


@pytest.mark.parametrize("owner", ["p1", "p2", "p1+p2"])
def test_add_account_accepts_people(connection: sqlite3.Connection, owner: str) -> None:
    """Check: add account accepts people."""
    assert records.add_account(connection, "Acc", "Bank", owner, "NZD") > 0


def test_add_account_refuses_bad_owner_and_currency(
    connection: sqlite3.Connection,
) -> None:
    """Check: add account refuses bad owner and currency."""
    with pytest.raises(sqlite3.IntegrityError):
        records.add_account(connection, "A", "Bank", "X", "NZD")
    with pytest.raises(sqlite3.IntegrityError):
        records.add_account(connection, "B", "Bank", "p1", "nzd")


def stored_export_format(connection: sqlite3.Connection, account_id: int) -> object:
    """Helper: read an account's `export_format` straight from the table."""
    row = connection.execute(
        "SELECT export_format FROM accounts WHERE account_id = ?", (account_id,)
    ).fetchone()
    return row["export_format"]


def test_add_account_stores_export_format(connection: sqlite3.Connection) -> None:
    """Check: a known export format key is stored on the account."""
    new_id = records.add_account(
        connection, "Checking", "Bank", "p1", "USD", export_format="schwab_checking"
    )
    assert stored_export_format(connection, new_id) == "schwab_checking"


def test_add_account_without_format_stores_null(
    connection: sqlite3.Connection,
) -> None:
    """Check: leaving out the format stores NULL."""
    new_id = records.add_account(connection, "Old style", "Bank", "p2", "NZD")
    assert stored_export_format(connection, new_id) is None


def test_add_account_unknown_format_lists_known_keys(
    connection: sqlite3.Connection,
) -> None:
    """Check: an unknown format key is refused and the message lists the keys."""
    with pytest.raises(ValueError) as error_info:
        records.add_account(
            connection, "Mystery", "Bank", "p1", "USD", export_format="no_such_bank"
        )
    message = str(error_info.value)
    for known_key in [
        "capital_one_360_checking",
        "capital_one_card",
        "schwab_checking",
    ]:
        assert known_key in message

    # Nothing was stored for the refused account.
    assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_transaction_stored_exactly(connection, account_id) -> None:
    """Check: transaction stored exactly."""
    records.add_transaction(connection, account_id, DATE, -1237, "NZD", "Shop")
    rows = queries.get_effective_transactions(connection)
    assert len(rows) == 1
    assert rows[0]["amount_cents"] == -1237
    assert rows[0]["currency"] == "NZD"


def test_foreign_currency_kept(connection, account_id) -> None:
    """Check: foreign currency kept."""
    records.add_transaction(connection, account_id, DATE, -999, "USD", "Abroad")
    row = queries.get_effective_transactions(connection)[0]
    assert (row["amount_cents"], row["currency"]) == (-999, "USD")


def test_float_amount_and_string_date_refused(connection, account_id) -> None:
    """Check: float amount and string date refused."""
    with pytest.raises(TypeError):
        records.add_transaction(connection, account_id, DATE, -12.37, "NZD", "x")
    with pytest.raises(TypeError):
        records.add_transaction(connection, account_id, "2026-10-01", -1, "NZD", "x")


def test_manual_row_with_upload_refused(connection, account_id) -> None:
    """Check: manual row with upload refused."""
    with pytest.raises(sqlite3.IntegrityError):
        records.add_transaction(
            connection, account_id, DATE, -1, "NZD", "x", "manual", upload_id=1
        )


def test_identical_rows_both_kept(connection, account_id) -> None:
    """Check: identical rows both kept."""
    for _ in range(2):
        records.add_transaction(connection, account_id, DATE, -500, "NZD", "Coffee")
    assert len(queries.get_effective_transactions(connection)) == 2


def test_defaults_on_unsplit_row(connection, add_txn) -> None:
    """Check: defaults on unsplit row."""
    add_txn(-1237)
    row = queries.get_effective_transactions(connection)[0]
    assert row["category"] == "uncategorized"
    assert row["for_whom"] == "shared"
    assert row["paid_by"] == "p1"
    assert row["notes"] is None
    assert row["split_id"] is None


def test_override_shows_and_raw_row_unchanged(connection, add_txn) -> None:
    """Check: override shows and raw row unchanged."""
    transaction_id = add_txn(-1237)
    records.set_override(connection, transaction_id, category="gifts")
    row = queries.get_effective_transactions(connection)[0]
    assert row["category"] == "gifts"
    raw = connection.execute("SELECT * FROM transactions").fetchone()
    assert raw["amount_cents"] == -1237


def test_override_replaced_not_duplicated(connection, add_txn) -> None:
    """Check: override replaced not duplicated."""
    transaction_id = add_txn(-1237)
    records.set_override(connection, transaction_id, category="gifts")
    records.set_override(connection, transaction_id, category="food")
    assert connection.execute("SELECT COUNT(*) FROM overrides").fetchone()[0] == 1
    assert queries.get_effective_transactions(connection)[0]["category"] == "food"


def test_override_paid_by_and_for_whom(connection, add_txn) -> None:
    """Check: override paid by and for whom."""
    transaction_id = add_txn(-1237)
    records.set_override(connection, transaction_id, for_whom="personal", paid_by="p2")
    row = queries.get_effective_transactions(connection)[0]
    assert (row["for_whom"], row["paid_by"]) == ("personal", "p2")


def test_remove_override(connection, add_txn) -> None:
    """Check: remove override."""
    transaction_id = add_txn(-1237)
    records.set_override(connection, transaction_id, category="gifts")
    assert records.remove_override(connection, transaction_id) is True
    row = queries.get_effective_transactions(connection)[0]
    assert row["category"] == "uncategorized"
    assert records.remove_override(connection, transaction_id) is False


def test_override_invalid_for_whom_refused(connection, add_txn) -> None:
    """Check: override invalid for whom refused."""
    transaction_id = add_txn(-1237)
    with pytest.raises(sqlite3.IntegrityError):
        records.set_override(connection, transaction_id, for_whom="everyone")


# --- account settings ---------------------------------------------------------------


def paid_by(connection: sqlite3.Connection, transaction_id: int) -> str:
    """Helper: who the view says paid a row."""
    return connection.execute(
        "SELECT paid_by FROM v_effective_transactions WHERE transaction_id = ?",
        (transaction_id,),
    ).fetchone()[0]


def test_owner_and_long_term_are_saved(connection, account_id) -> None:
    """Check: a new account starts as not long-term."""
    sql = "SELECT owner, is_long_term FROM accounts"
    assert tuple(connection.execute(sql).fetchone()) == ("p1", 0)
    records.set_account_settings(connection, account_id, "p1+p2", True)
    assert tuple(connection.execute(sql).fetchone()) == ("p1+p2", 1)


def test_a_new_owner_keeps_a_paid_by_set_by_hand(
    connection, account_id, add_txn
) -> None:
    """Check: a new owner keeps a paid by set by hand."""
    by_default, by_hand = add_txn(-500), add_txn(-700)
    records.set_override(connection, by_hand, paid_by="p1")
    records.set_account_settings(connection, account_id, "p2", False)
    assert paid_by(connection, by_default) == "p2"
    assert paid_by(connection, by_hand) == "p1"


def test_bad_account_settings_change_nothing(connection, account_id) -> None:
    """Check: an unknown owner or account is refused."""
    with pytest.raises(ValueError, match="owner must be one of"):
        records.set_account_settings(connection, account_id, "X", True)
    with pytest.raises(ValueError, match="no account"):
        records.set_account_settings(connection, 999, "p1", True)
    row = connection.execute("SELECT owner, is_long_term FROM accounts").fetchone()
    assert tuple(row) == ("p1", 0)


def test_only_a_new_owner_gives_a_warning(connection, account_id) -> None:
    """Check: only a new owner gives a warning."""
    assert records.owner_change_warning(connection, account_id, ["p1"]) is None
    warning = records.owner_change_warning(connection, account_id, ["p2"])
    assert "from Kira to Lennox" in warning
    assert "past months included" in warning


def test_a_place_rule_is_why_the_warning_makes_an_exception(
    connection, account_id, add_txn
) -> None:
    """Check: the one way a new owner can move a household total, and it is named."""
    add_txn(-50000, description="HOUSING")
    place_id = places.add_place(connection, "Testville", 1.0, 1.0)
    places.add_stay(connection, place_id, "p2", datetime.date(2026, 1, 1))
    rules.add_rule(connection, "HOUSING", "transfer", place_id=place_id)
    filters = queries.Filters(DATE, DATE, currency="NZD")
    (line,) = queries.get_monthly_figures(connection, filters).to_dict("records")
    assert line["spent_cents"] == 50000

    warning = records.owner_change_warning(connection, account_id, ["p2"])
    assert "unless a rule for a place files a row as a transfer" in warning

    records.set_account_settings(connection, account_id, "p2", False)
    assert queries.get_monthly_figures(connection, filters).empty


# --- account types in the settings --------------------------------------------------


def stored_settings(connection: sqlite3.Connection, account_id: int) -> tuple:
    """Helper: an account's owner, long-term mark and type."""
    row = connection.execute(
        "SELECT owner, is_long_term, account_type FROM accounts WHERE account_id = ?",
        (account_id,),
    ).fetchone()
    return tuple(row)


@pytest.fixture
def brokerage_id(connection: sqlite3.Connection) -> int:
    """An invented brokerage account: its stored type is empty."""
    return records.add_account(
        connection, "Broker", "Bank", "p1", "USD", "schwab_brokerage"
    )


@pytest.mark.parametrize("new_type", ["checking", "savings", "credit_card"])
def test_owner_long_term_and_type_are_saved_together(
    connection, account_id, new_type: str
) -> None:
    """Check: owner long term and type are saved together."""
    records.set_account_settings(connection, account_id, "p2", True, new_type)
    assert stored_settings(connection, account_id) == ("p2", 1, new_type)
    # Leaving the type out keeps it.
    records.set_account_settings(connection, account_id, "p1", False)
    assert stored_settings(connection, account_id) == ("p1", 0, new_type)


def test_a_refused_type_saves_nothing_at_all(
    connection, account_id, brokerage_id: int
) -> None:
    """Check: the new owner waits too."""
    before = stored_settings(connection, account_id)
    with pytest.raises(ValueError, match="account_type must be one of"):
        records.set_account_settings(connection, account_id, "p2", True, "brokerage")
    assert stored_settings(connection, account_id) == before

    with pytest.raises(ValueError, match="brokerage account has no account type"):
        records.set_account_settings(connection, brokerage_id, "p2", True, "savings")
    assert stored_settings(connection, brokerage_id) == ("p1", 0, None)
    records.set_account_settings(connection, brokerage_id, "p2", True)
    assert stored_settings(connection, brokerage_id) == ("p2", 1, None)


@pytest.mark.parametrize(
    ("old", "new", "words"),
    [
        ("checking", "savings", None),
        ("savings", "checking", None),
        ("credit_card", "credit_card", None),
        ("credit_card", None, None),
        ("checking", "credit_card", "counts as income today and will count as a ref"),
        ("savings", "credit_card", "counts as income today and will count as a ref"),
        ("credit_card", "checking", "counts as a refund today and will count as inc"),
        ("credit_card", "savings", "counts as a refund today and will count as inc"),
    ],
)
def test_only_a_step_to_or_from_credit_card_gives_a_type_warning(
    connection, account_id, old: str, new: str | None, words: str | None
) -> None:
    """Check: only a step to or from credit card gives a type warning."""
    records.set_account_type(connection, account_id, old)
    warnings = records.settings_change_warnings(connection, account_id, ["p1"], new)
    if words is None:
        assert warnings == []
        return
    [warning] = warnings
    assert words in warning


def test_a_new_owner_and_a_card_give_both_warnings(connection, account_id) -> None:
    """Check: the owner's first."""
    records.set_account_type(connection, account_id, "checking")
    owner, account_type = records.settings_change_warnings(
        connection, account_id, ["p2"], "credit_card"
    )
    assert "from Kira to Lennox" in owner
    assert "past income and spending will change" in account_type


def test_a_bank_account_without_a_type_needs_one(
    connection, account_id, brokerage_id: int
) -> None:
    """Check: edge case; an empty type is right for a brokerage account only."""
    connection.execute("UPDATE accounts SET account_type = NULL")
    assert records.is_type_missing(connection, account_id, None) is True
    assert records.is_type_missing(connection, account_id, "savings") is False
    assert records.is_type_missing(connection, brokerage_id, None) is False
    with pytest.raises(ValueError, match="no account"):
        records.is_type_missing(connection, 999, None)


# --- A linked refund follows its purchase -------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("category", "gifts"),
        ("category", None),
        ("money_in_kind", "income"),
        ("paid_by", "p2"),
        ("funded_by", "p2"),
    ],
)
def test_inherited_fields_of_a_linked_refund_are_refused(
    connection, add_txn, field, value
) -> None:
    """Check: for a whole refund and for a piece, and nothing is stored."""
    purchase, refund, other = add_txn(-9000), add_txn(4000), add_txn(5000)
    piece, free = splits.split_transaction(
        connection, other, [splits.SplitPiece(3000), splits.SplitPiece(2000)]
    )
    raw_refund_link(connection, (refund, None), (purchase, None))
    raw_refund_link(connection, (other, piece), (purchase, None))
    before = list(connection.iterdump())
    for row in ((refund, None), (other, piece)):
        with pytest.raises(records.LinkedRefundError, match="follows its purchase"):
            records.save_correction(connection, *row, field, value)
    assert list(connection.iterdump()) == before
    # The purchase, and the refund's piece that is not linked, can still be edited.
    records.save_correction(connection, purchase, None, "category", "gifts")
    records.save_correction(connection, other, free, "category", "misc")


def test_the_note_of_a_linked_refund_stays_its_own(connection, add_txn) -> None:
    """Check: a note can be typed on the refund."""
    purchase, refund = add_txn(-9000), add_txn(4000)
    raw_refund_link(connection, (refund, None), (purchase, None))
    records.save_correction(connection, refund, None, "notes", "too small")
    assert effective_row(connection, refund)["notes"] == "too small"


# --- owners as people -------------------------------------------------------------


def _set_ids(connection: sqlite3.Connection) -> list[str]:
    """Helper: the ids of all stored sets of people."""
    rows = connection.execute("SELECT set_id FROM person_sets ORDER BY set_id")
    return [row[0] for row in rows]


@pytest.fixture
def three_people(connection: sqlite3.Connection) -> sqlite3.Connection:
    """A household with a third person (p3), who shares nothing with one other yet."""
    people.add_person(connection, "Tarek", "lime")
    return connection


def test_an_account_makes_the_set_of_its_owners(three_people) -> None:
    """Check: a refused account leaves no set behind."""
    before = _set_ids(three_people)
    for currency, owners in (("dollars", ["p2", "p3"]), ("USD", ["p2", "p9"])):
        with pytest.raises((ValueError, sqlite3.IntegrityError)):
            records.add_account_for(three_people, "One", "Bank", owners, currency)
    with pytest.raises(ValueError, match="at least one"):
        records.add_account_for(three_people, "One", "Bank", [], "USD")
    assert _set_ids(three_people) == before

    account = records.add_account_for(three_people, "One", "Bank", ["p3", "p2"], "USD")
    assert _set_ids(three_people) == sorted([*before, "p2+p3"])
    # The same people again use the same set.
    records.add_account_for(three_people, "Two", "Bank", ["p2", "p3"], "USD")
    assert len(_set_ids(three_people)) == len(before) + 1
    read = "SELECT owner FROM accounts WHERE account_id = ?"
    assert three_people.execute(read, (account,)).fetchone()[0] == "p2+p3"


def test_settings_make_the_set_of_the_new_owners(three_people) -> None:
    """Check: a refused change leaves neither a set nor half a change."""
    account = records.add_account(three_people, "One", "Bank", "p1", "USD")
    before = _set_ids(three_people)
    read = "SELECT owner, is_long_term, account_type FROM accounts WHERE account_id = ?"
    old = tuple(three_people.execute(read, (account,)).fetchone())
    for owners, kind in ((["p1", "p3"], "nonsense"), ([], None), (["p9"], None)):
        with pytest.raises(ValueError):
            records.save_settings_for(three_people, account, owners, True, kind)
    assert tuple(three_people.execute(read, (account,)).fetchone()) == old
    assert _set_ids(three_people) == before
    records.save_settings_for(three_people, account, ["p3", "p1"], True, "savings")
    new = tuple(three_people.execute(read, (account,)).fetchone())
    assert new == ("p1+p3", 1, "savings")


def test_the_warning_names_owners_who_have_no_set_yet(three_people) -> None:
    """Check: asking stores nothing; another order is no change."""
    account = records.add_account(three_people, "One", "Bank", "p1+p2", "USD")
    before = _set_ids(three_people)
    assert records.owner_change_warning(three_people, account, ["p2", "p1"]) is None
    warning = records.owner_change_warning(three_people, account, ["p3", "p2"])
    assert "from Kira and Lennox to Lennox and Tarek," in warning
    assert _set_ids(three_people) == before
    for wrong, reason in (([], "Tick at least one owner"), (["p9"], "any more")):
        with pytest.raises(ValueError, match=reason):
            records.owner_change_warning(three_people, account, wrong)
