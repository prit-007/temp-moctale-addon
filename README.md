# Moctale Stremio Add-on

Unofficial Stremio add-on that serves Moctale catalogs, Stremio-compatible artwork, enriched metadata and Moctale Meter, interest and review cards to Stremio.

This project is not affiliated with Moctale or Stremio. It only reads Moctale's public data and links back to Moctale's detail pages.

## Run locally

```bash
python3 -m pip install --user --break-system-packages -r requirements.txt
cd moctale-stremio-addon
python3 -m uvicorn addon:app --host 127.0.0.1 --port 7000
```

Manifest: `http://127.0.0.1:7000/manifest.json`

In Stremio, use **Add Addon → Add URL** with that manifest URL. Catalogs use the same Metahub artwork as Cinemeta for matched IMDb titles and Moctale artwork for custom IDs, so posters load without the add-on generating images. Unreleased titles show an interest count instead of the Moctale Meter, and series episodes show the series-level meter or interest on every episode. Set `PUBLIC_URL` only if a proxy reports the wrong scheme or host.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `PUBLIC_URL` | derived from each request | Optional override for generated poster, logo and background URLs |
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
2. Apply the blueprint. It creates a Docker web service on the Free plan with health check `/health` and an ephemeral cache at `/tmp/moctale-cache.sqlite3`.
3. After the first deploy, the manifest URL is `https://<service-name>.onrender.com/manifest.json`.

The Free plan sleeps after inactivity, so the first request after a quiet period can take ~30 seconds while the service wakes. The SQLite cache is also ephemeral and resets on every deploy/restart; that only costs extra upstream lookups, not functionality. For always-on service and a persistent cache, change `plan` to `starter`, set `CACHE_PATH` to `/app/data/cache.sqlite3`, and add a 1 GB disk mounted at `/app/data`.

## Logs

Every request logs a start and end line with a correlation ID, method, path, query, client IP, status and duration. Errors log a traceback. Set `LOG_LEVEL=DEBUG` for more detail, and include the `x-request-id` response header when reporting an issue.

```text
2026-12-01 14:22:03,101 INFO moctale.addon request.end id=8f2c1a3b9d4e method=GET path=/catalog/movie/moctale_trending.json status=200 duration_ms=412
```

## Endpoints

| Route | Purpose |
| --- | --- |
| `GET /manifest.json` | Add-on manifest with logo and background |
| `GET /logo.png` | Add-on icon (512x512) |
| `GET /background.png` | Add-on background (1440x810) |
| `GET /favicon.ico` | Same image as the add-on icon |
| `GET /health` | Health check |
| `GET /catalog/movie/moctale_trending.json` | Homepage movie rows |
| `GET /catalog/series/moctale_series.json` | Homepage series rows |
| `GET /catalog/movie/moctale_perfection.json` | Highest-rated Moctale titles |
| `GET /catalog/{type}/moctale_verdict.json?verdict=Perfection&skip=0` | Filter by Moctale verdict |
| `GET /catalog/movie/moctale_genre.json?genre=Drama&skip=0` | Filter by genre |
| `GET /catalog/movie/moctale_search.json?search=<query>&skip=0` | Paginated search (20 per page) |
| `GET /poster/{type}/{id}.png` | Optional poster with Moctale badge (catalogs use Stremio/Metahub artwork instead) |
| `GET /meta/{movie|series}/{tt...}.json` | Cinemeta metadata plus Moctale Meter and review link |
| `GET /meta/{movie|series}/moctale:<slug>.json` | Metadata for titles without an IMDb match |
| `GET /stream/{movie|series}/{tt...}.json` | Moctale Info stream with `externalUrl` to the review page |

## How the IMDb mapping works

Moctale does not expose IMDb IDs. Catalog items are matched against IMDb's public suggestion endpoint by normalized title and year; the `tt` ID is cached and used as the Stremio ID so other stream add-ons keep working. Cinemeta's metadata-by-ID endpoint supplies Stremio metadata. The reverse lookup (IMDb ID → Moctale slug) powers the stream link and is cached in both directions. Titles with no confident match fall back to the custom ID `moctale:<slug>`.

## Where the Moctale data appears

Stremio does not merge detail-page metadata from multiple add-ons: it asks the add-ons that handle the item's ID and uses the first response (normally Cinemeta for `tt` IDs). Better Metadata has the same limitation, which is why it exposes its extra information as cards in the **Streams** section rather than replacing the detail page. This add-on does the same:

- For a matched IMDb title, the item uses its `tt` ID, so the normal Stremio detail page and other stream add-ons (Torrentio, etc.) keep working. The Moctale Meter (or interest count for unreleased titles), top review and review-count cards appear under **Streams**.
- For a series episode (`tt...:season:episode`), the add-on strips the episode suffix and shows the series-level meter or interest on every episode, labelled with the season and episode.
- For a title with no confident IMDb match, the item uses the custom ID `moctale:<slug>`. Stremio then uses this add-on's `meta` response, so the detail page shows Moctale artwork, synopsis, cast, genres and the review link. Other stream add-ons cannot resolve `moctale:` IDs, so those items only have Moctale links.
- To make this add-on's `meta` response win for `tt` IDs instead of Cinemeta, it has to be moved above Cinemeta in Stremio's installed add-ons. That is not recommended: Stremio expects Cinemeta to be first, and other features break when it is moved.

Moctale is a hand-built catalog, so most IMDb titles are absent. The reverse lookup requires a confident title-and-year match and returns no streams for anything not on Moctale (negative results are cached for 6 hours), so no broken or misleading Moctale card appears.

## Caching and rate limits

- The Moctale Meter uses the page's JSON-LD `aggregateRating` when available and falls back to the verdict-count formula.
- The Meter card also shows the full verdict split as text bars with coloured square swatches for each verdict.
- A separate Vibe card shows the genre chart (`genre_list` percentages) with each genre's nearest coloured square swatch, plus category tags.
- The stream resource returns separate Meter (or Interest), Vibe, founder review, most liked/most commented review and Reviews count cards; unreleased titles do not add an empty Reviews card.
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
