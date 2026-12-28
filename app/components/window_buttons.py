"""The one button every window uses to close without doing anything.

How it fits the app: "Cancel", "Close" and "No, keep it" change nothing, so they
must never compete with the green button that saves. Making them in one place
keeps them all the same: white with a thin edge (`fern.css` gives the look).
"""

import dash_bootstrap_components as dbc

from app import theme


def quiet_button(
    label: str, component_id: str | dict, **settings: object
) -> dbc.Button:
    """Build a white button with a thin edge.

    Args:
        label: The words on it, such as `Cancel`.
        component_id: Its ID, so a callback can hear the click.
        settings: Any other `dbc.Button` setting, such as `className`.

    Returns:
        The button.
    """
    return dbc.Button(
        label,
        id=component_id,
        color=theme.SECONDARY_BUTTON_COLOR,
        outline=True,
        **settings,
    )
