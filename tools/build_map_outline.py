"""Make the Map's outline file from the stored country outlines.

    .venv/bin/python tools/build_map_outline.py

It reads `tools/map_source/world_50m.json` (countries from Natural Earth, the file
Plotly's maps use) and writes `app/assets/map_outline.json`, which the browser draws.
Run it only when the source file changes; the result is kept in git.

What it does, in order: it lays every point on the flat world of the Map, leaves out
points that do not change the shape visibly (at two levels of detail), and writes each
country's rings as whole numbers with the box around them.

Words for a beginner: the source is a *TopoJSON* file. It stores every border piece
(an *arc*) once, as small steps from point to point, and builds each country from those
pieces. Simplifying the arcs, not the countries, keeps neighbors touching.
"""

import json
import sys
from pathlib import Path

PROJECT_FOLDER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_FOLDER))

from app.figures.map_geometry import WorldPoint, world_point  # noqa: E402

SOURCE_FILE = PROJECT_FOLDER / "tools" / "map_source" / "world_50m.json"
OUTLINE_FILE = PROJECT_FOLDER / "app" / "assets" / "map_outline.json"

# Coordinates are written as whole numbers: a world is this many steps across.
WORLD_STEPS = 200_000
# How far a left-out point may lie from the simpler line, in degrees: far out and
# close up.
DETAIL_DEGREES = (0.1, 0.02)
FULL_CIRCLE_DEGREES = 360.0
# A ring needs three corners and its closing point.
SMALLEST_RING = 4


def decode_arc(arc: list, scale: list, translate: list) -> list[WorldPoint]:
    """Turn one stored arc into points on the flat world.

    Args:
        arc: Steps `[dx, dy]`, the first from zero.
        scale: Degrees per step, across and up.
        translate: The longitude and latitude of step zero.

    Returns:
        The arc's points.
    """
    across = up = 0
    points = []
    for step_across, step_up in arc:
        across += step_across
        up += step_up
        longitude = across * scale[0] + translate[0]
        latitude = up * scale[1] + translate[1]
        points.append(world_point(latitude, longitude))
    return points


def _distance_from_segment(
    point: WorldPoint, start: WorldPoint, end: WorldPoint
) -> float:
    """How far a point lies from the straight piece between two others."""
    across, down = end.x - start.x, end.y - start.y
    length_squared = across * across + down * down
    along = 0.0
    if length_squared > 0:
        along = (point.x - start.x) * across + (point.y - start.y) * down
        along = max(0.0, min(1.0, along / length_squared))
    off_x = point.x - start.x - along * across
    off_y = point.y - start.y - along * down
    return (off_x * off_x + off_y * off_y) ** 0.5


def simplify(points: list[WorldPoint], tolerance: float) -> list[WorldPoint]:
    """Leave out points that lie close to the line without them.

    This is the Douglas-Peucker method: keep the two ends, find the point furthest
    from the line between them, keep it if it is further than `tolerance`, and do
    the same on both sides of it. A list of pieces still to look at stands in for
    a function calling itself.

    Args:
        points: A line.
        tolerance: In worlds.

    Returns:
        The points that are kept, in order.
    """
    if len(points) < 3:
        return points
    keep = {0, len(points) - 1}
    pieces = [(0, len(points) - 1)]
    while pieces:
        first, last = pieces.pop()
        if last - first < 2:
            continue
        gaps = [
            _distance_from_segment(points[i], points[first], points[last])
            for i in range(first + 1, last)
        ]
        furthest = max(range(len(gaps)), key=gaps.__getitem__)
        if gaps[furthest] <= tolerance:
            continue
        middle = first + 1 + furthest
        keep.add(middle)
        pieces += [(first, middle), (middle, last)]
    return [points[i] for i in sorted(keep)]


def _carry_on(steps: list[tuple[int, int]], step: tuple[int, int]) -> tuple[int, int]:
    """Keep a ring whole where it crosses the date line.

    Fiji, for one, would else be joined by a straight line right across the world. A
    jump of more than half a world is carried on past the edge instead. Along the
    bottom edge the jump is meant: it closes Antarctica.
    """
    if not steps:
        return step
    across, down = step
    before_across, before_down = steps[-1]
    at_bottom = min(down, before_down) >= WORLD_STEPS - 1
    while not at_bottom and across - before_across > WORLD_STEPS / 2:
        across -= WORLD_STEPS
    while not at_bottom and before_across - across > WORLD_STEPS / 2:
        across += WORLD_STEPS
    return across, down


def _ring(arc_numbers: list[int], arcs: list[list[WorldPoint]]) -> list[int]:
    """Join arcs into one ring of whole numbers, x and y in turn.

    A negative number means that arc backwards (`~number` gives which).
    """
    steps: list[tuple[int, int]] = []
    for number in arc_numbers:
        arc = arcs[number] if number >= 0 else arcs[~number][::-1]
        for point in arc:
            step = (round(point.x * WORLD_STEPS), round(point.y * WORLD_STEPS))
            step = _carry_on(steps, step)
            if not steps or steps[-1] != step:
                steps.append(step)
    return [number for step in steps for number in step]


def _shape(polygon: list[list[int]], arcs: list[list[WorldPoint]]) -> dict | None:
    """Build one country piece with its box, or None when nothing is left of it."""
    rings = [_ring(numbers, arcs) for numbers in polygon]
    rings = [ring for ring in rings if len(ring) >= SMALLEST_RING * 2]
    if not rings:
        return None
    across = [value for ring in rings for value in ring[0::2]]
    down = [value for ring in rings for value in ring[1::2]]
    return {
        "box": [min(across), min(down), max(across), max(down)],
        "rings": rings,
    }


def build(source: dict) -> dict:
    """Turn the source outlines into the file the browser draws.

    Args:
        source: The parsed TopoJSON file.

    Returns:
        `{"steps": ..., "levels": [coarse, fine]}`, each level with its `detail` in
        degrees and its `shapes`.
    """
    scale, translate = source["transform"]["scale"], source["transform"]["translate"]
    decoded = [decode_arc(arc, scale, translate) for arc in source["arcs"]]

    polygons = []
    for country in source["objects"]["countries"]["geometries"]:
        if country["type"] == "Polygon":
            polygons.append(country["arcs"])
        else:
            polygons.extend(country["arcs"])

    levels = []
    for degrees in DETAIL_DEGREES:
        tolerance = degrees / FULL_CIRCLE_DEGREES
        arcs = [simplify(arc, tolerance) for arc in decoded]
        shapes = [_shape(polygon, arcs) for polygon in polygons]
        levels.append({"detail": degrees, "shapes": [s for s in shapes if s]})
    return {"steps": WORLD_STEPS, "levels": levels}


def main() -> int:
    """Read the source, write the outline file, and say how big it is."""
    outline = build(json.loads(SOURCE_FILE.read_text()))
    OUTLINE_FILE.write_text(json.dumps(outline, separators=(",", ":")) + "\n")
    for level in outline["levels"]:
        points = sum(len(r) // 2 for s in level["shapes"] for r in s["rings"])
        print(f"Detail {level['detail']} degrees: {points:,} points")
    print(f"{OUTLINE_FILE.name}: {OUTLINE_FILE.stat().st_size / 1024:,.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
