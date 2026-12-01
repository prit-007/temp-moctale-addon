"""Moctale public API client for Stremio add-ons.

All public endpoints are unauthenticated. The site sits behind Cloudflare, so
requests are made with ``httpcloak`` (a requests-compatible client matching the
browser TLS/HTTP2 fingerprint). No credentials, cookies or config files are
needed.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterator

import httpcloak

BASE_URL: str = "https://www.moctale.in"
TIMEOUT: int = 30
USER_AGENT: str = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
HEADERS: dict[str, str] = {
    "User-Agent": USER_AGENT,
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": f"{BASE_URL}/",
    "Origin": BASE_URL,
    "X-Requested-With": "XMLHttpRequest",
}

DETAIL_PATH: str = "/content/{slug}"
IMDB_ID_RE = re.compile(r"\btt\d{7,10}\b")
VERDICT_LABELS: dict[str, str] = {
    "PERFECT": "Perfection",
    "POSITIVE": "Go For It",
    "NEUTRAL": "Timepass",
    "NEGATIVE": "Skip",
}
VERDICT_PRIORITY: tuple[str, ...] = ("PERFECT", "POSITIVE", "NEUTRAL", "NEGATIVE")


class MoctaleError(RuntimeError):
    """Raised when a Moctale request fails."""


class AuthenticationRequiredError(MoctaleError):
    """Raised for endpoints that require a logged-in Moctale account."""


@dataclass(frozen=True)
class CatalogItem:
    """A single title as shown in a catalog row or search result."""

    title: str
    year: int | None
    kind: str
    poster_url: str | None
    detail_url: str
    slug: str
    caption: str | None = None

    def to_stremio(self) -> dict[str, Any]:
        """Return a Stremio ``meta_preview`` shaped dictionary."""
        return {
            "id": self.slug,
            "type": self.kind,
            "name": self.title,
            "poster": self.poster_url,
            "year": self.year,
            "releaseInfo": self.year,
            "description": self.caption,
        }


@dataclass(frozen=True)
class CatalogRow:
    """A homepage/explore row containing a list of titles."""

    name: str
    description: str | None
    icon: str | None
    items: tuple[CatalogItem, ...]


@dataclass(frozen=True)
class ReviewSnippet:
    """A top community review and its author."""

    author: str
    text: str
    verdict: str | None = None
    verdict_label: str | None = None
    created_at: str | None = None
    like_count: int | None = None
    comment_count: int | None = None
    review_id: str | None = None


@dataclass(frozen=True)
class MeterData:
    """Moctale Meter score, verdict and vote breakdown."""

    score: int
    vote_count: int
    verdict: str | None
    verdict_label: str | None
    counts: dict[str, int]
    percentages: dict[str, float]


@dataclass(frozen=True)
class GenreShare:
    """A genre's share of a title's vibe, including Moctale's colour."""

    name: str
    color: str | None = None
    percentage: float = 0


@dataclass
class ContentDetail:
    """Normalized detail-page data for a movie or show."""

    title: str
    slug: str
    detail_url: str
    year: int | None
    kind: str
    poster_url: str | None
    banner_url: str | None
    synopsis: str | None
    cast: tuple[str, ...]
    genres: tuple[str, ...]
    imdb_id: str | None
    meter: MeterData
    genre_shares: tuple[GenreShare, ...] = field(default_factory=tuple)
    categories: tuple[str, ...] = field(default_factory=tuple)
    reviews: tuple[ReviewSnippet, ...] = field(default_factory=tuple)
    raw: dict[str, Any] = field(default_factory=dict)
    is_released: bool = True
    interest_count: int = 0
    release_date: str | None = None

    def to_stremio(self) -> dict[str, Any]:
        """Return a Stremio ``meta`` shaped dictionary."""
        meta = {
            "id": self.slug,
            "type": self.kind,
            "name": self.title,
            "poster": self.poster_url,
            "background": self.banner_url,
            "year": self.year,
            "releaseInfo": self.year,
            "description": self.synopsis,
            "cast": list(self.cast),
            "genres": list(self.genres),
            "imdb_id": self.imdb_id,
        }
        if self.is_released:
            meta["imdbRating"] = f"{self.meter.score / 10:.1f}"
        if self.release_date:
            meta["released"] = f"{self.release_date}T00:00:00.000Z"
        return meta


@dataclass(frozen=True)
class SearchPage:
    """One page of search results with Moctale's pagination metadata."""

    items: tuple[CatalogItem, ...]
    count: int
    total_pages: int
    current_page: int
    next_page: int | None
    previous_page: int | None

    @property
    def has_next(self) -> bool:
        """Whether another search page is available."""
        return self.next_page is not None


def _new_session() -> httpcloak.Session:
    session = httpcloak.Session()
    session.headers.update(HEADERS)
    return session


def _endpoint(path: str, params: dict[str, Any] | None = None) -> str:
    url = f"{BASE_URL}{path}"
    if params:
        from urllib.parse import urlencode

        return f"{url}?{urlencode(params)}"
    return url


def _request(
    session: httpcloak.Session,
    path: str,
    params: dict[str, Any] | None = None,
) -> Any:
    url = _endpoint(path, params)
    response = session.get(url, timeout=TIMEOUT)
    if response.status_code == 403:
        session.get(f"{BASE_URL}/", timeout=TIMEOUT)
        response = session.get(url, timeout=TIMEOUT)
    if response.status_code in (401, 403):
        raise AuthenticationRequiredError(f"{url} returned {response.status_code}")
    if not 200 <= response.status_code < 300:
        raise MoctaleError(f"{url} returned {response.status_code}: {response.text[:200]}")
    try:
        return response.json()
    except ValueError as exc:
        raise MoctaleError(f"{url} did not return JSON") from exc


def _kind(raw: dict[str, Any]) -> str:
    return "series" if raw.get("is_show") else "movie"


def _detail_url(slug: str) -> str:
    return f"{BASE_URL}{DETAIL_PATH.format(slug=slug)}"


def _normalize_item(raw: dict[str, Any]) -> CatalogItem:
    slug = str(raw.get("slug") or "")
    return CatalogItem(
        title=str(raw.get("name") or ""),
        year=raw.get("year"),
        kind=_kind(raw),
        poster_url=raw.get("image"),
        detail_url=_detail_url(slug),
        slug=slug,
        caption=raw.get("caption"),
    )


def _extract_imdb_id(raw: dict[str, Any]) -> str | None:
    for key in ("imdb_id", "imdbId", "imdb", "external_imdb_id"):
        value = raw.get(key)
        if isinstance(value, str) and IMDB_ID_RE.fullmatch(value):
            return value
    match = IMDB_ID_RE.search(json.dumps(raw))
    return match.group(0) if match else None


def _meter(raw: dict[str, Any]) -> MeterData:
    counts = {
        "PERFECT": int(raw.get("count_perfect_review") or 0),
        "POSITIVE": int(raw.get("count_positive_review") or 0),
        "NEUTRAL": int(raw.get("count_neutral_review") or 0),
        "NEGATIVE": int(raw.get("count_negative_review") or 0),
    }
    vote_count = int(raw.get("count_total_review") or sum(counts.values()))
    percentages = {
        "PERFECT": float(raw.get("percent_perfect_review") or 0),
        "POSITIVE": float(raw.get("percent_positive_review") or 0),
        "NEUTRAL": float(raw.get("percent_neutral_review") or 0),
        "NEGATIVE": float(raw.get("percent_negative_review") or 0),
    }
    if vote_count > 0:
        weighted = (
            counts["PERFECT"] + counts["POSITIVE"] + 0.5 * counts["NEUTRAL"]
        ) / vote_count * 100
        score = int(math.floor(weighted + 0.5))
    else:
        score = 0
    verdict = None
    if vote_count > 0:
        verdict = max(VERDICT_PRIORITY, key=lambda key: (counts[key], -VERDICT_PRIORITY.index(key)))
    return MeterData(
        score=score,
        vote_count=vote_count,
        verdict=verdict,
        verdict_label=VERDICT_LABELS.get(verdict) if verdict else None,
        counts=counts,
        percentages=percentages,
    )


def _release_fields(raw: dict[str, Any]) -> tuple[bool, int, str | None]:
    event = next(
        (entry for entry in raw.get("event_list") or [] if isinstance(entry, dict)),
        {},
    )
    interest = int(event.get("event_interested_count") or 0)
    start_date = event.get("start_date") or raw.get("release_date")
    return bool(raw.get("is_released", True)), interest, str(start_date) if start_date else None


def _normalize_review(raw: dict[str, Any]) -> ReviewSnippet:
    user = raw.get("user") or {}
    if isinstance(user, dict):
        author = user.get("username") or " ".join(
            str(user.get(part) or "") for part in ("first_name", "last_name")
        ).strip()
    else:
        author = str(user)
    verdict = raw.get("verdict")
    return ReviewSnippet(
        author=str(author or "anonymous"),
        text=str(raw.get("text") or ""),
        verdict=verdict,
        verdict_label=VERDICT_LABELS.get(verdict) if verdict else None,
        created_at=raw.get("created_at"),
        like_count=raw.get("like_count"),
        comment_count=raw.get("comment_count"),
        review_id=raw.get("id"),
    )


def fetch_homepage_catalog(session: httpcloak.Session | None = None) -> list[CatalogRow]:
    """Fetch the homepage catalog rows from ``/api/explore``."""
    owner = session is not None
    session = session or _new_session()
    try:
        payload = _request(session, "/api/explore")
        if not isinstance(payload, list):
            raise MoctaleError("Unexpected /api/explore response shape")
        return [
            CatalogRow(
                name=str(row.get("name") or ""),
                description=row.get("description"),
                icon=row.get("icon"),
                items=tuple(_normalize_item(item) for item in row.get("content_list", [])),
            )
            for row in payload
        ]
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def fetch_featured_content(session: httpcloak.Session | None = None) -> list[CatalogRow]:
    """Fetch the homepage rows from the equivalent ``/api/explore/featured-content`` endpoint."""
    owner = session is not None
    session = session or _new_session()
    try:
        payload = _request(session, "/api/explore/featured-content")
        if not isinstance(payload, list):
            raise MoctaleError("Unexpected /api/explore/featured-content response shape")
        return [
            CatalogRow(
                name=str(row.get("name") or ""),
                description=row.get("description"),
                icon=row.get("icon"),
                items=tuple(_normalize_item(item) for item in row.get("content_list", [])),
            )
            for row in payload
        ]
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def fetch_search_page(
    query: str,
    page: int = 1,
    session: httpcloak.Session | None = None,
) -> SearchPage:
    """Fetch one page of ``/api/search`` results for ``query``."""
    owner = session is not None
    session = session or _new_session()
    try:
        payload = _request(session, "/api/search", {"q": query, "page": page})
        if not isinstance(payload, dict):
            raise MoctaleError("Unexpected /api/search response shape")
        return SearchPage(
            items=tuple(_normalize_item(item) for item in payload.get("data", [])),
            count=int(payload.get("count") or 0),
            total_pages=int(payload.get("total_pages") or 0),
            current_page=int(payload.get("current_page") or page),
            next_page=payload.get("next_page"),
            previous_page=payload.get("previous_page"),
        )
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def iter_search_pages(
    query: str,
    max_pages: int | None = None,
    session: httpcloak.Session | None = None,
) -> Iterator[SearchPage]:
    """Yield all search pages, following Moctale's ``next_page`` field."""
    owner = session is not None
    session = session or _new_session()
    try:
        page_number = 1
        while True:
            page = fetch_search_page(query, page_number, session)
            yield page
            if max_pages is not None and page_number >= max_pages:
                return
            if not page.has_next:
                return
            page_number = int(page.next_page or 0) + 0
            if page_number <= 0:
                return
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def fetch_content_detail(
    slug: str,
    session: httpcloak.Session | None = None,
) -> ContentDetail:
    """Fetch full movie/show data from ``/api/library/content/{slug}``."""
    owner = session is not None
    session = session or _new_session()
    try:
        payload = _request(session, f"/api/library/content/{slug}")
        if not isinstance(payload, dict):
            raise MoctaleError("Unexpected content detail response shape")
        is_released, interest_count, release_date = _release_fields(payload)
        return ContentDetail(
            title=str(payload.get("name") or ""),
            slug=str(payload.get("slug") or slug),
            detail_url=_detail_url(str(payload.get("slug") or slug)),
            year=payload.get("year"),
            kind=_kind(payload),
            poster_url=payload.get("image"),
            banner_url=payload.get("banner"),
            synopsis=payload.get("description"),
            cast=tuple(
                str(person.get("name") or "")
                for person in payload.get("actor_list", [])
                if isinstance(person, dict) and person.get("name")
            ),
            genres=tuple(
                str(genre.get("name") or "")
                for genre in payload.get("genre_list", [])
                if isinstance(genre, dict) and genre.get("name")
            ),
            genre_shares=tuple(
                GenreShare(
                    name=str(genre.get("name") or ""),
                    color=str(genre["color"]) if genre.get("color") else None,
                    percentage=float(genre.get("percentage") or 0),
                )
                for genre in payload.get("genre_list", [])
                if isinstance(genre, dict) and genre.get("name")
            ),
            categories=tuple(
                str(category.get("name") or "")
                for category in payload.get("category_list", [])
                if isinstance(category, dict) and category.get("name")
            ),
            imdb_id=_extract_imdb_id(payload),
            meter=_meter(payload),
            reviews=tuple(_normalize_review(review) for review in payload.get("review_list", [])),
            raw=payload,
            is_released=is_released,
            interest_count=interest_count,
            release_date=release_date,
        )
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def fetch_schema_rating(
    slug: str,
    session: httpcloak.Session | None = None,
) -> dict[str, int] | None:
    """Read the JSON-LD ``AggregateRating`` from a content page as score verification."""
    owner = session is not None
    session = session or _new_session()
    try:
        url = _detail_url(slug)
        response = session.get(url, timeout=TIMEOUT)
        if response.status_code != 200:
            return None
        match = re.search(
            r'"aggregateRating"\s*:\s*\{[^}]*"ratingValue"\s*:\s*(\d+)[^}]*"ratingCount"\s*:\s*(\d+)',
            response.text,
        )
        if not match:
            return None
        return {"ratingValue": int(match.group(1)), "ratingCount": int(match.group(2))}
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def fetch_reviews_summary(
    slug: str,
    session: httpcloak.Session | None = None,
) -> dict[str, Any]:
    """Fetch ``/api/activity/content/{slug}/reviews-summary`` (requires login)."""
    owner = session is not None
    session = session or _new_session()
    try:
        payload = _request(session, f"/api/activity/content/{slug}/reviews-summary")
        if not isinstance(payload, dict):
            raise MoctaleError("Unexpected reviews-summary response shape")
        return payload
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def search(
    query: str,
    max_pages: int | None = None,
    enrich: bool = False,
    session: httpcloak.Session | None = None,
) -> list[CatalogItem | ContentDetail]:
    """Search all pages; optionally enrich each hit with full detail data."""
    owner = session is not None
    session = session or _new_session()
    results: list[CatalogItem | ContentDetail] = []
    try:
        for page in iter_search_pages(query, max_pages, session):
            for item in page.items:
                results.append(fetch_content_detail(item.slug, session) if enrich else item)
        return results
    finally:
        if not owner and hasattr(session, "close"):
            session.close()


def main() -> None:
    """Print catalog, detail and search data from the live site."""
    session = _new_session()
    try:
        rows = fetch_homepage_catalog(session)
        print(f"Homepage rows: {len(rows)}")
        for row in rows:
            print(f"  {row.name}: {len(row.items)} items")
            for item in row.items[:2]:
                print(f"    - {item.title} ({item.year}, {item.kind}) {item.detail_url}")

        detail = fetch_content_detail("godzilla-minus-zero-2026", session)
        print("\nDetail:", detail.title, detail.detail_url)
        print("  year/kind:", detail.year, detail.kind)
        print("  genres:", ", ".join(detail.genres))
        print("  cast:", ", ".join(detail.cast))
        print("  imdb id:", detail.imdb_id)
        print("  meter:", detail.meter.score, detail.meter.verdict_label, detail.meter.vote_count)
        print("  schema rating:", fetch_schema_rating(detail.slug, session))
        for review in detail.reviews[:3]:
            print(f"  review: {review.author} [{review.verdict_label}] {review.text[:80]!r}")

        pages = list(iter_search_pages("godzilla", max_pages=2, session=session))
        print("\nSearch pages:", len(pages), "total results:", pages[0].count if pages else 0)
        for page in pages:
            print(f"  page {page.current_page}/{page.total_pages}: {len(page.items)} items")
            for item in page.items[:3]:
                print(f"    - {item.title} ({item.year}, {item.kind}) {item.detail_url}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
