"""Checks that the app draws the Map and its font without any outside request.

The Map needs two kinds of file that would normally come from the internet:
Plotly's land outlines (a TopoJSON file) and the Open Sans font. Both are kept
in `app/assets/` instead, so these tests make sure nothing points outside.

TopoJSON is a compact JSON description of shapes such as coastlines.
"""

import re
from pathlib import Path

import pytest

from app import theme
from app.visuals import map_places

ASSETS_DIR = Path(__file__).resolve().parent.parent / "app" / "assets"
STYLESHEET = ASSETS_DIR / "themes" / "yeti-5.3.6.min.css"
FONTS_DIR = ASSETS_DIR / "fonts"
LICENSE_FILE = FONTS_DIR / "OFL.txt"
LATIN_EXT_A_MACRON = 0x0101  # the "a" with a bar over it, as in Mangere


def _stylesheet_text() -> str:
    """Read the theme stylesheet."""
    return STYLESHEET.read_text(encoding="utf-8")


def _font_face_rules() -> list[str]:
    """Return the text of each @font-face rule in the stylesheet."""
    return re.findall(r"@font-face\{[^}]*\}", _stylesheet_text())


def _covers(unicode_range: str, code_point: int) -> bool:
    """Say whether a CSS unicode-range such as 'U+0100-02BA, U+02BD' has a character."""
    for part in unicode_range.replace("U+", "").split(","):
        low, _, high = part.strip().partition("-")
        if int(low, 16) <= code_point <= int(high or low, 16):
            return True
    return False


def test_stylesheet_has_no_import() -> None:
    """An @import would pull a stylesheet from another host."""
    assert "@import" not in _stylesheet_text()


def test_every_url_is_inline_or_a_file_that_exists() -> None:
    """Each url(...) is a data: address or a relative path to a real file.

    Only url(...) is checked: the Bootswatch banner and Bootstrap's inline SVGs
    legitimately contain "http" text that is not a request.
    """
    stylesheet_dir = STYLESHEET.parent
    for raw_address in re.findall(r"url\(([^)]*)\)", _stylesheet_text()):
        address = raw_address.strip("'\" ")
        if address.startswith("data:"):
            continue
        assert "://" not in address and not address.startswith("/"), address
        assert (stylesheet_dir / address).resolve().is_file(), address
        assert (stylesheet_dir / address).resolve().is_relative_to(ASSETS_DIR)


def test_license_text_exists() -> None:
    """The SIL Open Font License travels with the font files."""
    assert "SIL Open Font License" in LICENSE_FILE.read_text(encoding="utf-8")


def test_font_rules_cover_latin_and_latin_ext_including_a_macron() -> None:
    """Open Sans is kept for all needed weights, and covers the macron a."""
    rules = _font_face_rules()
    assert rules
    styles_and_weights = {
        (
            re.search(r"font-style:(\w+)", rule).group(1),
            re.search(r"font-weight:(\d+)", rule).group(1),
        )
        for rule in rules
    }
    expected = {
        (style, weight)
        for style in ("normal", "italic")
        for weight in ("300", "400", "700")
    }
    assert styles_and_weights == expected

    # The "latin" set and the "latin-ext" set must both be present; the macron
    # a (U+0101) lives in latin-ext, which plain latin does not cover.
    ranges = [re.search(r"unicode-range:([^;}]+)", rule).group(1) for rule in rules]
    assert any(_covers(r, ord("a")) for r in ranges)
    assert any(_covers(r, LATIN_EXT_A_MACRON) for r in ranges)


# ---------- the Fern look ----------

FERN_STYLESHEET = ASSETS_DIR / "fern.css"
FERN_FAMILIES = ("figtree", "fraunces")


def test_the_fern_fonts_and_their_licenses_are_stored_in_the_app() -> None:
    """Check: both new families have latin and latin-ext files and a license."""
    for family in FERN_FAMILIES:
        for subset in ("latin", "latin-ext"):
            assert (FONTS_DIR / f"{family}-{subset}.woff2").stat().st_size > 1000
        license_file = FONTS_DIR / f"{family.capitalize()}-OFL.txt"
        assert "SIL OPEN FONT LICENSE" in license_file.read_text(encoding="utf-8")


def test_fern_css_fetches_nothing_from_outside() -> None:
    """Check: every address in fern.css is a file of this app that exists."""
    css = FERN_STYLESHEET.read_text(encoding="utf-8")

    assert "://" not in css
    assert "@import" not in css
    for address in re.findall(r"url\(([^)]*)\)", css):
        assert address.startswith("/assets/")
        assert (ASSETS_DIR / address.removeprefix("/assets/")).is_file()


def test_fern_css_colors_equal_the_ones_in_theme_py() -> None:
    """Check: the CSS variables and the Python constants cannot drift apart."""
    css = FERN_STYLESHEET.read_text(encoding="utf-8")

    for name, color in theme.CSS_COLOR_VARIABLES.items():
        assert re.findall(rf"{name}: (#[0-9a-f]+);", css) == [color], name


def test_the_owner_dots_take_the_colors_of_the_people() -> None:
    """Check: one rule for each color, by the variables the test above compares."""
    css = FERN_STYLESHEET.read_text(encoding="utf-8")

    assert theme.CSS_COLOR_VARIABLES["--fern-person-shared"] == theme.SHARED_COLOR
    for name in theme.COLOR_FAMILIES:
        color = f"var(--fern-person-{name})"
        assert f".fern-owner-dot-{name} {{ background: {color}; }}" in css


def test_the_theme_loads_once_and_fern_css_after_it(dash_app: object) -> None:
    """Check: a second copy of the theme after fern.css would undo the look."""
    page = dash_app.server.test_client().get("/").get_data(as_text=True)
    sheets = re.findall(r'<link rel="stylesheet" href="([^"?]*)', page)

    assert sheets.count(theme.THEME_STYLESHEET) == 1
    assert sheets.index(theme.THEME_STYLESHEET) < sheets.index("/assets/fern.css")


def test_clickable_cells_stay_green_under_the_mouse() -> None:
    """Check: the theme turns `link-primary` blue on hover; fern.css takes that back."""
    css = FERN_STYLESHEET.read_text(encoding="utf-8")
    rule = re.search(r"\.link-primary:hover,\s*\.link-primary:focus \{([^}]*)\}", css)

    assert "link-primary" in theme.ACTION_CELL_CLASS
    assert rule is not None
    assert re.search(r"[^-]color: var\(--fern-green\) !important;", rule.group(1))


def _contrast_with_white(color: str) -> float:
    """Work out the WCAG contrast ratio of a "#rrggbb" color against white."""
    channels = [int(color[start : start + 2], 16) / 255 for start in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    red, green, blue = linear
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return 1.05 / (luminance + 0.05)


def test_unselected_controls_have_a_visible_edge() -> None:
    """Check: at least 3 to 1 against white."""
    assert _contrast_with_white(theme.CONTROL_OUTLINE_COLOR) >= 3


def test_the_switch_knob_drawing_uses_the_outline_color() -> None:
    """Check: the small drawing file and the theme cannot drift apart."""
    drawing = (ASSETS_DIR / "icons" / "switch-off.svg").read_text()

    assert theme.CONTROL_OUTLINE_COLOR in drawing


@pytest.mark.parametrize("name", ["map.js", "map_words.js", "map.css"])
def test_the_map_names_no_address_outside_the_app(name: str) -> None:
    """The SVG namespace is a name, not something that is fetched."""
    text = (ASSETS_DIR / name).read_text(encoding="utf-8")

    addresses = re.findall(r"(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s\"')]*", text)

    assert [a for a in addresses if a != "http://www.w3.org/2000/svg"] == []


def test_the_outline_file_is_part_of_the_app() -> None:
    """The browser fetches the land from this app."""
    assert map_places.OUTLINE_URL.startswith("/assets/")
    assert (ASSETS_DIR / map_places.OUTLINE_URL.removeprefix("/assets/")).is_file()


def test_red_is_kept_for_upcoming_flights() -> None:
    """The upcoming color is used by upcoming lines, words and key only."""
    text = (ASSETS_DIR / "map.css").read_text(encoding="utf-8")

    rules = re.findall(
        r"([^{}]+)\{([^}]*)\}", re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    )
    red = [name.strip() for name, body in rules if "--fern-map-upcoming)" in body]

    assert red
    assert all("upcoming" in name for name in red)
    assert theme.MAP_UPCOMING_COLOR not in text
