"""Tests for the fold block (`app/components/fold.py`).

Everything here is invented and needs no database or running app.
"""

from dash import html

from app.components import fold


def _props(component: object) -> dict:
    """Return a component's properties, including `aria-*` ones."""
    return component.to_plotly_json()["props"]


def test_an_open_fold_looks_open() -> None:
    """Check: open means shown, aria-expanded true, and the open marker."""
    look = fold.fold_look(True)

    assert look == fold.FoldLook(
        hidden=False, aria_expanded="true", marker=fold.OPEN_MARKER
    )


def test_a_folded_fold_looks_folded() -> None:
    """Check: folded means hidden, aria-expanded false, and the folded marker."""
    look = fold.fold_look(False)

    assert look == fold.FoldLook(
        hidden=True, aria_expanded="false", marker=fold.FOLDED_MARKER
    )


def test_the_markers_are_the_two_triangles() -> None:
    """Check: the markers are an open and a closed triangle."""
    assert fold.OPEN_MARKER == "▾"
    assert fold.FOLDED_MARKER == "▸"


def test_ids_are_pattern_matching_dicts() -> None:
    """Check: a fold part's id names its type, kind and name."""
    assert fold.fold_id(fold.FOLD_BODY_TYPE, "chart", "x") == {
        "type": "fold-body",
        "kind": "chart",
        "name": "x",
    }


def test_toggled_look_flips_a_hidden_body_open_and_a_shown_body_folded() -> None:
    """Check: a hidden body opens, a shown body folds."""
    assert fold.toggled_look(True) == fold.fold_look(True)
    assert fold.toggled_look(False) == fold.fold_look(False)


def test_fold_button_has_the_marker_title_and_accessibility_settings() -> None:
    """Check: the shared button is a real, open button with a marker and title."""
    button = fold.fold_button("chart", "x", "Title", "cls")

    assert isinstance(button, html.Button)
    props = _props(button)
    assert props["type"] == "button"
    assert props["n_clicks"] == 0
    assert props["aria-expanded"] == "true"
    assert button.id == fold.fold_id(fold.FOLD_BUTTON_TYPE, "chart", "x")
    assert button.className == "cls"

    marker, title = button.children
    assert isinstance(marker, html.Span)
    assert marker.children == fold.OPEN_MARKER
    assert _props(marker)["aria-hidden"] == "true"
    assert marker.id == fold.fold_id(fold.FOLD_MARKER_TYPE, "chart", "x")
    assert title == "Title"
