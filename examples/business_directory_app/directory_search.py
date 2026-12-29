"""Small, user-triggered OpenStreetMap business search using Scrapling."""

from __future__ import annotations

from typing import Any

from curl_cffi.requests.exceptions import RequestException
from scrapling.fetchers import Fetcher

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "ScraplingBusinessFinder/1.0 (public business contact lookup)"

CATEGORIES = {
    "Restaurants": {"amenity": ("restaurant", "cafe", "fast_food")},
    "Pharmacies": {"amenity": ("pharmacy",)},
    "Electrical stores": {"shop": ("electronics", "electrical")},
}


def _request_json(url: str, *, params: dict[str, str] | None = None,
                  data: dict[str, str] | None = None) -> Any:
    headers = {"User-Agent": USER_AGENT}
    try:
        if data is None:
            response = Fetcher.get(url, params=params, headers=headers, timeout=30)
        else:
            response = Fetcher.post(url, data=data, headers=headers, timeout=60)
    except RequestException as error:
        raise RuntimeError(f"Unable to reach data provider {url}: {error}") from error

    if response.status >= 400:
        raise RuntimeError(f"Data provider returned HTTP {response.status} for {url}.")
    try:
        return response.json()
    except (ValueError, TypeError) as error:
        raise RuntimeError(f"Data provider returned invalid JSON for {url}.") from error


def build_overpass_query(place: dict[str, Any], categories: list[str]) -> str:
    """Build a bounded Overpass query for the selected OSM tags."""
    if not categories:
        raise ValueError("Select at least one business category.")

    tag_filters: list[str] = []
    for category in categories:
        if category not in CATEGORIES:
            raise ValueError(f"Unsupported business category: {category}")
        for key, values in CATEGORIES[category].items():
            tag_filters.append(f'["{key}"~"^({"|".join(values)})$"]')

    osm_type = place.get("osm_type")
    osm_id = place.get("osm_id")
    area_declaration = ""
    if osm_type == "relation" and osm_id is not None:
        area_id = 3_600_000_000 + int(osm_id)
        area_declaration = f"area({area_id})->.searchArea;\n"
        scope = "area.searchArea"
    elif osm_type == "way" and osm_id is not None:
        area_id = 2_400_000_000 + int(osm_id)
        area_declaration = f"area({area_id})->.searchArea;\n"
        scope = "area.searchArea"
    else:
        # Nominatim's bounding box is [south, north, west, east].
        bounds = place.get("boundingbox")
        if not bounds or len(bounds) != 4:
            raise ValueError("The location lookup did not provide a usable city boundary.")
        south, north, west, east = (float(value) for value in bounds)
        scope = f"{south},{west},{north},{east}"

    selectors = "\n".join(
        f'  {osm_element}{tag_filter}({scope});'
        for tag_filter in tag_filters
        for osm_element in ("node", "way", "relation")
    )
    return (
        f"[out:json][timeout:45];\n{area_declaration}(\n"
        f"{selectors}\n);\nout center tags;"
    )


def _business_record(element: dict[str, Any], category: str) -> dict[str, str]:
    tags = element.get("tags", {})
    center = element.get("center", {})
    latitude = element.get("lat", center.get("lat", ""))
    longitude = element.get("lon", center.get("lon", ""))

    address = ", ".join(
        value for value in (
            tags.get("addr:street"),
            tags.get("addr:suburb"),
            tags.get("addr:city"),
            tags.get("addr:state"),
            tags.get("addr:postcode"),
        ) if value
    )
    osm_type = element.get("type", "")
    osm_id = element.get("id", "")
    phone = (
        tags.get("contact:phone")
        or tags.get("contact:phone:mobile")
        or tags.get("phone")
        or tags.get("phone:mobile")
        or tags.get("mobile", "")
    )
    email = tags.get("contact:email") or tags.get("email", "")
    return {
        "name": tags.get("name", ""),
        "category": category,
        "phone": phone,
        "phone_source": "OpenStreetMap" if phone else "",
        "email": email,
        "email_source": "OpenStreetMap" if email else "",
        "website": tags.get("contact:website") or tags.get("website", ""),
        "address": address,
        "latitude": str(latitude),
        "longitude": str(longitude),
        "osm_url": f"https://www.openstreetmap.org/{osm_type}/{osm_id}",
    }


def search_businesses(city: str, state: str, country: str,
                      categories: list[str]) -> tuple[str, list[dict[str, str]]]:
    if not all(value.strip() for value in (city, state, country)):
        raise ValueError("Enter a city, state, and country.")
    if not categories:
        raise ValueError("Select at least one business category.")
    if any(category not in CATEGORIES for category in categories):
        raise ValueError("Select only the listed business categories.")

    query = f"{city.strip()}, {state.strip()}, {country.strip()}"
    geocoded = _request_json(
        NOMINATIM_URL,
        params={"q": query, "format": "jsonv2", "addressdetails": "1", "limit": "1"},
    )
    if not isinstance(geocoded, list) or not geocoded:
        raise ValueError(f"OpenStreetMap could not find the location: {query}")

    place = geocoded[0]
    overpass_query = build_overpass_query(place, categories)
    result = _request_json(OVERPASS_URL, data={"data": overpass_query})
    if not isinstance(result, dict) or not isinstance(result.get("elements"), list):
        raise RuntimeError("OpenStreetMap returned an unexpected business-search response.")

    records: list[dict[str, str]] = []
    seen: set[tuple[str, Any]] = set()
    for element in result["elements"]:
        identity = (element.get("type", ""), element.get("id"))
        if identity in seen:
            continue
        seen.add(identity)
        tags = element.get("tags", {})
        for category in categories:
            if any(
                tags.get(key) in values
                for key, values in CATEGORIES[category].items()
            ):
                records.append(_business_record(element, category))
                break

    return query, records
