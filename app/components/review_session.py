"""What the Review page remembers without storing it in the database.

How it fits the app: "Delay" puts a row at the end "for now", and "Not now" stops one
question "for now". Now means: in this browser tab, until it is closed. Such things
must not outlive the tab, so they are kept here, in the running app's memory. Closing
the app forgets them as well.

Each tab has a random *tab code*, kept by the browser in its "session storage": a small
box that every tab has for itself, that survives a reload, and that is emptied when the
tab closes. The code says nothing about any row; it only finds the tab's list here.

The *Undo steps* are here too: what is needed to take the last choice back, under a
random code that only the Undo button carries. So two tabs each undo their own choice.

A word for a beginner: a *lock* lets only one thread at a time through. The app answers
several requests at once, each in its own thread, and two of them may change these lists
at the same moment.
"""

import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, field

from finance.bulk_categories import UndoNote
from finance.refund_guards import RowRef

# Older tabs and older steps are forgotten, so the memory never grows without end.
TABS_KEPT = 50
STEPS_KEPT = 20

# What an Undo step takes back.
CATEGORIES = "categories"
DELAY = "delay"
LINK = "link"
NO_PURCHASE = "no purchase"
SHOP_STOPPED = "shop stopped"


@dataclass
class TabMemory:
    """What one browser tab was told.

    Attributes:
        delayed: The keys of the delayed rows, the one delayed first at the front.
        not_now: The shops for which "Not now" was pressed.
        last: What Review Mode said after the last choice, with its Undo.
    """

    delayed: list[str] = field(default_factory=list)
    not_now: set[str] = field(default_factory=set)
    last: object | None = None


@dataclass(frozen=True)
class UndoStep:
    """How to take one choice back. Only what its kind needs is filled in.

    Attributes:
        kind: One of the kinds above.
        row_key: The row the choice was about, so that its card can come back.
        note: For `CATEGORIES`, what each row had before.
        earlier_position: For `DELAY`, where the row stood among the delayed rows
            before; None when it was not delayed.
        link_id: For `LINK`, the link that was made.
        link: For `LINK`, what `refund_links.read_link` says of it.
        row: For `NO_PURCHASE`, the refund.
        shop_key: For `SHOP_STOPPED`, the shop.
    """

    kind: str
    row_key: str | None = None
    note: UndoNote | None = None
    earlier_position: int | None = None
    link_id: int | None = None
    link: tuple = ()
    row: RowRef | None = None
    shop_key: str | None = None


_lock = threading.Lock()
# Tab code -> its memory, and Undo code -> its step; the oldest first.
_tabs: OrderedDict[str, TabMemory] = OrderedDict()
_steps: OrderedDict[str, UndoStep] = OrderedDict()


def _memory_of(tab: str | None) -> TabMemory:
    """Find a tab's memory, or start one. The caller holds the lock.

    Args:
        tab: The tab code. Without one there is nothing to find it by later, so an
            empty memory is given that is never kept.

    Returns:
        The memory; changing it changes what is remembered.
    """
    if not tab:
        return TabMemory()
    memory = _tabs.setdefault(tab, TabMemory())
    # The tab used last goes to the end, so the ones forgotten are the unused ones.
    _tabs.move_to_end(tab)
    while len(_tabs) > TABS_KEPT:
        _tabs.popitem(last=False)
    return memory


def delay(tab: str | None, row_key: str) -> int | None:
    """Send a row to the end of this tab's list.

    Args:
        tab: The tab code.
        row_key: The row, such as `7` or `9-3`.

    Returns:
        Where it stood among the delayed rows before, or None when it was not delayed.
    """
    with _lock:
        delayed = _memory_of(tab).delayed
        earlier = delayed.index(row_key) if row_key in delayed else None
        if earlier is not None:
            delayed.remove(row_key)
        delayed.append(row_key)
    return earlier


def undo_delay(tab: str | None, row_key: str, earlier_position: int | None) -> None:
    """Put a delayed row back where it was.

    Args:
        tab: The tab code.
        row_key: The row.
        earlier_position: What `delay` returned.
    """
    with _lock:
        delayed = _memory_of(tab).delayed
        if row_key in delayed:
            delayed.remove(row_key)
        if earlier_position is not None:
            delayed.insert(earlier_position, row_key)


def delayed_rows(tab: str | None) -> tuple[str, ...]:
    """List the rows this tab delayed, the one delayed first at the front.

    Args:
        tab: The tab code.

    Returns:
        Their keys. Rows that were decided since are still among them; the list of rows
        simply does not find them.
    """
    with _lock:
        return tuple(_memory_of(tab).delayed)


def say_not_now(tab: str | None, shop_key: str) -> None:
    """Stop offering a shop's other rows in this tab.

    Args:
        tab: The tab code.
        shop_key: The shop, as `finance/same_shop.py` names it.
    """
    with _lock:
        _memory_of(tab).not_now.add(shop_key)


def not_now_shops(tab: str | None) -> frozenset[str]:
    """List the shops this tab said "Not now" to.

    Args:
        tab: The tab code.

    Returns:
        Their keys.
    """
    with _lock:
        return frozenset(_memory_of(tab).not_now)


def keep_last(tab: str | None, outcome: object) -> None:
    """Keep what Review Mode said, for when the next press is refused.

    Args:
        tab: The tab code.
        outcome: The `Outcome` of the last choice.
    """
    with _lock:
        _memory_of(tab).last = outcome


def last_outcome(tab: str | None) -> object | None:
    """Give what `keep_last` kept, or None."""
    with _lock:
        return _memory_of(tab).last


def can_undo(code: str | None) -> bool:
    """Say whether an Undo code would still find its step."""
    with _lock:
        return (code or "") in _steps


def remember(step: UndoStep) -> str:
    """Keep an Undo step and give the code that finds it again.

    Args:
        step: How to take the choice back.

    Returns:
        A random code for the Undo button.
    """
    code = secrets.token_hex(8)
    with _lock:
        _steps[code] = step
        while len(_steps) > STEPS_KEPT:
            _steps.popitem(last=False)
    return code


def take(code: str | None) -> UndoStep | None:
    """Give an Undo step and forget it, so that nothing is undone twice.

    Args:
        code: The Undo button's code.

    Returns:
        The step, or None when it was used, forgotten, or never there.
    """
    with _lock:
        return _steps.pop(code or "", None)


def put_back(code: str, step: UndoStep) -> None:
    """Keep a step again after its Undo failed, so Undo can be pressed again.

    Args:
        code: The code it had.
        step: The step.
    """
    with _lock:
        _steps[code] = step
