"""Tests for split_evenly and allocate_proportionally (invented amounts)."""

import pytest

from finance.splits import allocate_proportionally, split_evenly

TOTAL_RANGE = range(-300, 301)


@pytest.mark.parametrize(
    ("total", "parts", "expected"),
    [
        (10000, 3, [3334, 3333, 3333]),
        (-10, 3, [-4, -3, -3]),
        (1, 3, [1, 0, 0]),
        (0, 2, [0, 0]),
        (500, 1, [500]),
    ],
)
def test_split_evenly_examples(total: int, parts: int, expected: list[int]) -> None:
    """Check: split evenly examples."""
    assert split_evenly(total, parts) == expected


@pytest.mark.parametrize("parts", [0, -1])
def test_split_evenly_bad_parts(parts: int) -> None:
    """Check: split evenly bad parts."""
    with pytest.raises(ValueError):
        split_evenly(100, parts)


def test_allocate_examples() -> None:
    """Check: allocate examples."""
    assert allocate_proportionally(500, [1000, 2000, 3000]) == [83, 167, 250]
    assert allocate_proportionally(1, [1, 1]) == [1, 0]
    assert allocate_proportionally(100, [0, 1]) == [0, 100]
    assert allocate_proportionally(-500, [1000, 2000, 3000]) == [-83, -167, -250]


@pytest.mark.parametrize("weights", [[], [0, 0], [1, -1]])
def test_allocate_bad_weights(weights: list[int]) -> None:
    """Check: allocate bad weights."""
    with pytest.raises(ValueError):
        allocate_proportionally(100, weights)


def test_allocate_refuses_floats() -> None:
    """Check: allocate refuses floats."""
    with pytest.raises(TypeError):
        allocate_proportionally(1.5, [1, 1])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        allocate_proportionally(100, [1.5, 1])  # type: ignore[list-item]


def test_split_evenly_properties() -> None:
    """Check: split evenly properties."""
    for total in TOTAL_RANGE:
        for parts in range(1, 8):
            shares = split_evenly(total, parts)
            assert len(shares) == parts
            assert sum(shares) == total
            assert max(shares) - min(shares) <= 1
            for share in shares:
                assert share == 0 or (share < 0) == (total < 0)


def test_allocate_properties() -> None:
    """Check: allocate properties."""
    weight_lists = [[1, 2, 3], [7, 0, 5], [1, 1, 1, 1], [999, 1]]
    for weights in weight_lists:
        for total in TOTAL_RANGE:
            shares = allocate_proportionally(total, weights)
            assert sum(shares) == total
            for share in shares:
                assert share == 0 or (share < 0) == (total < 0)
