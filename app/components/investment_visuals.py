"""The visuals of the Investments page, from top to bottom.

This list IS the page, like `overview_visuals.py` is for Overview: to hide a visual take
its line out, to move it move its line, to show it twice add a line with another place
key. Every visual named here stands in the catalog (`app/visuals/catalog.py`).
"""

from app.visuals.visual import PlacedVisual

INVESTMENT_VISUALS: tuple[PlacedVisual, ...] = (
    PlacedVisual("investments-purpose", "money-purpose", own_row=True),
    PlacedVisual("investments-values", "value-over-time"),
    PlacedVisual("investments-grown", "added-or-grown"),
    PlacedVisual("investments-holdings", "holdings-dividends"),
)
