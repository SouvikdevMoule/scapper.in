"""Polite, bounded contact extraction from business websites listed in OSM."""

from __future__ import annotations

import concurrent.futures
import ipaddress
import re
import socket
import time
from functools import lru_cache
from html import unescape
from html.parser import HTMLParser
from typing import Any, Callable, Protocol
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from curl_cffi.requests.exceptions import RequestException
from scrapling.fetchers import FetcherSession

USER_AGENT = "ScraplingBusinessFinder/1.0 (public business contact lookup)"
MAX_CONCURRENT_SITES = 4
MIN_SITE_DELAY_SECONDS = 1.0
PHONE_PATTERN = re.compile(r"(?<![\w])\+?\d(?:[\d\s().-]{5,}\d)(?!\w)")
EMAIL_PATTERN = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
CONTACT_WORDS = ("contact", "about", "reach", "support", "impressum")
SOCIAL_HOSTS = (
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "youtube.com",
)


class _WebsiteSession(Protocol):
    def get(self, url: str) -> Any: ...


class _PageContent(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[str] = []
        self._hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._hidden_depth += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(unescape(href.strip()))

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._hidden_depth:
            self._hidden_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden_depth:
            self.text.append(data)


def extract_contact_details(html: str) -> dict[str, str]:
    """Extract published email and phone values from a page's visible text and links."""
    parser = _PageContent()
    parser.feed(html)
    parser.close()

    emails: list[str] = []
    linked_phones: list[str] = []
    for href in parser.links:
        decoded = unquote(href)
        if decoded.lower().startswith("mailto:"):
            email_target = decoded[7:].split("?", 1)[0]
            emails.extend(EMAIL_PATTERN.findall(email_target))
        elif decoded.lower().startswith("tel:"):
            linked_phones.append(decoded[4:].split("?", 1)[0])

    text = " ".join(parser.text)
    if not linked_phones:
        linked_phones = PHONE_PATTERN.findall(text)

    phones: list[str] = []
    for candidate in linked_phones:
        normalized = re.sub(r"\s+", " ", candidate).strip(" .,-")
        digit_count = sum(character.isdigit() for character in normalized)
        if 7 <= digit_count <= 15 and normalized not in phones:
            phones.append(normalized)
        if len(phones) == 3:
            break

    for email in EMAIL_PATTERN.findall(text):
        if email.lower() not in {value.lower() for value in emails}:
            emails.append(email)
        if len(emails) == 3:
            break

    return {"phone": ", ".join(phones), "email": ", ".join(emails[:3])}


def _normalized_origin(website: str) -> str | None:
    value = website.strip().split(";", 1)[0].strip()
    if not value:
        return None
    if "://" not in value:
        value = f"https://{value}"

    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").rstrip(".").lower()
        port = parsed.port
    except ValueError:
        return None

    if parsed.scheme.lower() not in {"http", "https"} or not hostname:
        return None
    if parsed.username or parsed.password:
        return None
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal", ".test")):
        return None
    if any(hostname == domain or hostname.endswith(f".{domain}") for domain in SOCIAL_HOSTS):
        return None

    netloc = hostname
    if ":" in hostname:
        netloc = f"[{hostname}]"
    if port is not None and not (
        parsed.scheme.lower() == "http" and port == 80
        or parsed.scheme.lower() == "https" and port == 443
    ):
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, "/", "", ""))


def _site_key(origin: str) -> str:
    hostname = (urlsplit(origin).hostname or "").lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]
    port = urlsplit(origin).port
    return f"{hostname}:{port}" if port is not None else hostname


def _is_public_host(hostname: str) -> bool:
    try:
        return ipaddress.ip_address(hostname).is_global
    except ValueError:
        try:
            addresses = {
                ipaddress.ip_address(result[4][0].split("%", 1)[0])
                for result in socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
            }
        except OSError:
            return False
        return bool(addresses) and all(address.is_global for address in addresses)


def _same_site(first_url: str, second_url: str) -> bool:
    try:
        first = urlsplit(first_url)
        second = urlsplit(second_url)
        first_host = (first.hostname or "").lower().removeprefix("www.")
        second_host = (second.hostname or "").lower().removeprefix("www.")
        default_ports = {"http": 80, "https": 443}
        first_port = first.port or default_ports.get(first.scheme.lower())
        second_port = second.port or default_ports.get(second.scheme.lower())
    except ValueError:
        return False
    return bool(first_host) and first_host == second_host and first_port == second_port


def _fetch_page(session: _WebsiteSession, url: str, origin: str):
    try:
        response = session.get(url)
    except RequestException:
        return None

    if response.status != 200:
        return None
    final_url = getattr(response, "url", url)
    if not _same_site(origin, final_url):
        return None
    content_type = next(
        (value.lower() for key, value in response.headers.items() if key.lower() == "content-type"),
        "",
    )
    if content_type and "html" not in content_type:
        return None
    return response


def _contact_page_url(page_html: str, home_url: str, origin: str) -> str | None:
    parser = _PageContent()
    parser.feed(page_html)
    parser.close()

    matches: list[tuple[int, str]] = []
    for href in parser.links:
        target = urljoin(home_url, href)
        if not _same_site(origin, target):
            continue
        parts = urlsplit(target)
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            continue
        label = f"{parts.path} {href}".lower()
        rank = next(
            (index for index, word in enumerate(CONTACT_WORDS) if word in label),
            None,
        )
        if rank is not None:
            matches.append((rank, target))
    return min(matches)[1] if matches else None


def _fetch_site_contacts(origin: str) -> tuple[str, str]:
    hostname = urlsplit(origin).hostname or ""
    if not _is_public_host(hostname):
        return "", ""

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
    }
    with FetcherSession(
        impersonate=None,
        stealthy_headers=False,
        headers=headers,
        timeout=15,
        retries=1,
        retry_delay=1,
        follow_redirects="safe",
    ) as session:
        robots_url = urljoin(origin, "/robots.txt")
        try:
            robots_response = session.get(robots_url)
        except RequestException:
            return "", ""

        if robots_response.status == 404:
            robots = None
            delay = MIN_SITE_DELAY_SECONDS
        elif robots_response.status == 200 and _same_site(
            origin, getattr(robots_response, "url", robots_url)
        ):
            robots = RobotFileParser(robots_url)
            robots.parse(robots_response.body.decode("utf-8", errors="replace").splitlines())
            delay = float(robots.crawl_delay(USER_AGENT) or MIN_SITE_DELAY_SECONDS)
            request_rate = robots.request_rate(USER_AGENT)
            if request_rate:
                delay = max(delay, request_rate.seconds / request_rate.requests)
            delay = max(MIN_SITE_DELAY_SECONDS, delay)
        else:
            return "", ""

        if robots is not None and not robots.can_fetch(USER_AGENT, origin):
            return "", ""

        time.sleep(delay)
        homepage = _fetch_page(session, origin, origin)
        if homepage is None:
            return "", ""

        homepage_html = homepage.body.decode(
            getattr(homepage, "encoding", None) or "utf-8",
            errors="replace",
        )
        contacts = extract_contact_details(homepage_html)
        if contacts["phone"] and contacts["email"]:
            return contacts["phone"], contacts["email"]

        contact_url = _contact_page_url(homepage_html, origin, origin)
        if not contact_url or (
            robots is not None and not robots.can_fetch(USER_AGENT, contact_url)
        ):
            return contacts["phone"], contacts["email"]

        time.sleep(delay)
        contact_page = _fetch_page(session, contact_url, origin)
        if contact_page is None:
            return contacts["phone"], contacts["email"]
        contact_html = contact_page.body.decode(
            getattr(contact_page, "encoding", None) or "utf-8",
            errors="replace",
        )
        contact_details = extract_contact_details(contact_html)
        return (
            contacts["phone"] or contact_details["phone"],
            contacts["email"] or contact_details["email"],
        )


@lru_cache(maxsize=2048)
def _cached_site_contacts(day_bucket: int, origin: str) -> tuple[str, str]:
    try:
        return _fetch_site_contacts(origin)
    except RequestException:
        return "", ""


def _get_site_contacts(origin: str) -> tuple[str, str]:
    return _cached_site_contacts(int(time.time() // 86_400), origin)


def enrich_missing_contacts(
    businesses: list[dict[str, str]],
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[list[dict[str, str]], dict[str, int]]:
    """Fill missing OSM phone/email fields from each unique listed website."""
    enriched = [dict(business) for business in businesses]
    sites: dict[str, str] = {}
    for business in enriched:
        if business.get("phone") and business.get("email"):
            continue
        origin = _normalized_origin(business.get("website", ""))
        if origin:
            sites.setdefault(_site_key(origin), origin)

    contacts_by_site: dict[str, tuple[str, str]] = {}
    total_sites = len(sites)
    if total_sites:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(MAX_CONCURRENT_SITES, total_sites)
        ) as executor:
            futures = {
                executor.submit(_get_site_contacts, origin): site_key
                for site_key, origin in sites.items()
            }
            for completed, future in enumerate(
                concurrent.futures.as_completed(futures), start=1
            ):
                contacts_by_site[futures[future]] = future.result()
                if progress_callback:
                    progress_callback(completed, total_sites)

    phones_added = 0
    emails_added = 0
    for business in enriched:
        origin = _normalized_origin(business.get("website", ""))
        if not origin:
            continue
        phone, email = contacts_by_site.get(_site_key(origin), ("", ""))
        if not business.get("phone") and phone:
            business["phone"] = phone
            business["phone_source"] = "Business website"
            phones_added += 1
        if not business.get("email") and email:
            business["email"] = email
            business["email_source"] = "Business website"
            emails_added += 1

    return enriched, {
        "websites_checked": total_sites,
        "phones_added": phones_added,
        "emails_added": emails_added,
    }
