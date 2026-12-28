"""Tests for the Map's outline file: known places lie where they belong."""

import json

import pytest

from app.figures.map_geometry import world_point
from tools import build_map_outline

OUTLINE = json.loads(build_map_outline.OUTLINE_FILE.read_text())


def is_on_land(level: dict, latitude: float, longitude: float) -> bool:
    """Say whether a place lies inside a country of one level.

    A point is inside a shape when a line from it to the right crosses the shape's
    edges an odd number of times.
    """
    point = world_point(latitude, longitude)
    x, y = point.x * OUTLINE["steps"], point.y * OUTLINE["steps"]
    for shape in level["shapes"]:
        crossings = 0
        for ring in shape["rings"]:
            points = list(zip(ring[0::2], ring[1::2], strict=True))
            for (x1, y1), (x2, y2) in zip(points, points[1:], strict=False):
                if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                    crossings += 1
        if crossings % 2:
            return True
    return False


def test_there_are_two_levels_of_detail() -> None:
    """Check: far out and close up, the finer one with more points."""
    coarse, fine = OUTLINE["levels"]

    def points(level: dict) -> int:
        return sum(len(r) for s in level["shapes"] for r in s["rings"])

    assert coarse["detail"] > fine["detail"]
    assert points(coarse) < points(fine)


@pytest.mark.parametrize("level", [0, 1])
@pytest.mark.parametrize(
    ("name", "latitude", "longitude", "land"),
    [
        ("Hamburg", 53.55, 9.99, True),
        ("Lisbon", 38.75, -9.14, True),
        ("Auckland", -36.90, 174.80, True),
        ("Portland", 45.52, -122.68, True),
        ("mid-Atlantic", 30.0, -40.0, False),
    ],
)
def test_known_places(
    level: int, name: str, latitude: float, longitude: float, land: bool
) -> None:
    """Check: at both levels."""
    assert is_on_land(OUTLINE["levels"][level], latitude, longitude) is land, name


def test_every_box_holds_its_shape() -> None:
    """Check: the browser skips shapes by their box, so the box must be right."""
    for level in OUTLINE["levels"]:
        for shape in level["shapes"]:
            left, top, right, bottom = shape["box"]
            for ring in shape["rings"]:
                assert left <= min(ring[0::2]) and max(ring[0::2]) <= right
                assert top <= min(ring[1::2]) and max(ring[1::2]) <= bottom


def test_the_file_is_what_the_tool_makes() -> None:
    """Check: the stored file was not changed by hand or left behind."""
    source = json.loads(build_map_outline.SOURCE_FILE.read_text())

    assert build_map_outline.build(source) == OUTLINE


def test_no_outline_runs_straight_across_the_world() -> None:
    """Check: a country on the date line is not joined the long way round."""
    steps = OUTLINE["steps"]
    for level in OUTLINE["levels"]:
        for shape in level["shapes"]:
            for ring in shape["rings"]:
                across, down = ring[0::2], ring[1::2]
                for index in range(1, len(across)):
                    if min(down[index - 1], down[index]) >= steps - 1:
                        continue
                    assert abs(across[index] - across[index - 1]) <= steps / 2
