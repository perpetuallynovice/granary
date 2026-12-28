"""Look up a place name's coordinates with geopy's Nominatim (OpenStreetMap).

Only this module and `finance/web.py` reach the internet. This one runs only when
a callback calls it after a button press, never at import and never in the
background. Only the place name the user typed is sent (or an airport's code and
the word "airport"): no amounts, descriptions, or other financial data. The
coordinates are stored by `finance/places.py` so each place is looked up once.

A "geocoder" is an object that turns a name into coordinates. Tests pass a
fake one so that no test touches the network.
"""

from dataclasses import dataclass
from typing import Any

from geopy.exc import GeocoderServiceError
from geopy.geocoders import Nominatim

from finance import web

# Nominatim requires a client name. It is the app's name, never an email.
USER_AGENT = web.USER_AGENT
MAX_MATCHES = 5
RESULT_LANGUAGE = "en"

# Nominatim marks airports with this result class.
AIRPORT_RESULT_CLASS = "aeroway"


class LookupUnavailable(RuntimeError):  # noqa: N818 (reads better without Error)
    """The lookup service could not be reached or did not answer in time."""


@dataclass(frozen=True)
class PlaceMatch:
    """One possible match for a typed place name.

    Attributes:
        name: The full display name the service gave, for choosing between matches.
        latitude: Degrees north (negative is south).
        longitude: Degrees east (negative is west).
    """

    name: str
    latitude: float
    longitude: float


def _geocode(geocoder: Any, query: str, **options: Any) -> list[Any]:
    """Ask a geocoder for matches, turning service errors into our own error.

    Args:
        geocoder: An object with a `geocode` method, or None to create a
            Nominatim geocoder here (not at import, so loading the app never
            touches the network).
        query: The exact text to send.
        **options: Extra settings for `geocode`.

    Returns:
        The raw matches (an empty list when nothing matched).

    Raises:
        LookupUnavailable: If the service cannot be reached.
    """
    if geocoder is None:
        geocoder = Nominatim(user_agent=USER_AGENT)

    # GeocoderServiceError is the parent of timeouts and unavailability.
    try:
        locations = geocoder.geocode(
            query,
            exactly_one=False,
            limit=MAX_MATCHES,
            language=RESULT_LANGUAGE,
            **options,
        )
    except GeocoderServiceError as error:
        raise LookupUnavailable(
            "The lookup is not available right now. "
            "You can still type the details by hand."
        ) from error

    # The service returns None when nothing matches.
    return list(locations) if locations else []


def search_places(name: str, geocoder: Any = None) -> list[PlaceMatch]:
    """Find up to five places matching a typed name.

    Args:
        name: The place name exactly as typed. It is the only thing sent.
        geocoder: An object with a `geocode` method. Tests pass a fake; when
            None, a Nominatim geocoder is created here (not at import).

    Returns:
        The matches, best first. An empty list means nothing matched.

    Raises:
        LookupUnavailable: If the service cannot be reached. Coordinates can
            still be typed by hand.
    """
    return [
        PlaceMatch(location.address, location.latitude, location.longitude)
        for location in _geocode(geocoder, name)
    ]


def _is_airport(location: Any) -> bool:
    """Say whether a Nominatim result is an airport.

    Nominatim tags each result with a `class`; airports are `aeroway`.

    Args:
        location: A geopy location.

    Returns:
        True when the result's class is `aeroway`.
    """
    raw = getattr(location, "raw", None) or {}
    return raw.get("class") == AIRPORT_RESULT_CLASS


def search_airport(code: str, geocoder: Any = None) -> list[PlaceMatch]:
    """Find the airport for a three-letter code, such as AKL.

    The word "airport" is added to the code, because the code alone returns
    unrelated places. Only the code and that word are sent. Results that are
    not airports are dropped.

    Args:
        code: The airport code as typed.
        geocoder: An object with a `geocode` method. Tests pass a fake.

    Returns:
        The airport matches, best first (possibly empty).

    Raises:
        LookupUnavailable: If the service cannot be reached. The airport's
            name and coordinates can still be typed by hand.
    """
    query = code.strip().upper() + " airport"
    return [
        PlaceMatch(location.address, location.latitude, location.longitude)
        for location in _geocode(geocoder, query)
        if _is_airport(location)
    ]
