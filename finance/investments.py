"""What each brokerage action means: money moved, a dividend, a fee, or shares.

Schwab names every row of a brokerage file with an *action*, such as "Cash Dividend".
`action_group` puts each row into exactly one of eight GROUPS by that name. Who uses it:

* `finance/market_movement.py`, which sorts what lies between two balances;
* `finance/investment_figures.py`, for dividends and for money added by year;
* `finance/transfers.py` and the balance history, to find money moved in or out.

Nothing here reads the database, the clock, or the network, so every case can be tested
with a few invented rows. A name the app does not know is never guessed at: it goes into
"Other", and whoever uses it says so on the page.
"""

# The text shown on screen for each group of brokerage actions.
GROUP_MONEY = "Money in or out"
GROUP_BUY = "Buy"
GROUP_SELL = "Sell"
GROUP_INCOME = "Dividend or interest"
GROUP_FEE = "Fee or tax"
GROUP_SHARE_MOVEMENT = "Share movement"
# A merger or a split of shares: the number of shares changes, sometimes with a little
# cash. It is neither money in or out nor a dividend.
GROUP_SHARE_CHANGE = "Merger or split"
GROUP_OTHER = "Other"

# The action names that appear in real Schwab brokerage exports. Anything
# not listed here is counted under "Other" and named on the page.
ACTION_FUNDS_RECEIVED = "Funds Received"
ACTION_WIRE_SENT = "Wire Sent"
# A deposit from outside, such as an employer. MoneyLink is Schwab's name for
# electronic transfers with other banks.
ACTION_MONEYLINK_DEPOSIT = "MoneyLink Deposit"
ACTION_JOURNAL = "Journal"
ACTION_BUY = "Buy"
ACTION_REINVEST_SHARES = "Reinvest Shares"
ACTION_SELL = "Sell"
ACTION_CASH_DIVIDEND = "Cash Dividend"
ACTION_REINVEST_DIVIDEND = "Reinvest Dividend"
ACTION_BANK_INTEREST = "Bank Interest"
ACTION_CREDIT_INTEREST = "Credit Interest"
ACTION_QUALIFIED_DIVIDEND = "Qualified Dividend"
# "Cap Gain" is short for capital gain: what a fund earned by selling shares it held.
# It pays that out like a dividend. "Pr Yr" means that it belongs to the prior year.
ACTION_LONG_TERM_GAIN_REINVEST = "Long Term Cap Gain Reinvest"
ACTION_SHORT_TERM_GAIN_REINVEST = "Short Term Cap Gain Reinvest"
ACTION_PRIOR_YEAR_LONG_TERM_GAIN = "Pr Yr Long Term Cap Gain"
ACTION_PRIOR_YEAR_SHORT_TERM_GAIN = "Pr Yr Short Term Cap Gain"
ACTION_SERVICE_FEE = "Service Fee"
ACTION_STOCK_MERGER = "Stock Merger"
ACTION_CASH_MERGER = "Cash Merger"
ACTION_CASH_MERGER_ADJUSTMENT = "Cash Merger Adj"
ACTION_CASH_IN_LIEU = "Cash In Lieu"
ACTION_STOCK_SPLIT = "Stock Split"

# Actions whose group does not depend on the rest of the row.
_GROUP_BY_ACTION = {
    ACTION_FUNDS_RECEIVED: GROUP_MONEY,
    ACTION_WIRE_SENT: GROUP_MONEY,
    ACTION_MONEYLINK_DEPOSIT: GROUP_MONEY,
    ACTION_BUY: GROUP_BUY,
    ACTION_REINVEST_SHARES: GROUP_BUY,
    ACTION_SELL: GROUP_SELL,
    ACTION_CASH_DIVIDEND: GROUP_INCOME,
    ACTION_REINVEST_DIVIDEND: GROUP_INCOME,
    ACTION_BANK_INTEREST: GROUP_INCOME,
    ACTION_CREDIT_INTEREST: GROUP_INCOME,
    ACTION_QUALIFIED_DIVIDEND: GROUP_INCOME,
    ACTION_LONG_TERM_GAIN_REINVEST: GROUP_INCOME,
    ACTION_SHORT_TERM_GAIN_REINVEST: GROUP_INCOME,
    ACTION_PRIOR_YEAR_LONG_TERM_GAIN: GROUP_INCOME,
    ACTION_PRIOR_YEAR_SHORT_TERM_GAIN: GROUP_INCOME,
    ACTION_SERVICE_FEE: GROUP_FEE,
    ACTION_STOCK_MERGER: GROUP_SHARE_CHANGE,
    ACTION_CASH_MERGER: GROUP_SHARE_CHANGE,
    ACTION_CASH_MERGER_ADJUSTMENT: GROUP_SHARE_CHANGE,
    ACTION_CASH_IN_LIEU: GROUP_SHARE_CHANGE,
    ACTION_STOCK_SPLIT: GROUP_SHARE_CHANGE,
}


def _journal_group(symbol: str, quantity: int | None, amount: int | None) -> str:
    """Decide what a Journal row is, from its shape.

    Schwab uses "Journal" both for cash moved in or out (no symbol) and for
    shares moved between accounts (a symbol and a quantity, no cash). Any
    other shape is not understood, so it is "Other".

    Args:
        symbol: The row's symbol ("" when blank).
        quantity: Shares in ten-thousandths, or None.
        amount: Cash in cents, or None.

    Returns:
        One of the `GROUP_*` texts.
    """
    if not symbol and amount is not None:
        return GROUP_MONEY
    if symbol and quantity is not None and amount is None:
        return GROUP_SHARE_MOVEMENT
    return GROUP_OTHER


def action_group(
    action: str, symbol: str, quantity: int | None, amount: int | None
) -> str:
    """Put one brokerage row in exactly one group.

    Names are matched exactly (case counts) with spaces at the ends ignored.

    Args:
        action: The action name, such as "Buy".
        symbol: The symbol ("" when blank).
        quantity: Shares in ten-thousandths, or None.
        amount: Cash in cents, or None.

    Returns:
        One of the `GROUP_*` texts.
    """
    name = action.strip()
    if name == ACTION_JOURNAL:
        return _journal_group(symbol, quantity, amount)
    return _GROUP_BY_ACTION.get(name, GROUP_OTHER)
