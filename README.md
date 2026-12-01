# Moctale Stremio Add-on

Serves Moctale catalogs, meter-badged posters, enriched metadata and a one-click "Moctale Info" stream link to Stremio.

## Run locally

```bash
python3 -m pip install --user --break-system-packages -r requirements.txt
cd moctale-stremio-addon
python3 -m uvicorn addon:app --host 127.0.0.1 --port 7000
```

Manifest: `http://127.0.0.1:7000/manifest.json`

In Stremio, use **Add Addon → Add URL** with that manifest URL. For other devices, deploy publicly over HTTPS and set `PUBLIC_URL` to the public origin so badge poster URLs are absolute.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `PUBLIC_URL` | `http://127.0.0.1:7000` | Origin used in generated poster URLs |
| `CACHE_PATH` | `~/.local/state/moctale-stremio-addon/cache.sqlite3` | SQLite cache file |

## Docker

```bash
docker build -t moctale-stremio .
docker run -p 7000:7000 -e PUBLIC_URL=https://your-host moctale-stremio
```

Mount a volume at `/app/data` to keep the cache between container restarts.

## Endpoints

| Route | Purpose |
| --- | --- |
| `GET /manifest.json` | Add-on manifest |
| `GET /health` | Health check |
| `GET /catalog/movie/moctale_trending.json` | Homepage movie rows |
| `GET /catalog/series/moctale_series.json` | Homepage series rows |
| `GET /catalog/movie/moctale_perfection.json` | Highest-rated Moctale titles |
| `GET /catalog/{type}/moctale_verdict.json?verdict=Perfection&skip=0` | Filter by Moctale verdict |
| `GET /catalog/movie/moctale_genre.json?genre=Drama&skip=0` | Filter by genre |
| `GET /catalog/movie/moctale_search.json?search=<query>&skip=0` | Paginated search (20 per page) |
| `GET /poster/{type}/{id}.png` | Original poster with Moctale Meter badge |
| `GET /meta/{movie|series}/{tt...}.json` | Cinemeta metadata plus Moctale Meter and review link |
| `GET /meta/{movie|series}/moctale:<slug>.json` | Metadata for titles without an IMDb match |
| `GET /stream/{movie|series}/{tt...}.json` | Moctale Info stream with `externalUrl` to the review page |

## How the IMDb mapping works

Moctale does not expose IMDb IDs. Catalog items are matched against IMDb's public suggestion endpoint by normalized title and year; the `tt` ID is cached and used as the Stremio ID so other stream add-ons keep working. Cinemeta's metadata-by-ID endpoint supplies Stremio metadata. The reverse lookup (IMDb ID → Moctale slug) powers the stream link and is cached in both directions. Titles with no confident match fall back to the custom ID `moctale:<slug>`.

The `meta` handler enriches Cinemeta data, but Stremio prefers the first installed metadata add-on that handles `tt` IDs (usually Cinemeta). The `stream` handler is the reliable cross-platform "Moctale button": it does not depend on add-on priority.

Moctale is a hand-built catalog, so most IMDb titles are absent. The reverse lookup requires a confident title-and-year match and returns no streams for anything not on Moctale (negative results are cached for 6 hours), so no broken or misleading Moctale button appears. Catalog items that have no IMDb match use the custom ID `moctale:<slug>`; they work inside this add-on but other stream add-ons will not resolve them.

## Caching and rate limits

- The Moctale Meter uses the page's JSON-LD `aggregateRating` when available and falls back to the verdict-count formula.
- The stream resource returns separate Meter, Top Review and Reviews cards.
- Both resolvers and all catalog/detail/poster results are stored in SQLite with TTLs (7 days for ID mappings, 1 hour for catalogs, details and posters; 6 hours for negative Moctale lookups).
- Expired entries are served once while a background thread refreshes them (stale-while-revalidate), so cold content never blocks a response.
- Token-bucket limiters cap Moctale requests at 4/s and lookup requests at 8/s, with bounded worker pools and retries/backoff.

## Tests

```bash
python3 -m pip install --user --break-system-packages -r requirements-dev.txt
python3 -m pytest -q
```

Tests mock network calls, covering the manifest, IMDb matching, search paging, stream output, poster generation and cache expiry.

## Notes

- Public Moctale endpoints need no login; `httpcloak` handles Cloudflare. Login-gated review endpoints are not used.
- Cached values are pickled; keep the cache file private.
- DejaVu Sans Bold is used for badges; Docker installs `fonts-dejavu-core`.
