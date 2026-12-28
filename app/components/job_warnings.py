"""The warning box for an automatic category job that has failed or stopped.

How it fits the app: `finance/category_jobs.py` decides whether something is wrong and
writes the sentences. This file only puts them in a box. The Dashboard (the page the
app opens on), the Review page and the Sync & upload page show it at the top, so a job
can never stop without somebody seeing it.
"""

import dash_bootstrap_components as dbc
from dash import html

from app import theme


def build(sentences: list[str]) -> dbc.Alert | None:
    """Build the warning box.

    Args:
        sentences: What `category_jobs.warnings` returned, one per job in trouble.

    Returns:
        The box, or None when there is nothing to say (Dash then shows nothing). It
        has no close button on purpose: it goes away when the job works again.
    """
    if not sentences:
        return None
    lines = [html.Div(sentence) for sentence in sentences]
    return dbc.Alert(lines, color=theme.WARNING_COLOR, className="mt-3")
