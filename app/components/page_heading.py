"""The top of every subpage: its name, and the white cards under it.

Each page of a tab starts with a heading, and
its content sits in white rounded cards. "Categories & rules" is one side bar
entry over two pages, so its heading also carries a two-way switch between
them.

These functions only build display pieces; they read no data.
"""

from dash import dcc, html

from app import theme

CATEGORIES_PATH = "/categories"
RULES_PATH = "/rules"
CATEGORIES_AND_RULES_TITLE = "Categories & rules"
SWITCH_CHOICES = ((CATEGORIES_PATH, "Categories"), (RULES_PATH, "Rules"))


def heading(title: str, switch: html.Div | None = None) -> html.Div:
    """Build a page's heading row.

    Args:
        title: The page's name, shown large.
        switch: An optional control shown at the right of the name.

    Returns:
        The row.
    """
    children = [html.H1(title)]
    if switch is not None:
        children.append(switch)
    return html.Div(children, className=theme.PAGE_HEADING_CLASS)


def card(*children: object) -> html.Div:
    """Put some pieces of a page in one white rounded card.

    Args:
        children: Dash components, in order.

    Returns:
        The card. An empty one is hidden by the style sheet.
    """
    return html.Div(list(children), className=theme.CARD_CLASS)


def categories_switch(current_path: str) -> html.Div:
    """Build the "Categories / Rules" switch, with one side marked as showing.

    Args:
        current_path: The address of the page it is drawn on.

    Returns:
        Two links side by side.
    """
    links = []
    for path, label in SWITCH_CHOICES:
        css_class = (
            theme.CURRENT_SWITCH_CHOICE_CLASS
            if path == current_path
            else theme.SWITCH_CHOICE_CLASS
        )
        links.append(dcc.Link(label, href=path, className=css_class))
    return html.Div(links, className=theme.SWITCH_CLASS)


def icon(name: str) -> html.Span:
    """Show a drawing from `assets/icons/`, colored like the text beside it.

    Args:
        name: The file's name without `.svg`.

    Returns:
        The drawing. A screen reader skips it.
    """
    address = f"url({theme.ICON_FOLDER_URL}{name}.svg)"
    return html.Span(
        className=theme.DUPLICATES_ICON_CLASS,
        style={"maskImage": address, "WebkitMaskImage": address},
        **{"aria-hidden": "true"},
    )
