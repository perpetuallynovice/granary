"""Test that no callback silently replaces another.

A callback is a function Dash calls when something changes on a page. Dash names each
one after the page parts it writes. Two callbacks that write the same parts get the
same name unless the second says `allow_duplicate=True`, and then only one of them is
left on the server. Nothing warns about this outside debug mode, and tests that call
the functions directly do not notice.
"""

import collections

# Far fewer than the app has: an empty list would pass the checks below for nothing.
FEWEST_CALLBACKS_EXPECTED = 100


def _callback_outputs(dash_app: object) -> list[str]:
    """Give each callback's name: its outputs, as the browser is told them."""
    reply = dash_app.server.test_client().get("/_dash-dependencies")
    names = [callback["output"] for callback in reply.get_json()]
    assert len(names) > FEWEST_CALLBACKS_EXPECTED
    return names


def test_no_two_callbacks_share_a_name(dash_app: object) -> None:
    """Check: every registered callback can be reached."""
    counted = collections.Counter(_callback_outputs(dash_app))

    assert [name for name, times in counted.items() if times > 1] == []


def test_a_second_writer_of_a_part_says_so(dash_app: object) -> None:
    """Check: at most one callback writes each part without `allow_duplicate`."""
    writers: collections.Counter = collections.Counter()
    for name in _callback_outputs(dash_app):
        # "..a.value...b.children.." is several outputs; "a.value" is one.
        parts = name[2:-2].split("...") if name.startswith("..") else [name]
        # Dash marks an output that allows duplicates with "@" and a code.
        writers.update(part for part in parts if "@" not in part)

    assert [part for part, times in writers.items() if times > 1] == []
