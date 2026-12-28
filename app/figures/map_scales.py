"""How big each bubble of the Map is: one small pure function.

It uses floats, but ONLY for drawing (pixels). A number a person reads is always made
from whole cents; nothing computed here flows back into a money figure.
"""

import math
from collections.abc import Sequence

import pandas as pd

from app import theme


def bubble_sizes(weekly_average_cents: Sequence[int | None]) -> list[float]:
    """Work out each bubble's diameter in pixels from its weekly average.

    The area of a bubble should grow with the amount, so the diameter grows
    with the square root: `MIN + (MAX - MIN) * sqrt(weekly / largest)`.
    A missing or non-positive weekly average gets the minimum size.

    Args:
        weekly_average_cents: Weekly averages in whole cents; None or a
            pandas missing value means "no days recorded".

    Returns:
        One diameter per bubble, between `theme.MAP_ACROSS_SMALLEST` and
        `theme.MAP_ACROSS_LARGEST`.
    """
    amounts = []
    for value in weekly_average_cents:
        if pd.isna(value) or int(value) <= 0:
            amounts.append(0)
        else:
            amounts.append(int(value))
    largest = max(amounts, default=0)

    smallest, largest_size = theme.MAP_ACROSS_SMALLEST, theme.MAP_ACROSS_LARGEST
    size_range = largest_size - smallest
    sizes = []
    for amount in amounts:
        if largest == 0 or amount == 0:
            sizes.append(float(smallest))
            continue
        share = math.sqrt(amount / largest)
        sizes.append(min(smallest + size_range * share, float(largest_size)))
    return sizes
