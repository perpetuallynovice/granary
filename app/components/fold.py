"""A heading you can click to fold (hide) or open (show) the block under it.

How it fits the app: every chart card (`app/components/chart_card.py`) has such a
heading and holds the callback that folds it. This file only builds the button and says
what an open or a folded block looks like, so the rules can be tested without a running
app.

Ideas a beginner needs:

- A *fold* is a block that can be hidden. Its state is not stored anywhere
  else: the body's `hidden` property IS the state, and the button's
  `aria-expanded` and the little triangle follow it.
- We hide with `hidden`, not by shrinking or animating. `hidden` is instant,
  so a "jump to this section" can measure where a heading is right after
  opening it. Bootstrap's stylesheet has `[hidden] { display: none !important; }`,
  so it always wins over a component's own display rule. A hidden body stays in
  the page, so the callbacks of the charts inside it keep running and the
  charts are already drawn when the block opens again.
- A *pattern-matching id* is a Dash id written as a dictionary, such as
  `{"type": "fold-body", "kind": "chart", "name": "net-worth"}`. A callback can
  address a whole family of components at once by leaving one value open.
- The heading holds a real `<button>`. A real button gives Tab, Enter and
  Space for free, and screen readers announce `aria-expanded` as "expanded" or
  "collapsed".

No callback lives in this file.
"""

import dataclasses

from dash import html

# The "type" part of each pattern-matching id (see the module docstring).
FOLD_BUTTON_TYPE = "fold-button"
FOLD_MARKER_TYPE = "fold-marker"
FOLD_BODY_TYPE = "fold-body"

# The little triangle in front of the title: down when open, right when folded.
OPEN_MARKER = "▾"
FOLDED_MARKER = "▸"


@dataclasses.dataclass(frozen=True)
class FoldLook:
    """What a fold looks like in one state.

    Attributes:
        hidden: The body's `hidden` property (True when folded).
        aria_expanded: "true" or "false", for the button (screen readers).
        marker: The triangle shown in front of the title.
    """

    hidden: bool
    aria_expanded: str
    marker: str


def fold_look(is_open: bool) -> FoldLook:
    """Say how a fold looks when open or folded.

    Args:
        is_open: True for open, False for folded.

    Returns:
        The three values that change together: `hidden`, `aria-expanded`
        and the marker.
    """
    if is_open:
        return FoldLook(hidden=False, aria_expanded="true", marker=OPEN_MARKER)
    return FoldLook(hidden=True, aria_expanded="false", marker=FOLDED_MARKER)


def fold_id(part_type: str, kind: str, name: str) -> dict:
    """Build the pattern-matching id of one part of a fold block.

    Args:
        part_type: `FOLD_BUTTON_TYPE`, `FOLD_MARKER_TYPE` or `FOLD_BODY_TYPE`.
        kind: The family of blocks, such as "chart".
        name: The block's short name. Callbacks pass `MATCH` here to mean "whichever
            block was clicked".

    Returns:
        The id as a dictionary.
    """
    return {"type": part_type, "kind": kind, "name": name}


def toggled_look(hidden_now: bool) -> FoldLook:
    """Say how a fold should look after one click on its button.

    Args:
        hidden_now: The body's current `hidden` value (True when folded).

    Returns:
        The new look: a hidden body opens, a shown body folds.
    """
    # A folded body (hidden) must open, so "is_open" is the same value.
    return fold_look(hidden_now)


def fold_button(kind: str, name: str, title: str, class_name: str) -> html.Button:
    """Build the clickable heading button with its triangle. Built open.

    Args:
        kind: The family of blocks, such as "chart".
        name: The block's short name.
        title: The text next to the triangle.
        class_name: Bootstrap classes for the button.

    Returns:
        A real `<button>`, so Tab, Enter and Space work.
    """
    # The marker says "open" at first because every block starts open each
    # time the page is built. aria-hidden keeps screen readers from reading
    # the triangle aloud; aria-expanded tells them the state instead.
    marker = html.Span(
        OPEN_MARKER,
        id=fold_id(FOLD_MARKER_TYPE, kind, name),
        **{"aria-hidden": "true"},
    )
    return html.Button(
        [marker, title],
        id=fold_id(FOLD_BUTTON_TYPE, kind, name),
        type="button",
        n_clicks=0,
        className=class_name,
        **{"aria-expanded": "true"},
    )
