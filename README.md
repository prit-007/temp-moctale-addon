# Moctale Stremio Add-on

Serves Moctale catalogs, meter-badged posters, enriched metadata and a one-click "Moctale Info" stream link to Stremio.

## Run locally

```bash
python3 -m pip install --user --break-system-packages -r requirements.txt
cd moctale-stremio-addon
python3 -m uvicorn addon:app --host 127.0.0.1 --port 7000
```

Manifest: `http://127.0.0.1:7000/manifest.json`

In Stremio, use **Add Addon → Add URL** with that manifest URL. Poster URLs are derived from the incoming request, so deployment behind HTTPS works without extra config; set `PUBLIC_URL` only if a proxy reports the wrong scheme or host.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `PUBLIC_URL` | derived from each request | Optional override for generated poster URLs |
| `CACHE_PATH` | `~/.local/state/moctale-stremio-addon/cache.sqlite3` | SQLite cache file |
| `LOG_LEVEL` | `INFO` | Per-request log verbosity (`DEBUG`, `INFO`, `WARNING`) |
| `PORT` | `7000` | Bind port used by the Docker entrypoint |

## Docker

```bash
docker build -t moctale-stremio .
docker run -p 7000:7000 -v moctale-cache:/app/data moctale-stremio
```

Mount a volume at `/app/data` to keep the cache between container restarts. In Docker the server listens on `${PORT:-7000}`.

## Deploy on Render

The repo includes `render.yaml`:

1. In Render, choose **New → Blueprint** and connect this repository.
2. Apply the blueprint. It creates a Docker web service on the Starter plan with a 1 GB disk at `/app/data` and health check `/health`.
3. After the first deploy, the manifest URL is `https://<service-name>.onrender.com/manifest.json`.

The Starter plan avoids free-tier spin-down, which matters because the Stremio catalog's status checker polls the manifest regularly. To stay on the free plan, remove the `disk` block and set `plan: free` in `render.yaml`; the SQLite cache will then reset on each deploy/restart.

## Logs

Every request logs a start and end line with a correlation ID, method, path, query, client IP, status and duration. Errors log a traceback. Set `LOG_LEVEL=DEBUG` for more detail, and include the `x-request-id` response header when reporting an issue.

```text
2026-12-01 14:22:03,101 INFO moctale.addon request.end id=8f2c1a3b9d4e method=GET path=/catalog/movie/moctale_trending.json status=200 duration_ms=412
```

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
