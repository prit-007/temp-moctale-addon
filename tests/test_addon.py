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
    )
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
        reviews=(review,) if is_released else (),
        is_released=is_released,
        interest_count=interest_count,
        release_date=release_date,
    )


def test_manifest_exposes_catalogs_and_resources() -> None:
    manifest = client.get("/manifest.json").json()
    assert manifest["id"] == "org.moctale.stremio"
    assert {"catalog", "meta", "stream"} == {item["name"] for item in manifest["resources"]}
    catalog_ids = {item["id"] for item in manifest["catalogs"]}
    assert {"moctale_trending", "moctale_verdict", "moctale_genre", "moctale_search"} <= catalog_ids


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
