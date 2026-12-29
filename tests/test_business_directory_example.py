from examples.business_directory_app import directory_search
from examples.business_directory_app import contact_enrichment


def test_build_overpass_query_uses_city_area_and_selected_categories():
    query = directory_search.build_overpass_query(
        {"osm_type": "relation", "osm_id": "123"},
        ["Pharmacies", "Electrical stores"],
    )

    assert "area(3600000123)->.searchArea;" in query
    assert 'node["amenity"~"^(pharmacy)$"](area.searchArea);' in query
    assert 'way["shop"~"^(electronics|electrical)$"](area.searchArea);' in query
    assert "restaurant" not in query


def test_build_overpass_query_uses_bounding_box_when_place_is_not_an_area():
    query = directory_search.build_overpass_query(
        {
            "osm_type": "node",
            "boundingbox": ["18.4", "18.6", "73.7", "73.9"],
        },
        ["Restaurants"],
    )

    assert 'node["amenity"~"^(restaurant|cafe|fast_food)$"](18.4,73.7,18.6,73.9);' in query


def test_search_businesses_returns_public_contact_tags(monkeypatch):
    replies = iter(
        [
            [{"osm_type": "relation", "osm_id": "123"}],
            {
                "elements": [
                    {
                        "type": "node",
                        "id": 456,
                        "lat": 18.5,
                        "lon": 73.8,
                        "tags": {
                            "name": "Example Pharmacy",
                            "amenity": "pharmacy",
                            "contact:phone": "+91 12345",
                            "email": "hello@example.org",
                        },
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(directory_search, "_request_json", lambda *args, **kwargs: next(replies))

    location, businesses = directory_search.search_businesses(
        "Pune", "Maharashtra", "India", ["Pharmacies"]
    )

    assert location == "Pune, Maharashtra, India"
    assert len(businesses) == 1
    assert businesses[0]["name"] == "Example Pharmacy"
    assert businesses[0]["phone"] == "+91 12345"
    assert businesses[0]["email"] == "hello@example.org"
    assert businesses[0]["phone_source"] == "OpenStreetMap"
    assert businesses[0]["email_source"] == "OpenStreetMap"


def test_extract_contact_details_uses_published_links_and_ignores_scripts():
    page = """
    <html><body>
      <a href="mailto:hello@example.org">Email us</a>
      <a href="tel:+91-98765-43210">Call us</a>
      <script>hidden@example.org 9999999999</script>
    </body></html>
    """

    contacts = contact_enrichment.extract_contact_details(page)

    assert contacts == {"phone": "+91-98765-43210", "email": "hello@example.org"}


def test_enrichment_checks_each_domain_once_and_preserves_existing_contacts(monkeypatch):
    visited_sites = []

    def fake_site_contacts(origin):
        visited_sites.append(origin)
        return "+91 11111 22222", "contact@example.org"

    monkeypatch.setattr(contact_enrichment, "_get_site_contacts", fake_site_contacts)
    businesses = [
        {
            "name": "First branch",
            "phone": "",
            "email": "",
            "website": "https://shop.example/first",
        },
        {
            "name": "Second branch",
            "phone": "+91 33333 44444",
            "email": "",
            "website": "http://www.shop.example/second",
        },
    ]

    enriched, summary = contact_enrichment.enrich_missing_contacts(businesses)

    assert visited_sites == ["https://shop.example/"]
    assert enriched[0]["phone_source"] == "Business website"
    assert enriched[0]["email"] == "contact@example.org"
    assert enriched[1]["phone"] == "+91 33333 44444"
    assert enriched[1]["email_source"] == "Business website"
    assert summary == {"websites_checked": 1, "phones_added": 1, "emails_added": 2}


def test_website_enrichment_checks_robots_and_same_site_contact_page(monkeypatch):
    class FakeResponse:
        def __init__(self, url, body, content_type):
            self.status = 200
            self.url = url
            self.body = body.encode()
            self.encoding = "utf-8"
            self.headers = {"content-type": content_type}

    class FakeSession:
        def __init__(self):
            self.urls = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url):
            self.urls.append(url)
            if url.endswith("/robots.txt"):
                return FakeResponse(
                    url,
                    "User-agent: *\nAllow: /\nCrawl-delay: 3",
                    "text/plain",
                )
            if url.endswith("/contact"):
                return FakeResponse(
                    url,
                    '<a href="mailto:hello@shop.example">Email</a>'
                    '<a href="tel:+91-98765-43210">Call</a>',
                    "text/html",
                )
            return FakeResponse(url, '<a href="/contact">Contact</a>', "text/html")

    session = FakeSession()
    monkeypatch.setattr(
        contact_enrichment,
        "FetcherSession",
        lambda **kwargs: session,
    )
    monkeypatch.setattr(contact_enrichment, "_is_public_host", lambda hostname: True)
    delays = []
    monkeypatch.setattr(contact_enrichment.time, "sleep", delays.append)

    contacts = contact_enrichment._fetch_site_contacts("https://shop.example/")

    assert contacts == ("+91-98765-43210", "hello@shop.example")
    assert session.urls == [
        "https://shop.example/robots.txt",
        "https://shop.example/",
        "https://shop.example/contact",
    ]
    assert delays == [3.0, 3.0]


def test_website_enrichment_skips_sites_that_disallow_crawling(monkeypatch):
    class FakeResponse:
        status = 200
        url = "https://shop.example/robots.txt"
        body = b"User-agent: *\nDisallow: /"
        headers = {"content-type": "text/plain"}

    class FakeSession:
        def __init__(self):
            self.urls = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url):
            self.urls.append(url)
            return FakeResponse()

    session = FakeSession()
    monkeypatch.setattr(
        contact_enrichment,
        "FetcherSession",
        lambda **kwargs: session,
    )
    monkeypatch.setattr(contact_enrichment, "_is_public_host", lambda hostname: True)

    contacts = contact_enrichment._fetch_site_contacts("https://shop.example/")

    assert contacts == ("", "")
    assert session.urls == ["https://shop.example/robots.txt"]
