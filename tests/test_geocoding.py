"""Tests for `finance/geocoding.py` using a fake geocoder. No network is ever used."""

import importlib
import socket
from types import SimpleNamespace

import pytest
from geopy.exc import GeocoderTimedOut, GeocoderUnavailable

from finance import app_name, geocoding
from finance.geocoding import LookupUnavailable, PlaceMatch


class FakeGeocoder:
    """Stands in for geopy's Nominatim: records the call and returns canned results."""

    def __init__(self, results=None, error: Exception | None = None):
        """Store the canned results or the error to raise."""
        self.results = results
        self.error = error
        self.calls: list[tuple[tuple, dict]] = []

    def geocode(self, *args, **kwargs):
        """Record exactly what was sent, then return the results or raise."""
        self.calls.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return self.results


def make_location(address: str, latitude: float, longitude: float) -> SimpleNamespace:
    """Build an invented geopy-style result."""
    return SimpleNamespace(address=address, latitude=latitude, longitude=longitude)


def test_search_sends_only_the_typed_name_and_fixed_options():
    """Nothing but the name goes out, with the agreed options."""
    fake = FakeGeocoder(results=[])
    geocoding.search_places("Testville", geocoder=fake)
    assert fake.calls == [
        (("Testville",), {"exactly_one": False, "limit": 5, "language": "en"})
    ]


def test_several_matches_become_place_matches():
    """Each result keeps its display name and coordinates, in order."""
    fake = FakeGeocoder(
        results=[
            make_location("Testville, Testland", 1.5, 2.5),
            make_location("Testville, Otherland", -3.25, 4.75),
        ]
    )
    matches = geocoding.search_places("Testville", geocoder=fake)
    assert matches == [
        PlaceMatch("Testville, Testland", 1.5, 2.5),
        PlaceMatch("Testville, Otherland", -3.25, 4.75),
    ]


@pytest.mark.parametrize("empty_result", [None, []])
def test_no_match_gives_an_empty_list(empty_result):
    """Both None and an empty list mean 'nothing found'."""
    fake = FakeGeocoder(results=empty_result)
    assert geocoding.search_places("Nowhere", geocoder=fake) == []


@pytest.mark.parametrize(
    "error", [GeocoderTimedOut("slow"), GeocoderUnavailable("down")]
)
def test_service_trouble_becomes_lookup_unavailable(error):
    """Timeouts and outages become one plain error that never echoes the name."""
    fake = FakeGeocoder(error=error)
    with pytest.raises(LookupUnavailable) as caught:
        geocoding.search_places("Secretville", geocoder=fake)
    assert "Secretville" not in str(caught.value)
    assert str(caught.value)


def test_default_user_agent_names_the_app_and_holds_no_email(monkeypatch):
    """With no geocoder passed, Nominatim is built with the app's own name."""
    created: list[str] = []

    class RecordingNominatim(FakeGeocoder):
        def __init__(self, user_agent: str):
            super().__init__(results=[])
            created.append(user_agent)

    monkeypatch.setattr(geocoding, "Nominatim", RecordingNominatim)
    geocoding.search_places("Testville")
    assert created == [app_name.USER_AGENT]
    assert "@" not in created[0]


def test_importing_the_module_makes_no_request(monkeypatch):
    """Reloading the module with sockets blocked proves import touches no network."""

    def refuse(*args, **kwargs):
        raise AssertionError("network used at import")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    importlib.reload(geocoding)


# --- Airport lookup ---------------------------------------------------------


def make_airport_result(
    address: str, latitude: float, longitude: float, result_class: str
) -> SimpleNamespace:
    """Build an invented result that carries Nominatim's `class` tag."""
    return SimpleNamespace(
        address=address,
        latitude=latitude,
        longitude=longitude,
        raw={"class": result_class},
    )


def test_airport_search_sends_the_code_and_the_word_airport_only():
    """The fake receives exactly "<CODE> airport" with the fixed options."""
    fake = FakeGeocoder(results=[])
    geocoding.search_airport("akl", geocoder=fake)
    assert fake.calls == [
        (("AKL airport",), {"exactly_one": False, "limit": 5, "language": "en"})
    ]


def test_airport_search_keeps_only_aeroway_results():
    """A road named like an airport is dropped; the airport is kept."""
    fake = FakeGeocoder(
        results=[
            make_airport_result("Testtown Airport Road", 1.0, 2.0, "highway"),
            make_airport_result("Testtown Airport", 3.5, 4.5, "aeroway"),
        ]
    )
    matches = geocoding.search_airport("TTT", geocoder=fake)
    # Compare plain tuples: an earlier test reloads the module, which makes
    # its classes new objects that no longer equal the ones imported at the top.
    assert [(m.name, m.latitude, m.longitude) for m in matches] == [
        ("Testtown Airport", 3.5, 4.5)
    ]


def test_airport_search_with_no_match_gives_an_empty_list():
    """Nothing found (None) is an empty list, not an error."""
    assert geocoding.search_airport("ZZZ", geocoder=FakeGeocoder(results=None)) == []


def test_airport_search_unavailable_raises_lookup_unavailable():
    """A timeout becomes the plain error, with no code echoed back."""
    fake = FakeGeocoder(error=GeocoderTimedOut("slow"))
    with pytest.raises(geocoding.LookupUnavailable) as caught:
        geocoding.search_airport("QQQ", geocoder=fake)
    assert "QQQ" not in str(caught.value)
