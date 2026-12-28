"""Test that no figure depends on what a person's id is made of.

An id that was stored once stays, whatever shape the app gives to new ones. This test
builds the sample household twice, the second time with ids of another shape, and
compares every figure. It is in a file of its own so that it can run beside the slow
comparison in `test_sample_answers.py`.
"""

import json
import re
from pathlib import Path

import pytest
import whole_answers

# Their order as text is the other way round: `a20` comes before `x7`. The longer id
# belongs to the second person, because the odd cent of a shared flight goes by the
# shorter id first.
OTHER_IDS = ("x7", "a20")


def _figures_of(folder: Path, ids: tuple[str, str]) -> dict[str, str]:
    """Build the household with these ids, and give its figures as text."""
    connection = whole_answers.build_household(folder / f"{ids[0]}.db", ids)
    try:
        figures = whole_answers.collect_figures(connection, ids)
    finally:
        connection.close()
    return {name: whole_answers.as_text(value) for name, value in figures.items()}


def _with_the_usual_ids(text: str) -> str:
    """Write `p1` for the first person and `p2` for the second, wherever they stand."""
    for other, old in zip(OTHER_IDS, whole_answers.IDS_IN_ANSWERS, strict=True):
        text = re.sub(rf"\b{other}\b", old, text)
    return text


def _without_order(value: object) -> object:
    """Sort every list inside an answer, so that only its content is compared."""
    if isinstance(value, dict):
        return {key: _without_order(one) for key, one in value.items()}
    if isinstance(value, list):
        return sorted((_without_order(one) for one in value), key=json.dumps)
    return value


def test_other_ids_give_the_same_figures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Check: the figures do not depend on the letters of an id.

    Only the order of the ids counts, because odd cents go by it. So these sort like the
    usual ones.

    Some lists are ordered by the owner's id, so an answer whose text
    differs is compared once more without the order of its lists.
    """
    whole_answers.fix_date_of_figures(monkeypatch)
    old = _figures_of(tmp_path, whole_answers.IDS_IN_ANSWERS)
    other = {
        _with_the_usual_ids(name): _with_the_usual_ids(text)
        for name, text in _figures_of(tmp_path, OTHER_IDS).items()
    }
    assert set(other) == set(old)
    reordered = [name for name in old if old[name] != other[name]]
    assert [
        name
        for name in reordered
        if _without_order(json.loads(old[name]))
        != _without_order(json.loads(other[name]))
    ] == []
    # The first two are lists ordered by the owner's id. The last two are kept by id,
    # and writing them down as text sorts the ids.
    assert sorted({name.split(":")[0] for name in reordered}) == [
        "accounts",
        "income by person",
        "statuses",
        "who paid",
    ]
