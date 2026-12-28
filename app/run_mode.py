"""Remembers whether the app was started in debug mode.

Dash's debug mode shows Python errors in the browser and offers a console that
can look at a program's values. Bank sync handles secrets, so it is switched
OFF in debug mode: the start-up sync does not start
and the Sync button is disabled.

`app/main.py` records the choice once at start-up; the Data Management pages read it.
"""

_debug_on = False


def set_debug(on: bool) -> None:
    """Record whether the app runs in debug mode.

    Args:
        on: True for debug mode.
    """
    global _debug_on
    _debug_on = on


def is_debug() -> bool:
    """Say whether the app runs in debug mode.

    Returns:
        True for debug mode.
    """
    return _debug_on
