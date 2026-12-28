"""The ONE file for the app's look and feel.

Restyling the app means changing this file only. No other
file in `app/` may name a color, a font, or a theme; a test checks that.

Key ideas for a beginner:

- A *theme* is a stylesheet (a file of look rules) that restyles every
  Bootstrap component at once: buttons, tables, the navigation bar.
- A Plotly *figure template* is a bundle of chart styling (colors, fonts,
  grid lines). `dash-bootstrap-templates` ships one that matches each
  Bootstrap theme, so charts and page share a look.
- The stylesheet is a local copy kept in `app/assets/themes/`. The "Fern" look
  is laid over it by `app/assets/fern.css`, which Dash
  loads afterwards, so its rules win. The fonts are in `app/assets/fonts/` and
  the Map's outlines in `app/assets/map_outline.json`. Opening any page therefore
  makes no outside request at all.
- AG Grid is the table component. Since version 33 it styles itself from
  JavaScript (its "Theming API"), so no grid stylesheet has to be loaded.
  `GRID_THEME_OPTION = "themeQuartz"` picks its light Quartz look. The other
  choice, `"legacy"`, would need a separate stylesheet that the app does not
  have, and grids would show with no styles at all. Quartz names a web font,
  but AG Grid only downloads fonts when asked (`loadThemeGoogleFonts`), so
  the grid uses a font already on the computer and makes no outside request.
- The color constants are Bootstrap's semantic names ("success", "danger"),
  not real colors; the theme decides what shade each one is.

A style sheet cannot read a Python constant, so the Fern colors are written
twice: here, and as variables at the top of `fern.css`. A test checks that the
two lists are the same.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import plotly.graph_objects as go
import plotly.io as pio
from dash_bootstrap_templates import load_figure_template

from finance.account_totals import CashAccount
from finance.categories import UNCATEGORIZED_GROUP
from finance.people import (
    GREY_FAMILY,
    MOVED_OUT_FAMILY,
    SHARED_FAMILY,
    Household,
    in_fixed_order,
)

THEME_NAME = "yeti"
THEME_STYLESHEET = "/assets/themes/yeti-5.3.6.min.css"
# The theme's file name, as a pattern. Dash loads every file in `assets/` by
# itself and compares this pattern with file NAMES only (not folders), so
# without it the theme would load a second time, after `fern.css`, and win.
THEME_FILE_PATTERN = r"^yeti.*\.css$"
# The chart styling built below, under this name, from the Bootstrap theme's own.
FIGURE_TEMPLATE = "fern"

# ---------------------------------------------------------------------------
# The Fern colors. `app/assets/fern.css` repeats them.
# ---------------------------------------------------------------------------
PAGE_COLOR = "#eef0f1"
CARD_COLOR = "#ffffff"
TEXT_COLOR = "#17241e"
QUIET_TEXT_COLOR = "#56635d"
LINE_COLOR = "#dfe4e2"
MAIN_GREEN = "#1d7a50"
SELECTED_COLOR = "#dcf0e4"
SELECTED_TEXT_COLOR = "#14583a"
HIGHLIGHT_COLOR = "#ffe39b"
WAITING_COLOR = "#ffcf5c"
# Section 4 allows red for upcoming flights only, so errors and "danger"
# buttons are this dark amber-brown.
ATTENTION_COLOR = "#8a4f0f"
# The edge of a radio button, tick box or switch that is not selected. It has to
# stand out from white by at least 3 to 1 (this one is about 4.3 to 1).
CONTROL_OUTLINE_COLOR = "#6f7d76"


@dataclass(frozen=True)
class ColorFamily:
    """All the colors that belong to one owner of money.

    People always have the same color, so a reader learns "green is Ana" once.
    These families are the only place where those colors are typed; every other
    name for one (below, and in `fern.css`) is taken from here.

    Attributes:
        main: The owner's color. A checking account has it.
        light: A light shade.
        deep: A dark shade.
        savings: The shade of a savings account.
        brokerage: The shade of a brokerage account.
        long_term: The shade of money meant for later.
        more: Extra shades, in order, for a second account of the same kind. They
            leave the pure hue a little (olive, plum, slate), because seven
            shades of one hue could not be told apart.
    """

    main: str
    light: str
    deep: str
    savings: str
    brokerage: str
    long_term: str
    more: tuple[str, ...]


def _family(shades: str) -> ColorFamily:
    """Make a family from its nine shades.

    Args:
        shades: Nine colors with spaces between them, in the order of the attributes of
            `ColorFamily`: main, light, deep, savings, brokerage, long-term, and three
            extra ones. Savings and brokerage are often the light or the deep shade.

    Returns:
        The family.
    """
    main, light, deep, savings, brokerage, long_term, *more = shades.split()
    return ColorFamily(main, light, deep, savings, brokerage, long_term, tuple(more))


# Every shade keeps a distance from the groups' colors, and every main color one from
# the other main colors too. `tests/test_people_colors.py` checks each pair.
_GREY_SHADES = _family(
    "#323232 #dedede #585858 #949494 #585858 #1c1c1c #767676 #404040 #a5a5a5"
)

# The families by name. A person's family is stored with the person
# (`finance/people.py`, which lists the same names); what several people share always
# has the last one.
COLOR_FAMILIES = {
    "green": _family(
        "#7cc796 #b9e3c6 #3f8f5e #b9e3c6 #3f8f5e #1d5c3c #5f6b1e #d6de8c #8f9670"
    ),
    "pink": _family(
        "#f4b3c5 #f9d3dd #de7f9d #de7f9d #a83250 #6e2440 #8f5f7d #ee94d4 #6e4038"
    ),
    "indigo": _family(
        "#4f69d7 #d6ddf9 #8ba6fd #8ba6fd #3c52b6 #263366 #857fae #9dc9f7 #655384"
    ),
    "lilac": _family(
        "#ca99ef #f1dbfc #a474c7 #a474c7 #7b489e #46285a #a8719c #c3bcf5 #7c4b6c"
    ),
    "lime": _family(
        "#b7eb7d #daecc9 #8bbd50 #8bbd50 #5f9205 #284002 #5d9669 #c2cb87 #376a50"
    ),
    "coral": _family(
        "#e8777a #fedcd3 #bf5257 #bf5257 #a43a41 #5e2024 #b5735c #eaa9bb #824f32"
    ),
    "aqua": _family(
        "#73dfdf #b8e9eb #4ab9b2 #4ab9b2 #018d87 #00423c #5191a1 #96d5b2 #1d677f"
    ),
    GREY_FAMILY: _GREY_SHADES,
    # Somebody who has moved out looks like grey. Only the People card says which it is.
    MOVED_OUT_FAMILY: _GREY_SHADES,
    # Grey-blues, for what several people share.
    SHARED_FAMILY: _family(
        "#8fa3b8 #bacce9 #5c7089 #c3dcf0 #50668f #26384f #685c68 #a9b2ee #3488a4"
    ),
}
# What the screen calls the colors a person can choose.
FAMILY_LABELS = {
    "green": "Green",
    "pink": "Pink",
    "indigo": "Indigo",
    "lilac": "Lilac",
    "lime": "Lime",
    "coral": "Coral",
    "aqua": "Aqua",
    GREY_FAMILY: "Grey",
}
SHARED_COLOR = COLOR_FAMILIES[SHARED_FAMILY].main


def _joint_family(main: str, light: str, deep: str) -> ColorFamily:
    """Make the shades of a later joint group. The rest is that of the first group."""
    first = COLOR_FAMILIES[SHARED_FAMILY]
    return replace(first, main=main, light=light, deep=deep)


# One family per group of people, so that two joint accounts of different people can be
# told apart in a chart. The first four are blues: three people can have no more groups.
JOINT_FAMILIES = (
    COLOR_FAMILIES[SHARED_FAMILY],
    _joint_family("#3488a4", "#5899b3", "#2b6c85"),
    _joint_family("#50668f", "#67789e", "#485277"),
    _joint_family("#bacce9", "#96c2d7", "#a5b1cd"),
    _joint_family("#685c68", "#7b707c", "#544454"),
    _joint_family("#a9b2ee", "#a9b2ee", "#979bd1"),
)


def _group_number(household: Household, set_id: str) -> int:
    """Give a set of people a number that no other set has.

    The first person counts 1, the second 2, the third 4, and so on, always doubled.
    Added up, Ana and Ben are 3, Ana and Cem 5, Ben and Cem 6, and all three 7. The
    people are taken in the order that never changes, not in the order on screen.
    """
    in_order = in_fixed_order(household.person_ids)
    return sum(2 ** in_order.index(one) for one in household.members[set_id])


def _joint_places(household: Household) -> dict[str, int]:
    """Say which of the joint families each group of people has.

    A group's place is how many groups of two or more COULD stand before it. So with up
    to three people a new group never takes the color of another one. With more people
    there are more possible groups than colors: a group whose color is taken gets the
    next free one, and once all are taken they start again.

    Returns:
        Set id -> place in `JOINT_FAMILIES`.
    """
    groups = [one for one, members in household.members.items() if len(members) > 1]
    places: dict[str, int] = {}
    for set_id in sorted(groups, key=lambda one: _group_number(household, one)):
        number = _group_number(household, set_id)
        # Below a number there are `number - 1` others. Those of single people are the
        # doubled ones (1, 2, 4, ...), and `bit_length` counts them.
        wanted = number - 1 - number.bit_length()
        count = len(JOINT_FAMILIES)
        from_there = [(wanted + step) % count for step in range(count)]
        free = [place for place in from_there if place not in places.values()]
        places[set_id] = (free or from_there)[0]
    return places


def family_of(household: Household, set_id: str) -> ColorFamily:
    """Give the shades of a person, or of what several people share.

    Args:
        household: The people.
        set_id: The id of a set of people.

    Returns:
        The family. Each joint group has one of its own.
    """
    place = _joint_places(household).get(set_id)
    if place is not None:
        return JOINT_FAMILIES[place]
    return COLOR_FAMILIES[household.color_family_of(set_id)]


def owner_dot_look(household: Household, set_id: str) -> dict[str, object]:
    """Say how the dot in front of an owner's name looks.

    The class in `fern.css` gives a dot the color of its family. The later joint groups
    have no class of their own, so their color is written on the dot itself.

    Args:
        household: The people.
        set_id: The owner, or "" for everybody together ("Combined" in Who paid).

    Returns:
        `className`, and `style` where it is needed, for `html.Span(**...)`.
    """
    name = household.color_family_of(set_id)
    look: dict[str, object] = {"className": OWNER_DOT_CLASSES[name]}
    color = family_of(household, set_id).main
    if color != COLOR_FAMILIES[name].main:
        look["style"] = {"background": color}
    return look


def account_colors(
    household: Household,
    accounts: Sequence[CashAccount],
    without_balance: Sequence[CashAccount] = (),
) -> dict[int, str]:
    """Give each cash account its shade of its owner's family.

    The oldest account of a kind has the kind's shade. A later one of the same kind
    takes the next extra shade. After seven accounts the shades start again.

    Two owners can have the same shades: two groups of people (here all groups share
    one family, so that no account changes its shade), or two people who are grey. So
    the shades already used are remembered for each family, not each owner.

    Args:
        household: The people, whose families the shades come from.
        accounts: ALL cash accounts, long-term ones too, so that no shade changes
            when long-term savings are switched on or off.
        without_balance: Accounts that have no balance yet, such as one with only a
            Schwab file. They choose last, so they change nobody else's shade.

    Returns:
        Account id -> color.
    """
    colors: dict[int, str] = {}
    used: dict[ColorFamily, list[str]] = {}
    in_order = sorted(accounts, key=lambda one: one.account_id)
    in_order += sorted(without_balance, key=lambda one: one.account_id)
    for account in in_order:
        family = COLOR_FAMILIES[household.color_family_of(account.owner)]
        of_kind = {
            "checking": family.main,
            "savings": family.savings,
            "brokerage": family.brokerage,
            "long_term": family.long_term,
        }
        every = (*of_kind.values(), *family.more)
        taken = used.setdefault(family, [])
        # The kind's shade, else an extra one, else any that is still free.
        wanted = (of_kind[account.kind], *family.more, *every)
        free = next((shade for shade in wanted if shade not in taken), None)
        colors[account.account_id] = free or every[len(taken) % len(every)]
        taken.append(colors[account.account_id])
    return colors


# The colors of the category groups. `finance/group_colors.py` gives each group a
# number that it keeps, and number 1 is the first color here. None is close to a
# person's color or the shared one, because those always mean who.
GROUP_COLORS = (
    "#1d7a50",
    "#4fa8ad",
    "#f2b63c",
    "#3f8fc4",
    "#f0a27e",
    "#8674c4",
    "#c3ccc8",
    "#5d6b66",
    "#a3a847",
    "#9a6b4f",
    "#33515f",
    "#d9c39a",
    "#a35d8f",
    "#6fb3e0",
)
# What the screen calls them, in the same order.
GROUP_COLOR_LABELS = (
    "Fern green",
    "Teal",
    "Amber",
    "Blue",
    "Apricot",
    "Violet",
    "Silver",
    "Slate",
    "Olive",
    "Brown",
    "Navy",
    "Sand",
    "Plum",
    "Sky",
)
# The two built-in headings have no number. They are greys: "nobody has sorted this".
UNCATEGORIZED_COLOR = "#b9b4a6"
NO_GROUP_COLOR = "#7b8883"
# From the 15th group on the same colors come again, each time this much lighter.
GROUP_COLOR_LIGHTER_STEP = 0.4

# The CSS variable name of each color above, as `fern.css` writes it.
CSS_COLOR_VARIABLES = {
    "--fern-page": PAGE_COLOR,
    "--fern-card": CARD_COLOR,
    "--fern-text": TEXT_COLOR,
    "--fern-quiet": QUIET_TEXT_COLOR,
    "--fern-line": LINE_COLOR,
    "--fern-green": MAIN_GREEN,
    "--fern-selected": SELECTED_COLOR,
    "--fern-selected-text": SELECTED_TEXT_COLOR,
    "--fern-highlight": HIGHLIGHT_COLOR,
    "--fern-waiting": WAITING_COLOR,
    "--fern-attention": ATTENTION_COLOR,
    "--fern-control": CONTROL_OUTLINE_COLOR,
    # One per color family: "--fern-person-green" and so on.
    **{f"--fern-person-{name}": one.main for name, one in COLOR_FAMILIES.items()},
}

# The font of chart text; the fallbacks are used only if the file cannot load.
BODY_FONT = "Figtree, system-ui, sans-serif"

GRID_CLASS_NAME = "ag-theme-quartz"
# A grid whose columns all fit its width (`fern.css` tightens its cells).
FITTED_GRID_CLASS = "fern-grid-fitted"
# Nine such columns (the most a Transfers table has) still fit a 1440 px window.
FITTED_COLUMN_MIN_WIDTH_PX = 110
# A cell whose words stay on one line (a date must not be split).
ONE_LINE_CELL_CLASS = "fern-cell-one-line"
GRID_THEME_OPTION = "themeQuartz"
GRID_HEIGHT = "600px"
# The one rule for a list of transactions on a full page: as tall as the window (`100vh`
# is CSS for the window's height), less the room the pinned filter bar takes, and never
# under `GRID_HEIGHT`. `--fern-pinned-room` is a *CSS variable*, a named value the
# browser fills in: `app/assets/list_height.js` measures the bar and writes it. The
# 16px is used until then: a small margin, for a page with nothing pinned.
PAGE_LIST_HEIGHT = f"max({GRID_HEIGHT}, 100vh - var(--fern-pinned-room, 16px))"
# The same for a list with the "3 ticked · Change category" line above it
# (Transactions and Review): also less that line, so it stays in view.
LINE_LIST_HEIGHT = (
    f"max({GRID_HEIGHT}, 100vh - var(--fern-pinned-room, 16px)"
    " - var(--fern-line-room, 44px))"
)
CHART_HEIGHT = 360
# Hex colors are written as "#rrggbb"; each pair of digits is one channel.
HEX_DIGITS_PER_CHANNEL = 2
HEX_BASE = 16

# A grid cell that can be clicked (Break up, Link to Income, ...) looks like a
# link. These are Bootstrap utility classes, so the theme decides the color.
ACTION_CELL_CLASS = "link-primary text-decoration-underline"
# The same for a cell that deletes or disconnects: the "Remove" color.
DANGER_ACTION_CELL_CLASS = "text-danger text-decoration-underline"
# The size of the in-page windows (the Break Up window and the link picker).
WINDOW_SIZE = "xl"
# The height of a small grid inside a window (the Break Up lines).
WINDOW_GRID_HEIGHT = "260px"
# The one rule for a list of transactions inside a window: it grows with the browser
# window. The 560px is left for what stands above and below the list (the title, the
# search box, what a pick will change, and the buttons). A window with more above its
# list says so with the CSS variable `--fern-window-list-room` (Tickets, in `fern.css`).
WINDOW_LIST_HEIGHT = (
    f"max({WINDOW_GRID_HEIGHT}, 100vh - var(--fern-window-list-room, 560px))"
)

# The look of a chart card (Bootstrap utility classes, so the theme decides
# the colors): borderless, softly shadowed, rounded, with a bold heading.
CHART_CARD_CLASS = "mb-3 border-0"
CARD_HEADER_CLASS = "bg-transparent border-0 pb-0"
CARD_TITLE_CLASS = "fw-semibold fs-6"

# Quieter text for hints and explanations (a Bootstrap utility class).
MUTED_TEXT_CLASS = "text-body-secondary"

# Text saying a typed value can't be read (a Bootstrap utility class).
PROBLEM_TEXT_CLASS = "text-danger small"

# Greys out a picker result that already belongs to an item (a Bootstrap
# utility class, so the theme decides the shade).
LINKED_RESULT_CLASS = "text-body-secondary"

# Greys out a Money in row that does not count as income (a refund), with the
# same Bootstrap class the link picker uses, so the theme decides the shade.
NOT_COUNTED_ROW_CLASS = "text-body-secondary"

# A chart whose bars can be clicked to see their transactions. The class name
# is also written in `assets/clickable_charts.css`, which gives the bars a
# pointer cursor.
CLICKABLE_CHART_CLASS = "clickable-chart"

# A chart with time along the bottom that a sideways drag zooms into. The class
# name, and the one of its "Show all" button, are also written in
# `assets/time_zoom.js`; a test keeps them in step.
TIME_ZOOM_CHART_CLASS = "time-zoom-chart"
SHOW_ALL_CLASS = "fern-show-all"
SHOW_ALL_BUTTON_CLASS = (
    f"btn btn-sm btn-outline-secondary float-end ms-2 {SHOW_ALL_CLASS}"
)
# Put between two hints that share a line under a chart's title.
HINT_SEPARATOR = " · "

# Where the rule above does not fit (a chart without that drag layer), a script
# (`assets/visuals.js`) puts this class on the chart while the pointer is over a part,
# and `assets/clickable_charts.css` turns it into a pointer cursor. All three files
# name it; a test keeps them in step.
POINTER_OVER_POINT_CLASS = "pointer-over-point"

# Plotly's "unified" hover box reports every bar of a month at once, and a
# click then reports all of them too. "closest" reports only the bar under the
# pointer, so a click names exactly one bar.
CLICKABLE_HOVER_MODE = "closest"

# The "Showing: ..." line and its button on the Transactions page. `flex-wrap`
# lets them drop onto a second line on a narrow window instead of making the
# page scroll sideways.
NARROWING_BAR_CLASS = "d-flex flex-wrap align-items-center gap-2 mb-2"

SECONDARY_BUTTON_COLOR = "primary"
SUCCESS_COLOR = "success"
INFO_COLOR = "info"
WARNING_COLOR = "warning"
ERROR_COLOR = "danger"

# Registering the template when this file is imported means a figure built in
# a test, with no app running, still gets the theme's look.
load_figure_template(THEME_NAME)

# The chart series colors, in order. The first three differ clearly in how
# light they are (dark slate, amber, mid green), not only in hue, so they stay
# apart for color-blind readers. None of them is red.
_COLORWAY = (
    "#33515f",
    "#e09a1e",
    "#3f8f5e",
    "#4fa8ad",
    "#8674c4",
    "#f0a27e",
    "#3f8fc4",
    "#c3ccc8",
)


def _register_fern_template() -> None:
    """Make the "fern" chart template: the theme's, with Fern fonts and colors.

    A copy is changed, so the Bootstrap theme's own template stays as it was.
    """
    template = go.layout.Template(pio.templates[THEME_NAME])
    template.layout.font = {"family": BODY_FONT, "color": TEXT_COLOR}
    template.layout.colorway = _COLORWAY
    template.layout.hoverlabel = {"font": {"family": BODY_FONT}}
    template.layout.xaxis.gridcolor = LINE_COLOR
    template.layout.yaxis.gridcolor = LINE_COLOR
    pio.templates[FIGURE_TEMPLATE] = template
    # Figures that name no template get this one too.
    pio.templates.default = FIGURE_TEMPLATE


_register_fern_template()

# Named chart colors, so that changing the list above restyles every chart.
CHART_SAVINGS_COLOR = _COLORWAY[0]
CHART_SPENDING_COLOR = _COLORWAY[1]
CHART_INCOME_COLOR = _COLORWAY[2]
CHART_NEUTRAL_COLOR = TEXT_COLOR

# The Savings projections chart. History and Baseline share one neutral color
# on purpose, so the baseline reads as history carrying on. Only the dashes
# tell those two lines apart, which also works for color-blind readers. The
# other two lines reuse colorway slots that passed the check above.
SAVINGS_HISTORY_COLOR = CHART_NEUTRAL_COLOR
SAVINGS_BASELINE_COLOR = CHART_NEUTRAL_COLOR
SAVINGS_WHAT_IF_COLOR = CHART_SAVINGS_COLOR
SAVINGS_WITH_RESALE_COLOR = CHART_INCOME_COLOR
SAVINGS_BASELINE_DASH = "dash"
SAVINGS_MARKER_SIZE = 5

# Gradients: each is a few hex stops, light to deep. Charts blend along them
# (taller bar, deeper color) so the visuals read as more than flat fills.
# The solid colors above stay for lines, legends, and small details.
SAVINGS_GRADIENT = ("#bdcada", "#6f8aa3", "#33515f")
NEUTRAL_GRADIENT = ("#dfe4e2", "#a8b2ae", "#56635d")
# Chart polish. Corner radius is in pixels; opacities run 0 to 1.
BAR_CORNER_RADIUS = 6
BAR_GAP = 0.25
LINE_WIDTH = 3
CHART_FONT_SIZE = 13
CHART_MARGIN = {"l": 8, "r": 8, "t": 28, "b": 8}
# Chart backgrounds are see-through so the card shows behind the chart, and
# markers get a thin outline in the page color so dots stand out on a line.
TRANSPARENT = "rgba(0, 0, 0, 0)"
MARKER_OUTLINE_COLOR = "white"
# Faint grid lines (a see-through version of the text color).
GRID_LINE_OPACITY = 0.12

# The Map, which the app draws itself. Pixels: how high it is (lower in a
# narrow card, see `map.css`), how far across a bubble is, and how thick the lines are.
MAP_HEIGHT = 560
MAP_LAND_COLOR = "#f7f9f8"
MAP_OCEAN_COLOR = "#e2ecf0"
MAP_BORDER_COLOR = "#c3cecb"
MAP_FLIGHT_COLOR = "#33515f"
# Upcoming flights are the only red thing on the Map.
MAP_ACROSS_SMALLEST = 16
MAP_ACROSS_LARGEST = 56
MAP_FLOWN_WIDTH = 3
MAP_BUNDLE_WIDTH = 8
MAP_UPCOMING_WIDTH = 4
MAP_UPCOMING_COLOR = "#c4302b"
# A bubble is amber at half strength, with a darker point in its middle.
MAP_BUBBLE_FILL = "rgba(229, 161, 31, 0.5)"
MAP_BUBBLE_CORE = "#6b4700"


# The middle of a gradient, as a fraction of the way along it.
GRADIENT_MIDDLE = 0.5


def _hex_to_channels(color: str) -> list[int]:
    """Read a hex color such as "#00719f" (or "#222") as [red, green, blue].

    Args:
        color: A hex color, long or short form.

    Returns:
        Three whole numbers from 0 to 255.
    """
    digits = color.lstrip("#")

    # The short form "#222" means "#222222": repeat each digit once.
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)

    # Slice the six digits into three pairs and read each as a base-16 number.
    channels = []
    for start in range(0, 3 * HEX_DIGITS_PER_CHANNEL, HEX_DIGITS_PER_CHANNEL):
        pair = digits[start : start + HEX_DIGITS_PER_CHANNEL]
        channels.append(int(pair, HEX_BASE))
    return channels


def faded_color(color: str, opacity: float) -> str:
    """Make a see-through version of a hex color.

    Plotly needs an `rgba(...)` color (red, green, blue, and opacity) for a
    see-through line. This is the only place that text is allowed.

    Args:
        color: A hex color such as "#00719f" or the short form "#222".
        opacity: 0 is invisible, 1 is solid.

    Returns:
        The same color as `rgba(r, g, b, opacity)` text.
    """
    red, green, blue = _hex_to_channels(color)
    return f"rgba({red}, {green}, {blue}, {opacity})"


def blend(first_color: str, second_color: str, fraction: float) -> str:
    """Mix two hex colors. 0 gives the first, 1 gives the second.

    Args:
        first_color: Hex color at fraction 0.
        second_color: Hex color at fraction 1.
        fraction: How far to travel from the first toward the second.

    Returns:
        The mixed color as "#rrggbb".
    """
    mixed = []
    for first, second in zip(
        _hex_to_channels(first_color), _hex_to_channels(second_color), strict=True
    ):
        mixed.append(round(first + (second - first) * fraction))
    return "#{:02x}{:02x}{:02x}".format(*mixed)


def group_color_name(number: int) -> str:
    """Name a group's color in words, inside a sentence.

    Args:
        number: The group's number, from 1 up.

    Returns:
        Such as "teal". From the 15th on it is a lighter one of the same colors.
    """
    rounds, index = divmod(number - 1, len(GROUP_COLORS))
    name = GROUP_COLOR_LABELS[index].lower()
    return f"a lighter {name}" if rounds else name


def group_color(group: str, numbers: Mapping[str, int]) -> str:
    """Pick the color of a category group.

    Args:
        group: The group's name.
        numbers: Every group's number, from `finance.group_colors.read_numbers`.

    Returns:
        The color as "#rrggbb". A group without a number is drawn like "No group".
    """
    if group == UNCATEGORIZED_GROUP:
        return UNCATEGORIZED_COLOR
    if group not in numbers:
        return NO_GROUP_COLOR
    # `divmod` gives how often the list was used up, and the place in it.
    rounds, index = divmod(numbers[group] - 1, len(GROUP_COLORS))
    # Each further round goes part of the REMAINING way to white, so it never arrives.
    share = 1 - (1 - GROUP_COLOR_LIGHTER_STEP) ** rounds
    return blend(GROUP_COLORS[index], CARD_COLOR, share)


def person_source_shade(family: ColorFamily, rank: int, source_count: int) -> str:
    """Pick the colour of one person's income source in the Income chart.

    Rank 0 (the person's biggest source) gets the darkest shade; the last rank
    gets the lightest; the ranks between are spread evenly. A person with one
    source gets the darkest.

    The fraction used here is a position along a colour range, not money, so
    ordinary division is fine.

    Args:
        family: The person's shades, from `family_of`.
        rank: 0 for the person's biggest source, up to `source_count - 1`.
        source_count: How many sources the person has (at least 1).

    Returns:
        The colour as "#rrggbb".

    Raises:
        ValueError: If `source_count` is below 1, or the
            rank is outside 0 to `source_count - 1`.
    """
    if source_count < 1:
        raise ValueError(f"source_count must be at least 1, got {source_count}")
    if not 0 <= rank < source_count:
        raise ValueError(f"rank {rank} is outside 0 to {source_count - 1}")

    if source_count == 1:
        return family.deep
    return blend(family.deep, family.light, rank / (source_count - 1))


def gradient_colorscale(stops: tuple[str, ...]) -> list[list]:
    """Turn color stops into a Plotly colorscale (positions 0 to 1).

    A colorscale tells Plotly which color a value gets: the lowest value gets
    the first stop, the highest gets the last, and values between are blended.

    Args:
        stops: Two or more hex colors, in order.

    Returns:
        Pairs of [position, color], evenly spaced.
    """
    last_index = len(stops) - 1
    return [[index / last_index, color] for index, color in enumerate(stops)]


def gradient_color_at(stops: tuple[str, ...], fraction: float) -> str:
    """Pick the color a given fraction of the way along a gradient.

    Args:
        stops: Two or more hex colors, in order.
        fraction: 0 is the first stop, 1 is the last (clamped to that range).

    Returns:
        A "#rrggbb" color.
    """
    fraction = min(max(fraction, 0.0), 1.0)
    last_index = len(stops) - 1
    position = fraction * last_index

    # Find which two neighbouring stops the position sits between.
    lower = min(int(position), last_index - 1)
    return blend(stops[lower], stops[lower + 1], position - lower)


# ---------------------------------------------------------------------------
# Foldable chart cards and the pinned filter bar (see app/components/fold.py)
# ---------------------------------------------------------------------------

# The heading of a chart card is a real button (so the keyboard works) made to look
# like plain heading text: no padding, no border, same color. `text-start` keeps a
# long title that wraps on a narrow window aligned to the left.
CHART_FOLD_BUTTON_CLASS = (
    "btn p-0 border-0 text-reset fw-semibold d-flex gap-2 align-items-center "
    + CARD_TITLE_CLASS
    + " text-start"
)
# A button made to look like a link.
JUMP_LINK_CLASS = "btn btn-link p-0 mb-2"
# The Items list is sized from its rows, so these are the pixel sizes of AG
# Grid's Quartz look (measured in Chrome): one row, the header row (the
# filter row under it is the same height), and the grid's top and bottom
# border together.
GRID_ROW_HEIGHT_PX = 42
# The Transactions list: the tick box and the arrow each take this much.
TICK_COLUMN_WIDTH_PX = 48
GRID_HEADER_HEIGHT_PX = 48
GRID_BORDER_PX = 2
# Rows of room kept when the Items list is empty, so AG Grid's "No items
# yet..." message has space to show.
GRID_EMPTY_ROW_SPACE = 2
# The most Items rows shown before the list scrolls inside itself. At 6 rows
# the first linked row still shows fully on a 1130 x 900 window.
ITEMS_GRID_ROW_LIMIT = 6
# Items rows hold two lines, because thirteen columns leave each one narrow.
ITEMS_ROW_HEIGHT_PX = 56
# The filter bar stays at the top of the window while the page scrolls. In
# CSS, `position: sticky` means "scroll normally until you reach the top of the
# window, then stay there"; Bootstrap's `sticky-md-top` class does that only
# on windows at least 768 px wide (Bootstrap's "md" size). On a phone the bar
# wraps onto three rows and would cover about a fifth of the screen, so there
# it scrolls away with the page instead. `bg-body` stops the page showing
# through behind it.
PINNED_BAR_CLASS = "sticky-md-top fern-filter-bar mb-4"
# Layer order (a higher number draws on top): page drop-downs (1000) slide under the
# pinned bar (Bootstrap's sticky layer, 1020); the menu and side bar (1030, set in
# `fern.css`) open over the bar; in-page windows (1055) cover all.
MENU_LAYER = 1030


# ---------------------------------------------------------------------------
# Menu, side bar and page frame (see app/components/navbar.py and fern.css)
# ---------------------------------------------------------------------------

# Empty: the top bar gets no Bootstrap color; `fern.css` paints it.
TOP_BAR_COLOR = ""
TOP_BAR_CLASS = "fern-top-bar"
TAB_CLASS = "fern-tab"
ACTIVE_TAB_CLASS = "fern-tab fern-tab-current"
SIDE_BAR_CLASS = "fern-side-bar"
SIDE_ENTRY_CLASS = "fern-side-entry"
CURRENT_SIDE_ENTRY_CLASS = "fern-side-entry fern-side-entry-current"
SIDE_ICON_CLASS = "fern-side-icon"
SIDE_LABEL_CLASS = "fern-side-label"
SIDE_COUNT_CLASS = "fern-side-count"
SIDE_DOT_CLASS = "fern-side-dot"
SYNCED_CLASS = "fern-synced"
# The right end of the top bar: the "Synced" text and the gear.
BAR_END_CLASS = "fern-bar-end"
GEAR_CLASS = "fern-gear"
CURRENT_GEAR_CLASS = "fern-gear fern-gear-current"
ICON_FOLDER_URL = "/assets/icons/"

# The app's name as a picture, at the left of the top bar. `fern.css` shows the whole
# logo on a wide window and only its first letter on a narrow one.
BRAND_FOLDER_URL = "/assets/brand/"
LOGO_FILE = "granary-logo.svg"
INITIAL_FILE = "granary-initial.svg"
LOGO_CLASS = "fern-logo"
INITIAL_CLASS = "fern-initial"
# For a phone's or tablet's home screen (see `app/main.py`).
TOUCH_ICON_FILE = "granary-icon-180.png"
MANIFEST_FILE = "manifest.json"

# The frame around the side bar and the page, and the page's centered column.
SHELL_CLASS = "fern-shell"
# The Transactions page grows wider than the others (`fern.css`).
TRANSACTIONS_PAGE_CLASS = "fern-transactions"
TRANSACTIONS_TOOLS_CLASS = "fern-transactions-tools"
TRANSACTIONS_LINE_CLASS = "fern-transactions-line"
# The ticked rows (or the Undo message) with their small buttons, on that line.
BULK_LINE_CLASS = "fern-bulk"
# The app's date box: a text box with a calendar button (`date_box.py`).
TYPED_DATE_CLASS = "fern-typed-date"

# ---------------------------------------------------------------------------
# The Duplicates page. The looks are in `fern.css`. The page classes
# also tell the style sheet to hide the date bar, and in Review Mode the side bar.
# ---------------------------------------------------------------------------
DUPLICATES_CONFIRM_COLOR = "primary"
DUPLICATES_PLAIN_COLOR = "secondary"
# A button that looks like a link (Undo).
DUPLICATES_UNDO_COLOR = "link"
DUPLICATES_PAGE_CLASS = "fern-duplicates"
DUPLICATES_REVIEW_CLASS = "fern-duplicates-review"
DUPLICATES_QUIET_CLASS = "fern-dup-quiet"
DUPLICATES_REVIEW_MODE_CLASS = "btn btn-primary btn-lg fern-dup-review-button"
DUPLICATES_BACK_CLASS = "btn btn-secondary fern-dup-back"
DUPLICATES_TABLE_CLASS = "fern-dup-table"
DUPLICATES_ROW_LINK_CLASS = "fern-dup-row-link"
DUPLICATES_NUMBER_CLASS = "fern-dup-number"
DUPLICATES_SCORE_CLASS = "fern-dup-score"
DUPLICATES_ICON_CLASS = "fern-dup-icon"
DUPLICATES_WARNING_MARK_CLASS = "fern-dup-mark"
DUPLICATES_BULK_CLASS = "fern-dup-bulk"
DUPLICATES_TOP_CLASS = "fern-dup-top"
DUPLICATES_PROGRESS_CLASS = "fern-dup-progress"
DUPLICATES_QUESTION_CLASS = "fern-dup-question"
DUPLICATES_SIDES_CLASS = "fern-dup-sides"
DUPLICATES_SIDE_CLASS = "fern-dup-side"
DUPLICATES_SIDE_HEAD_CLASS = "fern-dup-side-head"
DUPLICATES_AMOUNT_CLASS = "fern-dup-amount"
DUPLICATES_LABEL_CLASS = "fern-dup-label"
DUPLICATES_VALUE_CLASS = "fern-dup-value"
DUPLICATES_DIFFERENT_CLASS = "fern-dup-different"
DUPLICATES_WARNING_CLASS = "fern-dup-warning"
DUPLICATES_CHOICES_CLASS = "fern-dup-choices"
DUPLICATES_CONFIRM_CLASS = "fern-dup-choice"
DUPLICATES_KEEP_CLASS = "fern-dup-choice fern-dup-choice-keep"
DUPLICATES_MESSAGE_CLASS = "fern-dup-message"

# ---------------------------------------------------------------------------
# The Review page. It shares some looks with Duplicates and
# Transactions. The page classes also hide the date bar and, in Review Mode, the
# side bar.
# ---------------------------------------------------------------------------
REVIEW_PAGE_CLASS = "fern-review"
REVIEW_FILTERS_CLASS = "fern-review-filters"
REVIEW_OWN_CLASS = "fern-review-own"
REVIEW_OWN_ROW_CLASS = "fern-review-own-row"
REVIEW_QUIET_CLASS = "fern-review-quiet"
REVIEW_ACCEPT_CLASS = "fern-review-accept"
REVIEW_MEMORY_CLASS = "fern-review-memory"
REVIEW_CARDS_CLASS = "fern-review-cards"
REVIEW_CARD_CLASS = "fern-review-card"
REVIEW_CARD_OWN_CLASS = "fern-review-card-own"
REVIEW_CARD_FACTS_CLASS = "fern-review-card-facts"
REVIEW_CARD_AMOUNT_CLASS = "fern-review-card-amount"
REVIEW_CARD_ACCEPT_CLASS = "fern-review-card-accept"
REVIEW_CARD_CHOICE_CLASS = "fern-review-card-choice"
REVIEW_CARD_EXTRAS_CLASS = "fern-review-card-extras"
REVIEW_CARD_NOTE_CLASS = "fern-review-card-note"
REVIEW_CARD_ROW_CLASS = "fern-review-card-row"
REVIEW_CARD_DELAY_CLASS = "fern-review-card-delay"
REVIEW_CARD_NONE_CLASS = "fern-review-card-none"
REVIEW_CARD_PICK_CLASS = "fern-review-card-pick"
SAME_SHOP_ROWS_CLASS = "fern-same-shop"
SAME_SHOP_ROW_CLASS = "fern-same-shop-row"
SAME_SHOP_STOP_CLASS = "fern-same-shop-stop"
SHORTCUT_LINES_CLASS = "fern-shortcuts"
SHORTCUT_LINES_OFF_CLASS = "fern-shortcuts-off"
SETTING_SWITCH_CLASS = "fern-setting-switch"
REVIEW_CARD_MESSAGE_CLASS = "fern-review-card-message"
# The order link and the count, together at the right of the top line.
REVIEW_CARD_COUNT_CLASS = "fern-review-card-count"

SIDE_HOLDER_CLASS = "fern-side-holder"
MAIN_CLASS = "fern-main"

# A page's heading row, the white rounded card a section sits in, and the
# Categories / Rules switch.
PAGE_HEADING_CLASS = "fern-page-heading"

# Data Management. `fern.css` gives these their look.
QUIET_BUTTON_COLOR = "light"
# A button that looks like a link in the text ("Clear" above the list).
LINK_BUTTON_COLOR = "link"
HEADLINE_ROW_CLASS = "fern-headline-row"
HEADLINE_CLASS = "fern-headline"
NEEDS_BOX_CLASS = "fern-needs-box"
NEEDS_ROW_CLASS = "fern-needs-row"
FOLD_CLASS = "fern-fold"
WHEN_FOLDED_CLASS = "fern-when-folded"
WHEN_OPEN_CLASS = "fern-when-open"
ACCOUNT_ROW_CLASS = "fern-account-row"
ACCOUNT_NAME_CLASS = "fern-account-name"
ACCOUNT_WORDS_CLASS = "fern-account-words"
# The dot of an account line, by what it means (`finance/data_status.py`).
DOT_CLASSES = {
    "ok": "fern-dot fern-dot-ok",
    "needs_you": "fern-dot fern-dot-needs-you",
    "waiting": "fern-dot fern-dot-waiting",
}
UPLOAD_ROW_CLASS = "fern-upload-row"
# The Accounts page: owner headings, one line per account, the opened panel.
OWNER_HEADING_CLASS = "fern-owner-heading"
# The dot in an owner's color, by the name of the color family.
OWNER_DOT_CLASSES = {
    name: f"fern-owner-dot fern-owner-dot-{name}" for name in COLOR_FAMILIES
}
# "Who carried what" on Overview; the bar has its person's color.
CARRIED_CLASS = "fern-carried"
CARRIED_SINCE_CLASS = "fern-visual-quiet fern-carried-since"
CARRIED_BODY_CLASS = "fern-carried-body"
CARRIED_NAMES_CLASS = "fern-carried-names"
CARRIED_BLOCK_CLASS = "fern-carried-block"
CARRIED_LINE_CLASS = "fern-carried-line"
CARRIED_NAME_CLASS = "fern-carried-name"
CARRIED_TRACK_CLASS = "fern-carried-track"
CARRIED_AMOUNT_CLASS = "fern-carried-amount"
CARRIED_NOTES_CLASS = "fern-carried-notes"
CARRIED_WARNINGS_CLASS = "fern-carried-warnings"
CARRIED_ESTIMATE_CLASS = "fern-carried-estimate"
# A yellow line with "!", and the window for estimates that its link opens.
ATTENTION_LINE_CLASS = "fern-attention-line"
ATTENTION_MARK_CLASS = "fern-attention-mark"
ESTIMATE_LINK_CLASS = "fern-estimate-link"
ESTIMATE_LINE_CLASS = "fern-estimate-line"
ESTIMATE_FIELD_CLASS = "fern-estimate-field"
ESTIMATE_MONEY_CLASS = "fern-estimate-money"
ESTIMATE_BUTTONS_CLASS = "fern-estimate-buttons"
CARRIED_BAR_CLASSES = {
    name: f"fern-carried-bar fern-owner-dot-{name}" for name in COLOR_FAMILIES
}
ACCOUNT_LINE_CLASS = "fern-account-line"
OPEN_ACCOUNT_LINE_CLASS = "fern-account-line fern-account-line-open"
ACCOUNT_TYPE_CLASS = "fern-account-type"
ACCOUNT_MARK_CLASS = "fern-account-mark"
ACCOUNT_AMOUNT_CLASS = "fern-account-amount"
CHEVRON_CLASS = "fern-chevron"
ACCOUNT_PANEL_CLASS = "fern-account-panel"
MONTH_ROW_CLASS = "fern-month-row"
MORE_MONTHS_CLASS = "fern-more-months"
PANEL_HEADING_CLASS = "fern-panel-heading"
# A loaded Schwab file and its field "This file runs through".
FILE_ENTRY_CLASS = "fern-file-entry"
FILE_NAME_CLASS = "fern-file-name"
FILE_DAY_CLASS = "fern-file-day"
FILE_LIST_CLASS = "fern-file-list"
OUTLINE_BUTTON_COLOR = "secondary"
# A link-like button in the quiet text color, and the filled "Add" button.
QUIET_LINK_CLASS = "text-body-secondary text-decoration-none"
MAIN_SUMMARY_CLASS = "btn btn-success fern-button-summary"
# A page's folded "Add ..." form, and the row holding the Categories switch.
ADD_FOLD_CLASS = "fern-add-fold"
SWITCH_ROW_CLASS = "fern-switch-row"
# One bank service on the Connections page.
CONNECTION_CARD_CLASS = "fern-card fern-connection"
# The Categories page: one row per group, one chip per category.
GROUP_ROW_CLASS = "fern-group-row"
CHIPS_CLASS = "fern-chips"
CHIP_CLASS = "fern-chip"
OPEN_CHIP_CLASS = "fern-chip fern-chip-open"
CATEGORY_PANEL_CLASS = "fern-account-panel fern-category-panel"
# The links Rename · Move · ... in it, and the one form they open.
PANEL_LINKS_CLASS = "fern-panel-links"
PANEL_LINK_CLASS = "fern-panel-link"
PANEL_FORM_CLASS = "fern-panel-form"
PANEL_BUTTONS_CLASS = "fern-panel-buttons"
# The Review tick box in that form: level with the boxes beside it, also when the
# extras under the category make the row taller.
RULE_REVIEW_CLASS = "fern-rule-review"
# The "Also" box in the Categories window.
EXTRAS_BOX_CLASS = "fern-extras-box"
# "+ add another" in the Add a rule form: a small link that unfolds a box.
EXTRAS_FOLD_CLASS = "fern-extras-fold"
# The Categories window's row of buttons, with "Use the rule's again" on the right.
WINDOW_BUTTONS_CLASS = "fern-window-buttons"
# The Settings page: a choice beside its Save button, and the messages under it.
SETTING_ROW_CLASS = "fern-setting-row"
SETTING_CHOICE_CLASS = "fern-setting-choice"
SETTING_MESSAGE_CLASS = "fern-setting-message"
# A sentence under a choice; without words it takes no room.
SETTING_NOTE_CLASS = "fern-setting-note"
# The words above colors or tick boxes, as large as the label above a box.
CHOICE_TITLE_CLASS = "form-label fern-choice-title"
# A row of round colors to choose from, for a person and for a category group.
COLOR_CHOICE_CLASS = "fern-color-choice"
COLOR_LABEL_CLASS = "fern-color-label"
COLOR_DOT_CLASS = "fern-color-dot"
COLOR_USER_CLASS = "fern-color-user"
# The green line under it that says who gets another color.
COLOR_NOTE_CLASS = "fern-color-note"
# The People card: a line per person, and the form that opens in it.
PERSON_LINE_CLASS = "fern-person-line"
PERSON_NAME_CLASS = "fern-person-name"
PERSON_BUTTONS_CLASS = "fern-person-buttons"
PERSON_FORM_CLASS = "fern-person-form"
PERSON_LEAVING_CLASS = "fern-person-leaving"
PERSON_QUESTION_CLASS = "fern-person-question"
# The start of an empty app: a narrow column of numbered steps.
START_CLASS = "fern-start"
START_STEP_CLASS = "fern-card fern-start-step"
START_NUMBER_CLASS = "fern-start-number"
START_DONE_CLASS = "fern-start-number fern-start-done"
START_ROW_CLASS = "fern-start-row"
START_LINK_CLASS = "fern-start-link"
# A tick box per person, and a row of them with a button behind it.
PEOPLE_BOXES_CLASS = "fern-people-boxes"
PEOPLE_ROW_CLASS = "fern-people-row"
# An underlined button in the quiet color, for something seldom done.
QUIET_TEXT_BUTTON_CLASS = "fern-quiet-text-button"
# A link in the same look, for a page that is seldom needed.
QUIET_PAGE_LINK_CLASS = "fern-quiet-page-link"
# What stands at the right of the heading of Transactions.
HEADING_ACTIONS_CLASS = "fern-heading-actions"

# Deleting: the window that asks, and the page with everything that is left out.
DELETE_WINDOW_CLASS = "fern-delete-window"
DELETED_PAGE_CLASS = "fern-deleted"
DELETED_TABLE_CLASS = "fern-deleted-table"
DELETED_NUMBER_CLASS = "fern-deleted-number"
DELETED_QUIET_CLASS = "fern-deleted-quiet"
# The account has a column of its own, or stands under the text in a narrow window.
DELETED_ACCOUNT_CLASS = "fern-deleted-account"
DELETED_ACCOUNT_BELOW_CLASS = "fern-deleted-account-below"
# Brokerage money: the same table, with menus in its last column.
MONEY_TABLE_CLASS = "fern-deleted-table fern-money-table"
MONEY_MENUS_CLASS = "fern-money-menus"
# A fold whose clickable line looks like a button.
BUTTON_SUMMARY_CLASS = "btn btn-outline-secondary fern-button-summary"
# A button that looks like plain text, for a rarely used action.
TEXT_BUTTON_COLOR = "link"
CARD_CLASS = "fern-card"
SWITCH_CLASS = "fern-switch"
SWITCH_CHOICE_CLASS = "fern-switch-choice"
CURRENT_SWITCH_CHOICE_CLASS = "fern-switch-choice fern-switch-choice-current"


# ---------------------------------------------------------------------------
# The visuals of Overview (`app/visuals/`). Looks in `fern.css`.
# ---------------------------------------------------------------------------
VISUALS_CLASS = "fern-visuals"
VISUAL_CLASS = "fern-visual"
# A visual that shares its row with its neighbor; every other one fills the row.
VISUAL_HALF_CLASS = "fern-visual-half"
VISUAL_HEADER_CLASS = "fern-visual-header"
VISUAL_TITLE_CLASS = "fern-visual-title"
VISUAL_TOOLS_CLASS = "fern-visual-tools"
VISUAL_QUIET_CLASS = "fern-visual-quiet"
# A sentence above or below a chart.
VISUAL_NOTE_CLASS = "fern-visual-note"
LABELLED_SWITCH_CLASS = "fern-labelled-switch"
# A switch that hides while its chart shows one part only, and the mark that says so.
NOT_IN_FOCUS_CLASS = "fern-not-in-focus"
FOCUSED_CLASS = "fern-focused"
# The Sankey (`app/visuals/money_flow.py`).
FLOW_CLASS = "fern-flow"
FLOW_WIDE_CLASS = "fern-flow-drawing fern-flow-wide"
FLOW_NARROW_CLASS = "fern-flow-drawing fern-flow-narrow"
# Wider room on the left, for the names of several people together.
FLOW_JOINT_CLASS = "fern-flow-joint"
FLOW_LEFT_CLASS = "fern-flow-labels fern-flow-left"
FLOW_RIGHT_CLASS = "fern-flow-labels fern-flow-right"
FLOW_CANVAS_CLASS = "fern-flow-canvas"
FLOW_STREAM_CLASS = "fern-flow-stream"
FLOW_CLICKABLE_CLASS = "fern-flow-clickable"
FLOW_LABEL_CLASS = "fern-flow-label"
FLOW_NAME_CLASS = "fern-flow-name"
FLOW_AMOUNT_CLASS = "fern-flow-amount"
FLOW_TOTAL_CLASS = "fern-flow-total"
FLOW_BAR_CLASS = "fern-flow-bar"
FLOW_FEWER_CLASS = "btn btn-link fern-flow-fewer"
# The refund switch beside the page's heading.
REFUND_SWITCH_CLASS = "fern-refund-switch"
# The label at the bottom of the window that names what is selected.
SELECTION_LABEL_CLASS = "fern-selection"
SELECTION_WORDS_CLASS = "fern-selection-words"
SELECTION_CLEAR_CLASS = "fern-selection-clear"
SELECTION_OPEN_CLASS = "fern-selection-open"
VISUAL_BODY_CLASS = "fern-visual-body"
OUTLINE_CLASS = "fern-outline"
EMPTY_NOTE_CLASS = "fern-empty-note"
# A row of choices of which one is on, drawn as pills.
SEGMENTS_CLASS = "fern-segments"
SEGMENT_CLASS = "fern-segment"
DATE_MENU_CLASS = "fern-date-menu"
DATE_BUTTON_CLASS = "fern-date-button"
DATE_LIST_CLASS = "fern-date-list"
DATE_BOXES_CLASS = "fern-date-boxes"
DATE_BOX_CLASS = "fern-date-box"
# A switch inside the date menu, and a box to tick above a chart.
DATE_SWITCH_CLASS = "fern-date-switch"
TICK_BOX_CLASS = "fern-tick-box"

# Account Totals (`app/visuals/account_totals.py`), styled in `fern.css`.
HELD_CHART_CLASS = "fern-held"
HELD_SIZE_CLASSES = {
    "tall": "fern-held-tall",
    "medium": "fern-held-medium",
    "thin": "fern-held-thin",
}
HELD_BODY_CLASS = "fern-held-body"
HELD_ROWS_CLASS = "fern-held-rows"
HELD_ROW_CLASS = "fern-held-row"
HELD_LABEL_CLASS = "fern-held-label"
HELD_TRACK_CLASS = "fern-held-track"
HELD_BAR_CLASS = "fern-held-bar"
HELD_PIECE_CLASS = "fern-held-piece"
# Diagonal stripes over a color: an estimate.
HATCHED_CLASS = "fern-hatched"
HELD_LINE_CLASS = "fern-held-line"
HELD_SUM_CLASS = "fern-held-sum"
HELD_TOTAL_CLASS = "fern-held-total"
HELD_AFTER_CLASS = "fern-held-after"
HELD_NOTES_CLASS = "fern-held-notes"
HELD_BESIDE_CLASS = "fern-held-beside"
HELD_BESIDE_NAME_CLASS = "fern-held-beside-name"
HELD_BESIDE_AMOUNT_CLASS = "fern-held-beside-amount"
HELD_KEY_CLASS = "fern-held-key"
HELD_HEADING_CLASS = "fern-held-heading"
HELD_AS_OF_CLASS = "fern-held-as-of"
HELD_UNDER_CLASS = "fern-held-under"
HELD_STEPPED_CLASS = "fern-held-stepped"
# "Where the money went": the ring with its list beside it, and the totals under them.
RING_ROW_CLASS = "fern-ring-row"
RING_CLASS = "fern-ring"
RING_SLICE_CLASS = "fern-ring-slice"
RING_MIDDLE_CLASS = "fern-ring-middle"
RING_LABEL_CLASS = "fern-ring-label"
RING_TOTAL_CLASS = "fern-ring-total"
GROUP_LIST_CLASS = "fern-group-list"
GROUP_LINE_CLASS = "fern-group-line"
GROUP_DOT_CLASS = "fern-group-dot"
GROUP_NAME_CLASS = "fern-group-name"
GROUP_AMOUNT_CLASS = "fern-group-amount"
TOTALS_CLASS = "fern-totals"
TOTAL_LABEL_CLASS = "fern-total-label"
TOTAL_AMOUNT_CLASS = "fern-total-amount"
TOTAL_GOOD_CLASS = "fern-total-amount fern-total-good"


def button_class(color: str, *more: str) -> str:
    """Give Bootstrap's class names for a plain `html.Button`.

    `dbc.Button` writes these itself, but it takes no `data-` attributes, which the
    keyboard shortcuts need.

    Args:
        color: One of the button colors above.
        *more: Further class names.

    Returns:
        For example `btn btn-link`.
    """
    return " ".join(["btn", f"btn-{color}", *more])


# Investments (`fern.css`, "Investments"). All four visuals use the first group.
INVEST_CLASS = "fern-invest"
INVEST_KEY_CLASS = "fern-invest-key"
INVEST_KEY_LINE_CLASS = "fern-invest-key-line"
INVEST_ACCOUNT_CLASS = "fern-invest-account"
INVEST_NAME_CLASS = "fern-invest-name"
INVEST_AMOUNT_CLASS = "fern-invest-amount"
INVEST_QUIET_CLASS = "fern-invest-quiet"
INVEST_UNDER_CLASS = "fern-invest-under"
INVEST_BAR_CLASS = "fern-invest-bar"
INVEST_TRACK_CLASS = "fern-invest-track"
# What the money is for.
PURPOSE_BODY_CLASS = "fern-purpose-body"
PURPOSE_ROW_CLASS = "fern-purpose-row"
PURPOSE_TOTAL_CLASS = "fern-total-amount fern-purpose-total"
PURPOSE_ACCOUNT_CLASS = "fern-purpose-account"
PURPOSE_CHANGE_CLASS = "fern-purpose-change"
PURPOSE_NOTE_CLASS = "fern-purpose-note"
# Added or grown.
GROWN_ACCOUNT_CLASS = "fern-grown-account"
GROWN_VALUES_CLASS = "fern-grown-values"
GROWN_ROW_CLASS = "fern-grown-row"
# Holdings.
HOLDING_LIST_CLASS = "fern-holding-list"
HOLDING_ROW_CLASS = "fern-holding-row"
HOLDING_HEAD_CLASS = "fern-holding-row fern-holding-head"
# The window that divides an account.
SPLIT_WINDOW_CLASS = "fern-split-window"
SPLIT_LINE_CLASS = "fern-split-line"
SPLIT_PERCENT_CLASS = "fern-split-percent"
SPLIT_TOTALS_CLASS = "fern-split-totals"
SPLIT_NOTE_CLASS = "fern-split-note"
# How pale market movement and money taken out are beside money added: this much white.
PALE_FRACTION = 0.55
