"""Tests for what the Review page remembers for one browser tab. Invented data."""

import pytest

from app.components import review_session as session


@pytest.fixture(autouse=True)
def empty_memory() -> None:
    """Start and end each test with nothing remembered."""
    session._tabs.clear()
    session._steps.clear()
    yield
    session._tabs.clear()
    session._steps.clear()


def test_two_tabs_are_apart() -> None:
    """Check: each tab has its own delayed rows and "Not now" shops."""
    session.delay("one", "7")
    session.delay("two", "9-3")
    session.say_not_now("one", "CAT CAFE")

    assert session.delayed_rows("one") == ("7",)
    assert session.delayed_rows("two") == ("9-3",)
    assert session.not_now_shops("one") == {"CAT CAFE"}
    assert session.not_now_shops("two") == frozenset()


def test_delaying_again_goes_to_the_end_and_undo_returns() -> None:
    """Check: the row is exactly where it was."""
    assert session.delay("one", "1") is None
    assert session.delay("one", "2") is None
    earlier = session.delay("one", "1")

    assert (earlier, session.delayed_rows("one")) == (0, ("2", "1"))
    session.undo_delay("one", "1", earlier)
    assert session.delayed_rows("one") == ("1", "2")
    session.undo_delay("one", "2", None)
    assert session.delayed_rows("one") == ("1",)


def test_the_tab_not_used_longest_is_forgotten() -> None:
    """Check: the memory keeps 50 tabs."""
    for number in range(session.TABS_KEPT):
        session.delay(f"tab {number}", "7")
    # Looking at the oldest one makes it the newest.
    session.delayed_rows("tab 0")
    session.delay("one more", "7")

    assert session.delayed_rows("tab 0") == ("7",)
    assert session.delayed_rows("tab 1") == ()


@pytest.mark.parametrize("tab", [None, ""])
def test_without_a_code_nothing_is_remembered(tab: str | None) -> None:
    """Check: two tabs without a code never share a list."""
    session.delay(tab, "7")
    session.say_not_now(tab, "CAT CAFE")
    assert session.delayed_rows(tab) == ()
    assert session.not_now_shops(tab) == frozenset()


def test_a_step_is_used_once() -> None:
    """Check: a second Undo finds nothing, unless the first one failed."""
    step = session.UndoStep(session.DELAY, row_key="7")
    code = session.remember(step)

    assert session.take(code) == step
    assert session.take(code) is None
    session.put_back(code, step)
    assert session.take(code) == step
    assert session.take(None) is None


def test_only_the_latest_steps_are_kept() -> None:
    """Check: the memory keeps 20 steps."""
    codes = [
        session.remember(session.UndoStep(session.DELAY, row_key=str(number)))
        for number in range(session.STEPS_KEPT + 1)
    ]
    assert session.take(codes[0]) is None
    assert session.take(codes[1]).row_key == "1"
