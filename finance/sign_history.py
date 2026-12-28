"""Which older balances count as proven, although their check was still waiting.

How it fits the app: a balance saved by a bank sync carries a star, "sign not proven",
until the account has passed its sign check. The check is about how the bank reports the
account, so once it has passed it speaks for earlier days too (see the
constitution's money rules). Nothing stored is changed: this rule is applied when the
balances are read, so Overview, Past balances and the balance report all follow it.

A waiting balance counts as proven when all of this holds:

- a later sync of the same service, since the account was last linked, saved a balance
  that passed the check;
- both balances have the same sign (a zero fits either);
- the account has not been refused since the balance was saved.

Two kinds never lose their star, whatever comes later: a brokerage balance below zero,
and a card balance above zero from Enable Banking. Both can only be a wrong sign.

This module reads no database. Times are the stored UTC texts, which all have one form,
so comparing the texts compares the times.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from finance import sync_rows
from finance.parsers.common import CREDIT_CARD


@dataclass(frozen=True)
class SavedBalance:
    """One saved balance, as far as this rule needs it.

    Attributes:
        snapshot_id: Its row in `balance_snapshots`.
        account_id: The account.
        account_type: The account's type, or None when it has none.
        is_brokerage: True for a brokerage account. A bank account can lack a type
            too, so an empty type does not say it.
        service: The service that sent it.
        fetched_at: When it was fetched (stored UTC text).
        balance_cents: The balance.
        signs_proven: Whether the check had passed when it was saved.
    """

    snapshot_id: int
    account_id: int
    account_type: str | None
    is_brokerage: bool
    service: str
    fetched_at: str
    balance_cents: int
    signs_proven: bool


@dataclass(frozen=True)
class LinkNow:
    """An account's link as it is today.

    Attributes:
        service: The service it is linked to.
        linked_at: When it was linked (stored UTC text).
        is_refused: True when its signs were found to be wrong.
    """

    service: str
    linked_at: str
    is_refused: bool


def _can_never_be_cleared(balance: SavedBalance) -> bool:
    """Say whether a balance has a sign that such an account cannot have."""
    if balance.is_brokerage:
        return balance.balance_cents < 0
    is_card = balance.account_type == CREDIT_CARD
    is_from_enable_banking = balance.service == sync_rows.METHOD_ENABLE_BANKING
    return is_card and is_from_enable_banking and balance.balance_cents > 0


def _have_same_sign(first: int, second: int) -> bool:
    """Say whether two balances could have one sign. A zero fits either."""
    return first * second >= 0


def _is_cleared(
    waiting: SavedBalance,
    balances: Sequence[SavedBalance],
    link: LinkNow | None,
    refused_at: Iterable[str],
) -> bool:
    """Decide whether a later check speaks for one waiting balance."""
    if link is None or link.is_refused or _can_never_be_cleared(waiting):
        return False
    if any(moment >= waiting.fetched_at for moment in refused_at):
        return False
    return any(
        later.signs_proven
        and later.service == waiting.service == link.service
        and later.fetched_at >= link.linked_at
        and (later.fetched_at, later.snapshot_id)
        > (waiting.fetched_at, waiting.snapshot_id)
        and _have_same_sign(later.balance_cents, waiting.balance_cents)
        for later in balances
    )


def proven_balances(
    balances: Iterable[SavedBalance],
    links: Mapping[int, LinkNow],
    refusals: Mapping[int, Sequence[str]],
) -> set[int]:
    """Give the saved balances that count as proven.

    Args:
        balances: Every saved balance.
        links: Account id -> its link today. An account that is not linked is not in it.
        refusals: Account id -> when a sync found its signs to be wrong.

    Returns:
        The `snapshot_id` of each proven balance: those that were proven when they were
        saved, and those a later check speaks for.
    """
    by_account: dict[int, list[SavedBalance]] = defaultdict(list)
    for balance in balances:
        by_account[balance.account_id].append(balance)

    proven = set()
    for account_id, own in by_account.items():
        # Only these can clear another one; usually there are few waiting ones.
        passed = [balance for balance in own if balance.signs_proven]
        proven.update(balance.snapshot_id for balance in passed)
        for balance in own:
            if not balance.signs_proven and _is_cleared(
                balance, passed, links.get(account_id), refusals.get(account_id, ())
            ):
                proven.add(balance.snapshot_id)
    return proven
