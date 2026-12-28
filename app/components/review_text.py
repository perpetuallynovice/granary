"""The sentences of the Review page, for the list and for the cards.

How it fits the app: the list (`review_view.py`) and Review Mode (`review_card.py`) say
the same things about a row, so the words stand here once.
"""

from finance import refund_suggestions
from finance.review_queue import FROM_MONTHLY, FROM_RULE, LikelyPurchase, ReviewRow

NO_SUGGESTION = "No suggestion"
# What decided it, for a suggestion Claude made before it had to say so itself.
CLUE_SENTENCES = {
    "name": "Claude went by the name.",
    "note": "Claude went by your note.",
    "place": "Claude went by the place and date.",
    "surrounding_rows": "Claude went by the rows around it.",
}

# Why the app thinks that a purchase belongs to a refund.
REASON_SENTENCES = {
    refund_suggestions.SAME_AMOUNT: "Same shop, about the same amount.",
    refund_suggestions.BIGGER_PURCHASE: "Same shop, a bigger purchase.",
    refund_suggestions.SAME_AMOUNT_ELSEWHERE: "Same amount at another shop.",
}


def claude_text(row: ReviewRow) -> str:
    """Write what Claude says about a row: what the shop is, then how it decided.

    Args:
        row: A row of the page.

    Returns:
        One or more sentences, or "" when Claude made no suggestion.
    """
    note = (row.claude_note or "").strip()
    if note and note[-1] not in ".!?":
        note += "."
    how = row.how_decided or CLUE_SENTENCES.get(row.claude_clue or "", "")
    return " ".join(text for text in (note, how) if text)


def why_text(row: ReviewRow) -> str:
    """Say why a row waits.

    Args:
        row: A row of the page.

    Returns:
        For example `Your rule HARBOUR asks for review and says Home goods`, or "" for
        a row that does not wait.
    """
    if row.reason is None:
        return ""
    if row.reason == FROM_MONTHLY:
        return "Monthly charge"
    if row.reason != FROM_RULE:
        return "No category"
    text = f"Your rule {row.rule_pattern} asks for review"
    # Claude suggests something else, so the rule's own category is named here.
    if row.suggestion is not None and row.suggestion.other is not None:
        text += f" and says {row.suggestion.other}"
    return text


def purchase_text(purchase: LikelyPurchase) -> str:
    """Name a likely purchase, such as `HARBOUR HARDWARE, 2026-12-03?`."""
    return f"{purchase.description}, {purchase.txn_date}?"
