from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import addon
import api_client as moctale
from cache_store import PersistentCache

client = TestClient(addon.app)


@pytest.fixture(autouse=True)
def fresh_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addon, "cache", PersistentCache(str(tmp_path / "long.sqlite3"), 86400))
    monkeypatch.setattr(addon, "short_cache", PersistentCache(str(tmp_path / "short.sqlite3"), 3600))


def make_item(title: str, slug: str, year: int = 2020) -> moctale.CatalogItem:
    return moctale.CatalogItem(
        title=title,
        year=year,
        kind="movie",
        poster_url=None,
        detail_url=f"https://www.moctale.in/content/{slug}",
        slug=slug,
    )


def make_detail(
    slug: str = "test-title-2020",
    score: int = 88,
    *,
    is_released: bool = True,
    interest_count: int = 0,
    release_date: str | None = None,
    reviews: tuple[moctale.ReviewSnippet, ...] | None = None,
    genre_shares: tuple[moctale.GenreShare, ...] = (),
    categories: tuple[str, ...] = (),
) -> moctale.ContentDetail:
    meter = moctale.MeterData(
        score=score,
        vote_count=1234,
        verdict="POSITIVE",
        verdict_label="Go For It",
        counts={"POSITIVE": 1234},
        percentages={"POSITIVE": 100.0},
    )
    review = moctale.ReviewSnippet(
        author="critic",
        text="Great film",
        verdict="POSITIVE",
        verdict_label="Go For It",
        like_count=5,
        comment_count=1,
        review_id="review-1",
    )
    if reviews is None:
        reviews = (review,) if is_released else ()
    return moctale.ContentDetail(
        title="Test Title",
        slug=slug,
        detail_url=f"https://www.moctale.in/content/{slug}",
        year=2020,
        kind="movie",
        poster_url=None,
        banner_url=None,
        synopsis="A synopsis",
        cast=("Actor One",),
        genres=("Drama",),
        imdb_id="tt1234567",
        meter=meter,
        genre_shares=genre_shares,
        categories=categories,
        reviews=reviews,
        is_released=is_released,
        interest_count=interest_count,
        release_date=release_date,
    )


def test_manifest_exposes_catalogs_and_resources() -> None:
    manifest = client.get("/manifest.json").json()
    assert manifest["id"] == "org.moctale.stremio"
    assert manifest["version"] == "1.2.1"
    assert "Unofficial" in manifest["description"]
    assert manifest["logo"].endswith("/logo.png")
    assert manifest["background"].endswith("/background.png")
    assert manifest["stremioAddonsConfig"]["issuer"] == "https://stremio-addons.net"
    assert manifest["stremioAddonsConfig"]["signature"].startswith("eyJhbGciOiJkaXIi")
    assert {"catalog", "meta", "stream"} == {item["name"] for item in manifest["resources"]}
    catalog_ids = {item["id"] for item in manifest["catalogs"]}
    assert {"moctale_trending", "moctale_verdict", "moctale_genre", "moctale_search"} <= catalog_ids


def test_manifest_assets_are_png() -> None:
    for path in ("/logo.png", "/background.png"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_imdb_search_matches_title_and_year(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "d": [
            {"id": "tt1111111", "l": "Zzz Test Title", "y": 2020, "q": "feature", "rank": 10},
            {"id": "tt2222222", "l": "Zzz Test Title", "y": 2011, "q": "feature", "rank": 5},
        ]
    }
    monkeypatch.setattr(addon, "_json_url", lambda url: payload)
    monkeypatch.setattr(
        addon,
        "cinemeta_meta",
        lambda imdb_id, content_type: {"id": imdb_id, "type": content_type, "name": "Zzz Test Title"},
    )
    assert addon.imdb_search("Zzz Test Title", "movie", 2020) == "tt1111111"


def test_search_catalog_honors_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [
        moctale.SearchPage(
            items=(make_item("A", "a"), make_item("B", "b")),
            count=4,
            total_pages=2,
            current_page=1,
            next_page=2,
            previous_page=None,
        ),
        moctale.SearchPage(
            items=(make_item("C", "c"), make_item("D", "d")),
            count=4,
            total_pages=2,
            current_page=2,
            next_page=None,
            previous_page=1,
        ),
    ]
    monkeypatch.setattr(addon, "_search_page", lambda query, number, session: pages[number - 1])
    monkeypatch.setattr(addon, "_slug_for_item", lambda item: f"tt{item.slug}")
    monkeypatch.setattr(addon, "cinemeta_meta", lambda imdb_id, content_type: None)

    metas = client.get("/catalog/movie/moctale_search.json", params={"search": "test", "skip": 1}).json()["metas"]
    assert [meta["name"] for meta in metas] == ["B", "C", "D"]
    assert metas[0]["poster"] == "https://images.metahub.space/poster/small/ttb/img"


def test_stream_returns_moctale_external_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: "test-title-2020")
    monkeypatch.setattr(addon, "_detail", lambda slug, session: make_detail(slug))

    streams = client.get("/stream/movie/tt1234567.json").json()["streams"]
    assert len(streams) == 3
    assert all(stream["externalUrl"] == "https://www.moctale.in/content/test-title-2020" for stream in streams)
    assert "88% Go For It" in streams[0]["description"]
    assert "Great film" in streams[1]["description"]


def test_stream_prioritizes_founders_and_popular_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    reviews = (
        moctale.ReviewSnippet(
            author="someone",
            text="Most liked",
            verdict="POSITIVE",
            verdict_label="Go For It",
            like_count=100,
            comment_count=2,
            review_id="r1",
        ),
        moctale.ReviewSnippet(
            author="reader",
            text="Most commented",
            verdict="POSITIVE",
            verdict_label="Go For It",
            like_count=5,
            comment_count=50,
            review_id="r2",
        ),
        moctale.ReviewSnippet(
            author="comicverse",
            text="Founder comic",
            verdict="POSITIVE",
            verdict_label="Go For It",
            like_count=9,
            comment_count=3,
            review_id="r3",
        ),
        moctale.ReviewSnippet(
            author="pjexplained",
            text="Founder pj",
            verdict="POSITIVE",
            verdict_label="Go For It",
            like_count=4,
            comment_count=1,
            review_id="r4",
        ),
        moctale.ReviewSnippet(
            author="bnftv",
            text="Founder bn",
            verdict="POSITIVE",
            verdict_label="Go For It",
            like_count=7,
            comment_count=4,
            review_id="r5",
        ),
    )
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: "test-title-2020")
    monkeypatch.setattr(addon, "_detail", lambda slug, session: make_detail(slug, reviews=reviews))

    streams = client.get("/stream/movie/tt1234567.json").json()["streams"]
    names = [stream["name"] for stream in streams]
    assert names == [
        "Moctale Meter",
        "Founder Review · bnftv",
        "Founder Review · pjexplained",
        "Founder Review · comicverse",
        "Most Liked Review",
        "Most Commented Review",
        "Moctale Reviews",
    ]
    assert "100 likes" in streams[4]["description"]
    assert "50 comments" in streams[5]["description"]
    assert "Read 5 community reviews" in streams[6]["description"]


def test_stream_includes_meter_breakdown_and_vibe(monkeypatch: pytest.MonkeyPatch) -> None:
    detail = make_detail(
        reviews=(),
        genre_shares=(
            moctale.GenreShare(name="Action", color="#bd0010", percentage=30),
            moctale.GenreShare(name="Sci-Fi", color="#00b1b8", percentage=30),
            moctale.GenreShare(name="Drama", color="#7a503e", percentage=20),
            moctale.GenreShare(name="Thriller", color="#0041a8", percentage=20),
        ),
        categories=("War", "Post-Apocalyptic", "Revenge"),
    )
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: "test-title-2020")
    monkeypatch.setattr(addon, "_detail", lambda slug, session: detail)

    streams = client.get("/stream/movie/tt1234567.json").json()["streams"]
    meter = streams[0]["description"]
    vibe = streams[1]
    assert "🟩 Go For It: 100% ██████████ 1,234" in meter
    assert "#" not in meter
    assert vibe["name"] == "Moctale Vibe"
    assert "🟥 Action: 30% ███░░░░░░░" in vibe["description"]
    assert "🟦 Sci-Fi: 30% ███░░░░░░░" in vibe["description"]
    assert "Tags: War · Post-Apocalyptic · Revenge" in vibe["description"]


def test_stream_shows_interest_for_unreleased_title(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: "dune-part-three-2026")
    monkeypatch.setattr(
        addon,
        "_detail",
        lambda slug, session: make_detail(
            slug,
            score=0,
            is_released=False,
            interest_count=18346,
            release_date="2026-12-16",
        ),
    )

    streams = client.get("/stream/movie/tt31378509.json").json()["streams"]
    assert len(streams) == 1
    assert streams[0]["name"] == "Moctale Interest"
    assert "18,346 interested" in streams[0]["description"]
    assert "Releases Dec 16, 2026" in streams[0]["description"]
    assert "Moctale Meter" not in streams[0]["description"]


def test_series_episode_uses_series_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: "dexter-2006")
    monkeypatch.setattr(addon, "_detail", lambda slug, session: make_detail(slug))

    streams = client.get("/stream/series/tt0773262:1:1.json").json()["streams"]
    assert len(streams) == 3
    assert streams[0]["name"] == "Moctale Series Meter"
    assert "Test Title · Season 1 · Episode 1" in streams[0]["description"]
    assert "88% Go For It" in streams[0]["description"]


def test_resolve_slug_uses_base_imdb_id(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_slug_for_imdb(imdb_id: str, content_type: str, session: object) -> str:
        calls.append((imdb_id, content_type))
        return "dexter-2006"

    monkeypatch.setattr(addon, "_slug_for_imdb", fake_slug_for_imdb)
    assert addon._resolve_slug("series", "tt0773262:1:1", None) == "dexter-2006"
    assert calls == [("tt0773262", "series")]


def test_stream_empty_for_title_not_on_moctale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: None)
    assert client.get("/stream/movie/tt9999999.json").json() == {"streams": []}


def test_poster_route_returns_png(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addon, "_resolve_slug", lambda content_type, content_id, session: "test-title-2020")
    monkeypatch.setattr(addon, "_detail", lambda slug, session: make_detail(slug))
    monkeypatch.setattr(addon, "badge_poster", lambda detail: b"PNG-BYTES")

    response = client.get("/poster/movie/tt1234567.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == b"PNG-BYTES"


def test_persistent_cache_expires(tmp_path: Path) -> None:
    cache = PersistentCache(str(tmp_path / "cache.sqlite3"), default_ttl=0)
    cache.set("key", "value")
    value, expired = cache.get_with_stale("key")
    assert value == "value"
    assert expired
    assert cache.get("key") is None
