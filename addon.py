"""Stremio add-on exposing Moctale catalogs, metadata and review links."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import unicodedata
import uuid
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import Request as UrlRequest, urlopen

from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

import api_client as moctale
from cache_store import cached_or_refresh
from cache_store import PersistentCache, RateLimiter
from poster import badge_poster

CINEMETA = "https://v3-cinemeta.strem.io"
METAHUB_POSTER = "https://images.metahub.space/poster/small"
IMDB_SUGGEST = "https://v2.sg.media-imdb.com/suggestion"
SLUG_PREFIX = "moctale:"
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
ASSET_DIR = Path(__file__).with_name("assets")
LOGO_PNG = (ASSET_DIR / "logo.png").read_bytes()
BACKGROUND_PNG = (ASSET_DIR / "background.png").read_bytes()
USER_AGENT = "Mozilla/5.0 (compatible; MoctaleStremioAddon/1.0)"
FOUNDERS = {"bnftv", "pjexplained", "comicverse"}
VERDICT_SWATCHES = {
    "PERFECT": "🟪",
    "POSITIVE": "🟩",
    "NEUTRAL": "🟨",
    "NEGATIVE": "🟥",
}
COLOR_SWATCHES = (
    ((0, 0, 0), "⬛"),
    ((255, 255, 255), "⬜"),
    ((220, 30, 40), "🟥"),
    ((255, 140, 0), "🟧"),
    ((255, 215, 0), "🟨"),
    ((40, 180, 80), "🟩"),
    ((30, 100, 220), "🟦"),
    ((150, 70, 200), "🟪"),
    ((120, 75, 45), "🟫"),
)
VERDICTS = {
    "perfection": "PERFECT",
    "perfect": "PERFECT",
    "go for it": "POSITIVE",
    "positive": "POSITIVE",
    "timepass": "NEUTRAL",
    "neutral": "NEUTRAL",
    "skip": "NEGATIVE",
    "skip it": "NEGATIVE",
    "negative": "NEGATIVE",
}

cache = PersistentCache(default_ttl=7 * 24 * 3600)
short_cache = PersistentCache(default_ttl=3600)
moctale_limiter = RateLimiter(4, 6)
lookup_limiter = RateLimiter(8, 16)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("moctale.addon")

app = FastAPI(title="Moctale Stremio Add-on")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_logger(request: Request, call_next: Any) -> Any:
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    client = (
        request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else "-")
    )
    query = str(request.query_params)
    if len(query) > 300:
        query = f"{query[:300]}..."
    started = time.perf_counter()
    logger.info(
        "request.start id=%s method=%s path=%s query=%s client=%s",
        request_id,
        request.method,
        request.url.path,
        query or "-",
        client,
    )
    try:
        response = await call_next(request)
    except Exception:
        duration = (time.perf_counter() - started) * 1000
        logger.exception(
            "request.error id=%s method=%s path=%s duration_ms=%.0f",
            request_id,
            request.method,
            request.url.path,
            duration,
        )
        raise
    duration = (time.perf_counter() - started) * 1000
    response.headers["x-request-id"] = request_id
    logger.info(
        "request.end id=%s method=%s path=%s status=%s duration_ms=%.0f",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duration,
    )
    return response


def _json_url(url: str) -> dict[str, Any] | None:
    for attempt in range(3):
        lookup_limiter.acquire()
        try:
            request = UrlRequest(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
            )
            with urlopen(request, timeout=12) as response:
                return json.load(response)
        except Exception as exc:
            if attempt < 2:
                time.sleep(0.3 * (2**attempt))
            else:
                logger.warning("lookup.failed url=%s error=%s", url, exc)
    return None


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\b(the|a|an)\b", "", text).strip()


def _year(value: Any) -> int | None:
    match = re.search(r"\d{4}", str(value or ""))
    return int(match.group(0)) if match else None


def cinemeta_meta(imdb_id: str, content_type: str) -> dict[str, Any] | None:
    key = f"cinemeta:{imdb_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    payload = _json_url(f"{CINEMETA}/meta/{content_type}/{imdb_id}.json")
    meta = (payload or {}).get("meta")
    if not isinstance(meta, dict) or not meta.get("name"):
        return None
    return cache.set(key, meta)


def imdb_search(title: str, content_type: str, year: int | None) -> str | None:
    key = f"imdbsearch:{content_type}:{_normalize(title)}:{year}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    first = re.sub(r"[^a-z0-9]", "", title.lower())[:1] or "a"
    payload = _json_url(f"{IMDB_SUGGEST}/{first}/{quote(title)}.json")
    target = _normalize(title)
    candidates: list[tuple[float, str]] = []
    for entry in (payload or {}).get("d", []):
        imdb_id = str(entry.get("id") or "")
        if not imdb_id.startswith("tt"):
            continue
        kind = str(entry.get("q") or "").lower()
        if content_type == "movie" and "series" in kind:
            continue
        if content_type == "series" and "series" not in kind:
            continue
        name_score = SequenceMatcher(None, target, _normalize(entry.get("l") or "")).ratio()
        if name_score < 0.9:
            continue
        score = name_score
        other_year = entry.get("y")
        if year and other_year:
            delta = abs(year - int(other_year))
            score += 0.5 if delta <= 1 else 0.15 if delta <= 3 else -0.6
        score += min(int(entry.get("rank") or 10000), 10000) / 100000
        candidates.append((score, imdb_id))

    for score, imdb_id in sorted(candidates, key=lambda pair: -pair[0]):
        if score < 0.95:
            break
        meta_data = cinemeta_meta(imdb_id, content_type)
        if not meta_data:
            continue
        if str(meta_data.get("type") or content_type) != content_type:
            continue
        if SequenceMatcher(None, target, _normalize(meta_data.get("name") or "")).ratio() < 0.9:
            continue
        return cache.set(key, imdb_id)
    return cache.set(key, "", ttl=24 * 3600)


def _slug_for_item(item: moctale.CatalogItem) -> str:
    key = f"slug:{item.slug}"
    cached = cache.get(key)
    if cached:
        return cached
    imdb_id = imdb_search(item.title, item.kind, item.year)
    resolved = imdb_id or f"{SLUG_PREFIX}{item.slug}"
    if imdb_id:
        cache.set(f"imdb:{imdb_id}", item.slug)
    return cache.set(key, resolved)


def _slug_for_imdb(imdb_id: str, content_type: str, session: Any) -> str | None:
    key = f"imdb:{imdb_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached or None
    meta_data = cinemeta_meta(imdb_id, content_type)
    if not meta_data:
        return None
    name = str(meta_data.get("name") or "")
    year = _year(meta_data.get("year"))
    target = _normalize(name)
    best_slug: str | None = None
    best_score = 0.0
    try:
        for page in _search_pages(name, 2, session):
            for item in page.items:
                if item.kind != content_type:
                    continue
                name_score = SequenceMatcher(None, target, _normalize(item.title)).ratio()
                if name_score < 0.9:
                    continue
                if item.year and year:
                    if abs(item.year - year) > 1:
                        continue
                    score = name_score + 0.1
                else:
                    if name_score < 0.97:
                        continue
                    score = name_score
                if score > best_score:
                    best_score, best_slug = score, item.slug
    except moctale.MoctaleError:
        return cache.set(key, "", ttl=6 * 3600)
    if best_score < 0.9 or not best_slug:
        return cache.set(key, "", ttl=6 * 3600)
    cache.set(key, best_slug)
    cache.set(f"slug:{best_slug}", imdb_id)
    return best_slug


def _resolve_slug(content_type: str, content_id: str, session: Any) -> str | None:
    if content_id.startswith(SLUG_PREFIX):
        return content_id[len(SLUG_PREFIX):].split(":", 1)[0]
    base_id = content_id.split(":", 1)[0]
    return _slug_for_imdb(base_id, content_type, session)


def _episode_label(content_type: str, content_id: str) -> str | None:
    if content_type != "series" or ":" not in content_id:
        return None
    parts = content_id.split(":")
    if len(parts) < 3:
        return None
    season, episode = parts[1], parts[2]
    return f"Season {season} · Episode {episode}"


def _detail(slug: str, session: Any) -> moctale.ContentDetail | None:
    key = f"detail:v3:{slug}"
    cached = short_cache.get(key)
    if cached is not None:
        return cached
    for attempt in range(3):
        moctale_limiter.acquire()
        try:
            detail = moctale.fetch_content_detail(slug, session)
            moctale_limiter.acquire()
            try:
                schema = moctale.fetch_schema_rating(slug, session)
            except Exception:
                schema = None
            if schema and schema.get("ratingValue") is not None:
                detail = replace(
                    detail,
                    meter=replace(
                        detail.meter,
                        score=int(schema["ratingValue"]),
                        vote_count=int(schema.get("ratingCount") or detail.meter.vote_count),
                    ),
                )
            return short_cache.set(key, detail)
        except moctale.MoctaleError:
            if attempt < 2:
                time.sleep(0.5 * (2**attempt))
    return None


def _search_page(query: str, page_number: int, session: Any) -> moctale.SearchPage:
    key = f"searchpage:{query}:{page_number}"

    def load() -> moctale.SearchPage:
        moctale_limiter.acquire()
        return moctale.fetch_search_page(query, page_number, session)

    return cached_or_refresh(short_cache, key, load)


def _search_pages(query: str, max_pages: int, session: Any) -> list[moctale.SearchPage]:
    pages: list[moctale.SearchPage] = []
    for page_number in range(1, max_pages + 1):
        page = _search_page(query, page_number, session)
        pages.append(page)
        if not page.has_next:
            break
    return pages


def _homepage_rows() -> list[moctale.CatalogRow]:
    def load() -> list[moctale.CatalogRow]:
        session = moctale._new_session()
        try:
            moctale_limiter.acquire()
            return moctale.fetch_homepage_catalog(session)
        finally:
            session.close()

    return cached_or_refresh(short_cache, "homepage", load)


def _base_url(request: Request) -> str:
    if PUBLIC_URL:
        return PUBLIC_URL
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    )
    return f"{proto}://{host}".rstrip("/")


def _poster_url(base_url: str, content_type: str, content_id: str) -> str:
    return f"{base_url}/poster/{content_type}/{quote(content_id, safe='')}.png"


def _catalog_poster(item: moctale.CatalogItem, content_id: str, base_url: str) -> str:
    if content_id.startswith("tt"):
        meta_data = cinemeta_meta(content_id, item.kind)
        if meta_data and meta_data.get("poster"):
            return str(meta_data["poster"])
        return f"{METAHUB_POSTER}/{content_id}/img"
    return item.poster_url or _poster_url(base_url, item.kind, content_id)


def _preview(item: moctale.CatalogItem, base_url: str) -> dict[str, Any]:
    result = item.to_stremio()
    result["id"] = _slug_for_item(item)
    result["poster"] = _catalog_poster(item, result["id"], base_url)
    result["description"] = item.caption or f"More on Moctale: {item.detail_url}"
    return result


def _previews(items: list[moctale.CatalogItem], base_url: str) -> list[dict[str, Any]]:
    unique: dict[str, moctale.CatalogItem] = {}
    for item in items:
        unique.setdefault(item.slug, item)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(lambda item: _preview(item, base_url), unique.values()))


def _meter_text(detail: moctale.ContentDetail) -> str:
    meter = detail.meter
    label = meter.verdict_label or "Unrated"
    return f"Moctale Meter: {meter.score}% {label} ({meter.vote_count:,} votes)"


def compact_count(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 1_000:
        return f"{value / 1_000:.1f}K".replace(".0K", "K")
    return str(value)


def pretty_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10]).strftime("%b %d, %Y")
    except ValueError:
        return value


def _interest_text(detail: moctale.ContentDetail) -> str:
    count = f"{detail.interest_count:,} interested" if detail.interest_count else "Upcoming"
    released = pretty_date(detail.release_date)
    return f"Moctale Interest: {count}" + (f" · Releases {released}" if released else "")


def _percent_text(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _bar(percentage: float, width: int = 10) -> str:
    filled = max(0, min(width, round(percentage / 100 * width)))
    return "█" * filled + "░" * (width - filled)


def _color_swatch(color: str | None) -> str:
    if not color:
        return "⬜"
    value = color.lstrip("#")
    if len(value) != 6:
        return "⬜"
    try:
        rgb = tuple(int(value[index : index + 2], 16) for index in (0, 2, 4))
    except ValueError:
        return "⬜"
    return min(
        COLOR_SWATCHES,
        key=lambda entry: sum((left - right) ** 2 for left, right in zip(rgb, entry[0])),
    )[1]


def _meter_breakdown(detail: moctale.ContentDetail) -> str:
    lines = []
    for verdict in ("PERFECT", "POSITIVE", "NEUTRAL", "NEGATIVE"):
        count = detail.meter.counts.get(verdict, 0)
        percentage = detail.meter.percentages.get(verdict, 0)
        if not count and not percentage:
            continue
        label = moctale.VERDICT_LABELS.get(verdict, verdict.title())
        swatch = VERDICT_SWATCHES.get(verdict, "⬜")
        lines.append(
            f"{swatch} {label}: {_percent_text(percentage)}% "
            f"{_bar(percentage)} {count:,}"
        )
    return "\n".join(lines)


def _vibe_text(detail: moctale.ContentDetail) -> str:
    lines = []
    for share in detail.genre_shares:
        if not share.percentage:
            continue
        swatch = _color_swatch(share.color)
        lines.append(
            f"{swatch} {share.name}: {_percent_text(share.percentage)}% "
            f"{_bar(share.percentage)}"
        )
    if detail.categories:
        lines.append("Tags: " + " · ".join(detail.categories[:8]))
    return "\n".join(lines)


def _status_text(detail: moctale.ContentDetail) -> str:
    parts = [_meter_text(detail) if detail.is_released else _interest_text(detail)]
    if detail.is_released:
        breakdown = _meter_breakdown(detail)
        if breakdown:
            parts.append(breakdown)
    return "\n".join(parts)


def _review_stream(review: moctale.ReviewSnippet, name: str, detail_url: str) -> dict[str, Any]:
    snippet = " ".join(review.text.split())
    lines = [f'"{snippet[:220]}" — {review.author}']
    if review.verdict_label:
        lines.append(review.verdict_label)
    metrics = []
    if review.like_count:
        metrics.append(f"{review.like_count:,} likes")
    if review.comment_count:
        metrics.append(f"{review.comment_count:,} comments")
    if metrics:
        lines.append(" · ".join(metrics))
    return {
        "name": name,
        "description": "\n".join(lines),
        "externalUrl": detail_url,
    }


def _review_streams(detail: moctale.ContentDetail) -> list[dict[str, Any]]:
    reviews = [review for review in detail.reviews if review.text]
    if not reviews:
        return []
    streams: list[dict[str, Any]] = []
    seen: set[Any] = set()

    def add(review: moctale.ReviewSnippet, name: str) -> None:
        key = review.review_id or (review.author, review.text)
        if key in seen:
            return
        seen.add(key)
        streams.append(_review_stream(review, name, detail.detail_url))

    for founder in ("bnftv", "pjexplained", "comicverse"):
        candidates = [review for review in reviews if review.author.lower() == founder]
        if candidates:
            add(
                max(candidates, key=lambda review: review.like_count or 0),
                f"Founder Review · {candidates[0].author}",
            )

    liked = max(reviews, key=lambda review: review.like_count or 0)
    add(liked, "Most Liked Review" if (liked.like_count or 0) > 0 else "Top Review")

    commented = max(reviews, key=lambda review: review.comment_count or 0)
    if (commented.comment_count or 0) > 0:
        add(commented, "Most Commented Review")
    return streams


def _filtered_items(
    content_type: str, verdict: str | None, genre: str | None
) -> list[tuple[moctale.CatalogItem, moctale.ContentDetail]]:
    key = f"filtered:{content_type}:{verdict}:{genre}"
    cached = short_cache.get(key)
    if cached is not None:
        return cached
    session = moctale._new_session()
    try:
        items = [
            item for row in _homepage_rows() for item in row.items if item.kind == content_type
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            details = list(pool.map(lambda item: _detail(item.slug, session), items))
        pairs: list[tuple[moctale.CatalogItem, moctale.ContentDetail]] = []
        for item, detail in zip(items, details):
            if not detail:
                continue
            if verdict and detail.meter.verdict != VERDICTS.get(verdict.lower(), verdict.upper()):
                continue
            if genre and genre.lower() not in {name.lower() for name in detail.genres}:
                continue
            pairs.append((item, detail))
        pairs.sort(key=lambda pair: -pair[1].meter.score)
        return short_cache.set(key, pairs)
    finally:
        session.close()


MANIFEST: dict[str, Any] = {
    "id": "org.moctale.stremio",
    "version": "1.2.1",
    "name": "Moctale",
    "description": (
        "Unofficial Stremio add-on for Moctale, a community movie and series rating site. "
        "Browse Moctale-ranked catalogs, see Meter scores with verdict breakdowns and "
        "colored vote splits, interest counts for unreleased titles, genre vibe charts, "
        "and founder or top community reviews. Matched IMDb titles keep normal Stremio "
        "metadata and stream add-ons; unmatched titles use Moctale IDs and this add-on's "
        "detail page."
    ),
    "types": ["movie", "series"],
    "behaviorHints": {"adult": False},
    "stremioAddonsConfig": {
        "issuer": "https://stremio-addons.net",
        "signature": (
            "eyJhbGciOiJkaXIiLCJlbmMiOiJBMTI4Q0JDLUhTMjU2In0.."
            "A_mT8oWEHmbSxSFY-xYoEw.TYHYYdXldBfCD5f0P1zlI0XzI8RRRkNY5pmrcxm6dLT5CZMKkXtHc95J-szC5UBPfOuTAykEOn26QwNx89XS2TBn1KAwdHWlw_cs3p8lTVGxp7kpMLOW3SUy-QjqvGfk."
            "XTrb20R90vi3H1Nj4wZR1g"
        ),
    },
    "resources": [
        {"name": "catalog", "types": ["movie", "series"], "idPrefixes": ["moctale"]},
        {"name": "meta", "types": ["movie", "series"], "idPrefixes": ["tt", SLUG_PREFIX]},
        {"name": "stream", "types": ["movie", "series"], "idPrefixes": ["tt", SLUG_PREFIX]},
    ],
    "catalogs": [
        {"type": "movie", "id": "moctale_trending", "name": "Moctale — Trending Now"},
        {"type": "series", "id": "moctale_series", "name": "Moctale — Series"},
        {"type": "movie", "id": "moctale_perfection", "name": "Moctale — Perfection"},
        {
            "type": "movie",
            "id": "moctale_verdict",
            "name": "Moctale — By Verdict",
            "extra": [
                {
                    "name": "verdict",
                    "isRequired": True,
                    "options": ["Perfection", "Go For It", "Timepass", "Skip"],
                },
                {"name": "skip", "isRequired": False},
            ],
        },
        {
            "type": "series",
            "id": "moctale_verdict_series",
            "name": "Moctale — Series By Verdict",
            "extra": [
                {
                    "name": "verdict",
                    "isRequired": True,
                    "options": ["Perfection", "Go For It", "Timepass", "Skip"],
                },
                {"name": "skip", "isRequired": False},
            ],
        },
        {
            "type": "movie",
            "id": "moctale_genre",
            "name": "Moctale — By Genre",
            "extra": [
                {"name": "genre", "isRequired": True},
                {"name": "skip", "isRequired": False},
            ],
        },
        {
            "type": "movie",
            "id": "moctale_search",
            "name": "Moctale Search",
            "extra": [
                {"name": "search", "isRequired": False},
                {"name": "skip", "isRequired": False},
            ],
        },
    ],
}


@app.get("/")
def index() -> dict[str, Any]:
    return {
        "name": "Moctale Stremio Add-on",
        "manifest": "/manifest.json",
        "health": "/health",
        "endpoints": [
            "/catalog/{type}/{id}.json",
            "/meta/{type}/{id}.json",
            "/stream/{type}/{id}.json",
            "/poster/{type}/{id}.png",
            "/logo.png",
            "/background.png",
        ],
    }


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "cleared_expired_entries": short_cache.clear_expired()}


@app.get("/manifest.json")
def manifest(request: Request) -> dict[str, Any]:
    base_url = _base_url(request)
    return {
        **MANIFEST,
        "logo": f"{base_url}/logo.png",
        "background": f"{base_url}/background.png",
    }


@app.get("/logo.png")
def logo() -> Response:
    return Response(
        LOGO_PNG,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=604800"},
    )


@app.get("/favicon.ico")
def favicon() -> Response:
    return logo()


@app.get("/background.png")
def background() -> Response:
    return Response(
        BACKGROUND_PNG,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=604800"},
    )


@app.get("/catalog/{content_type}/{catalog_id}.json")
def catalog(
    content_type: str,
    catalog_id: str,
    request: Request,
    search: str | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    verdict: str | None = Query(default=None),
    genre: str | None = Query(default=None),
) -> dict[str, Any]:
    base_url = _base_url(request)
    key = f"catalog:{catalog_id}:{content_type}:{search}:{skip}:{verdict}:{genre}"
    cached = short_cache.get(key)
    if cached is not None:
        return {"metas": cached}

    if catalog_id == "moctale_search":
        if not search:
            return {"metas": []}
        session = moctale._new_session()
        try:
            items: list[moctale.CatalogItem] = []
            page_number = 1
            while len(items) < skip + 20 and page_number <= 5:
                page = _search_page(search, page_number, session)
                items.extend(page.items)
                if not page.has_next:
                    break
                page_number += 1
        finally:
            session.close()
        metas = _previews(items[skip : skip + 20], base_url)
    elif catalog_id == "moctale_perfection":
        pairs = _filtered_items(content_type, "PERFECT", None)
        metas = [_preview(item, base_url) for item, _ in pairs[skip : skip + 20]]
    elif catalog_id in ("moctale_verdict", "moctale_verdict_series", "moctale_genre"):
        pairs = _filtered_items(content_type, verdict, genre)
        metas = [_preview(item, base_url) for item, _ in pairs[skip : skip + 20]]
    else:
        items = [
            item for row in _homepage_rows() for item in row.items if item.kind == content_type
        ]
        metas = _previews(items, base_url)

    return {"metas": short_cache.set(key, metas)}


@app.get("/poster/{content_type}/{content_id}.png")
def poster(content_type: str, content_id: str) -> Response:
    session = moctale._new_session()
    try:
        slug = _resolve_slug(content_type, content_id, session)
        detail = _detail(slug, session) if slug else None
        if not detail:
            return Response(status_code=404)
        key = (
            f"poster:{slug}:{detail.is_released}:{detail.meter.score}:"
            f"{detail.meter.vote_count}:{detail.interest_count}"
        )
        data = short_cache.get(key)
        if data is None:
            data = badge_poster(detail)
            short_cache.set(key, data)
        return Response(
            content=data,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=3600"},
        )
    finally:
        session.close()


@app.get("/meta/{content_type}/{content_id}.json")
def meta(content_type: str, content_id: str, request: Request) -> dict[str, Any]:
    session = moctale._new_session()
    try:
        if content_id.startswith(SLUG_PREFIX):
            detail = _detail(content_id[len(SLUG_PREFIX):], session)
            if not detail:
                return {"meta": None}
            result = detail.to_stremio()
            result["id"] = content_id
            result["poster"] = detail.poster_url or _poster_url(
                _base_url(request), content_type, content_id
            )
        else:
            meta_data = cinemeta_meta(content_id, content_type)
            result = dict(meta_data) if meta_data else {
                "id": content_id,
                "type": content_type,
                "name": content_id,
            }
            slug = _slug_for_imdb(content_id, content_type, session)
            if not slug:
                return {"meta": result}
            detail = _detail(slug, session)
            if not detail:
                return {"meta": result}
            result["background"] = result.get("background") or detail.banner_url
            description_parts = [result.get("description"), _status_text(detail)]
            vibe = _vibe_text(detail)
            if vibe:
                description_parts.extend(("Vibe", vibe))
            result["description"] = "\n\n".join(
                part for part in description_parts if part
            )
        result["links"] = list(result.get("links") or []) + [
            {
                "name": "Read reviews on Moctale",
                "category": "Moctale",
                "url": detail.detail_url,
            }
        ]
        return {"meta": result}
    finally:
        session.close()


@app.get("/stream/{content_type}/{content_id}.json")
def stream(content_type: str, content_id: str) -> dict[str, Any]:
    session = moctale._new_session()
    try:
        slug = _resolve_slug(content_type, content_id, session)
        if not slug:
            return {"streams": []}
        detail = _detail(slug, session)
        if not detail:
            return {"streams": []}
        episode = _episode_label(content_type, content_id)
        if episode:
            name = "Moctale Series Meter" if detail.is_released else "Moctale Interest"
            description = f"{detail.title} · {episode}\n{_status_text(detail)}"
        else:
            name = "Moctale Meter" if detail.is_released else "Moctale Interest"
            description = _status_text(detail)
        streams: list[dict[str, Any]] = [
            {
                "name": name,
                "description": f"{description}\nTap to open on Moctale",
                "externalUrl": detail.detail_url,
            }
        ]
        vibe = _vibe_text(detail)
        if vibe:
            streams.append(
                {
                    "name": "Moctale Vibe",
                    "description": vibe,
                    "externalUrl": detail.detail_url,
                }
            )
        streams.extend(_review_streams(detail))
        count = len(detail.reviews)
        if count:
            streams.append(
                {
                    "name": "Moctale Reviews",
                    "description": f"Read {count} community reviews on Moctale",
                    "externalUrl": detail.detail_url,
                }
            )
        elif detail.is_released:
            streams.append(
                {
                    "name": "Moctale Reviews",
                    "description": "No community reviews yet — open Moctale for details",
                    "externalUrl": detail.detail_url,
                }
            )
        return {"streams": streams}
    finally:
        session.close()
