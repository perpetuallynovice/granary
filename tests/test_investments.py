"""Tests for `finance/investments.py`: groups, figures, FIFO, holdings.

All rows are invented. Money is whole cents and shares whole ten-thousandths.
"""

import pytest

from finance import investments


@pytest.mark.parametrize(
    ("action", "expected_group"),
    [
        ("Funds Received", investments.GROUP_MONEY),
        ("Wire Sent", investments.GROUP_MONEY),
        ("MoneyLink Deposit", investments.GROUP_MONEY),
        ("Buy", investments.GROUP_BUY),
        ("Reinvest Shares", investments.GROUP_BUY),
        ("Sell", investments.GROUP_SELL),
        ("Cash Dividend", investments.GROUP_INCOME),
        ("Reinvest Dividend", investments.GROUP_INCOME),
        ("Bank Interest", investments.GROUP_INCOME),
        ("Qualified Dividend", investments.GROUP_INCOME),
        ("Credit Interest", investments.GROUP_INCOME),
        ("Long Term Cap Gain Reinvest", investments.GROUP_INCOME),
        ("Short Term Cap Gain Reinvest", investments.GROUP_INCOME),
        ("Pr Yr Long Term Cap Gain", investments.GROUP_INCOME),
        ("Pr Yr Short Term Cap Gain", investments.GROUP_INCOME),
        ("Service Fee", investments.GROUP_FEE),
        ("Stock Merger", investments.GROUP_SHARE_CHANGE),
        ("Cash Merger", investments.GROUP_SHARE_CHANGE),
        ("Cash Merger Adj", investments.GROUP_SHARE_CHANGE),
        ("Cash In Lieu", investments.GROUP_SHARE_CHANGE),
        ("Stock Split", investments.GROUP_SHARE_CHANGE),
        ("Reverse Split", investments.GROUP_OTHER),
        ("Cash merger", investments.GROUP_OTHER),
    ],
)
def test_action_group_by_name(action: str, expected_group: str) -> None:
    """Check: every action name in the table gives its group."""
    # With or without shares and an amount: the name alone decides.
    assert investments.action_group(action, "AAA1", 10000, 500) == expected_group
    assert investments.action_group(action, "AAA1", None, None) == expected_group


def test_action_names_match_exactly_but_ignore_end_spaces() -> None:
    """Check: " Buy " is Buy; "buy" and "Invented Dividend" are Other."""
    assert investments.action_group(" Buy ", "A1", 1, 1) == investments.GROUP_BUY
    assert investments.action_group("buy", "A1", 1, 1) == investments.GROUP_OTHER
    assert (
        investments.action_group("Invented Dividend", "A1", None, 5)
        == investments.GROUP_OTHER
    )


def test_journal_with_no_symbol_and_an_amount_is_money_either_way() -> None:
    """Check: a Journal of cash, positive or negative, is money in or out."""
    assert investments.action_group("Journal", "", None, 50000) == (
        investments.GROUP_MONEY
    )
    assert investments.action_group("Journal", "", None, -50000) == (
        investments.GROUP_MONEY
    )


def test_journal_with_shares_and_no_cash_is_a_share_movement() -> None:
    """Check: a Journal of shares is a share movement."""
    assert investments.action_group("Journal", "MMF1", 32100, None) == (
        investments.GROUP_SHARE_MOVEMENT
    )


def test_journal_of_any_other_shape_is_other() -> None:
    """Check: symbol and amount, or neither, is not understood."""
    assert investments.action_group("Journal", "MMF1", None, 100) == (
        investments.GROUP_OTHER
    )
    assert investments.action_group("Journal", "", None, None) == (
        investments.GROUP_OTHER
    )
