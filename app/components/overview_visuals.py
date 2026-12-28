"""The visuals of Overview, from top to bottom.

This list IS the page. The first visual shown gives the page its heading, whichever it
is. To hide a chart, take its line out. To move it, move its line. To
show one twice, add a line with another place key. Nothing else has to change. Every
visual named here stands in the catalog (`app/visuals/catalog.py`).
"""

from app.visuals.visual import PlacedVisual

OVERVIEW_VISUALS: tuple[PlacedVisual, ...] = (
    PlacedVisual("overview-accounts", "account-totals"),
    PlacedVisual("overview-ring", "where-money-went"),
    PlacedVisual("overview-flow", "money-flow", own_row=True),
    PlacedVisual("overview-income", "income-by-month", anchor="income"),
    PlacedVisual("overview-who-paid", "who-paid"),
    PlacedVisual("overview-carried", "who-carried-what"),
    PlacedVisual("overview-map", "map-places", anchor="map"),
    PlacedVisual("overview-people", "person-totals", anchor="people"),
    PlacedVisual("overview-transfers", "person-transfers"),
)

# Map and People were pages of their own once. Their old addresses still work: the
# server answers with the new address, and `visual_loading.js` goes to the chart whose
# `anchor` is behind the "#".
OLD_ADDRESSES = {"/map": "/#map", "/people": "/#people"}
