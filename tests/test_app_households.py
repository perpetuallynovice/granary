"""Tests that every visual works for households of every size."""

from pathlib import Path

import dash
import other_households
import pytest

from app import database
from app.components.investment_visuals import INVESTMENT_VISUALS
from app.components.overview_visuals import OVERVIEW_VISUALS
from app.visuals import catalog, page
from app.visuals.visual import PlaceSettings
from finance import credentials


@pytest.fixture(params=other_households.HOUSEHOLDS)
def household_file(
    request: pytest.FixtureRequest,
    dash_app: dash.Dash,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Make one of the households and give the app its database."""
    path = tmp_path / "people.db"
    other_households.make(path, request.param)
    monkeypatch.setattr(credentials, "SECRETS_FOLDER", tmp_path / "secrets")
    monkeypatch.setattr(database, "_database_path", path)
    return path


def test_every_visual_draws(household_file: Path) -> None:
    """Check: each visual with each choice of person, on its usual settings."""
    choices = ["everyone", *database.read_household().person_ids]
    for placed in (*OVERVIEW_VISUALS, *INVESTMENT_VISUALS):
        visual = catalog.find(placed.visual)
        controls = PlaceSettings.usual(visual).controls
        for person in choices if visual.has_person else choices[:1]:
            settings = PlaceSettings(person=person, controls=controls)
            drawn = page.draw_visual(visual, "one", settings, "with_purchase")
            state = getattr(drawn, "data-state", None)
            assert state != "failed", (visual.key, person)
