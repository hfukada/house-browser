# house-browser

Scrapes SUUMO used apartments (中古マンション) and houses (中古一戸建て) around the
stations you choose, scores each listing, and writes a ranked shortlist.

Scoring follows [euank/househunt](https://github.com/euank/househunt)'s
`scrape_suumo_both.py`, plus walking distance to the nearest convenience store
and grocery store (from OpenStreetMap), each worth as much as the station walk.

## Use

```sh
uv sync
uv run house-browser stations           # check every station in config.toml resolves
uv run house-browser scrape             # full run: SUUMO -> score -> output/
uv run house-browser scrape --kind mansion --station 代々木上原   # quick test
uv run house-browser rescore            # re-rank stored listings after editing config
uv run pytest
```

Output: `output/top_mansion.md|json`, `output/top_house.md|json`. Each listing
shows its points per factor. Everything scraped is kept in
`data/house_browser.sqlite3`.

## Web UI and MCP server

`uv run house-browser serve` (default `0.0.0.0:8010`) runs one process with:

- **Web UI** at `http://vark:8010/`: browse and filter listings, a map of results,
  a detail view with score breakdown, station and store distances, and a mini map.
  Mark listings ♥ liked / ? maybe / ✕ rejected and keep notes. A Settings tab edits
  stations, weights, places and budget, and starts a rescore or scrape.
- **JSON API** under `/api/` (what the UI uses).
- **MCP server** at `/mcp` (streamable HTTP, stateless): search and read listings,
  mark them, edit the config, run and watch jobs. oog attaches it for the `house` domain.

Config edits from the UI or MCP keep the comments in `config.toml`, are refused if
the result doesn't validate, and start a rescore automatically. One background job
runs at a time.

No authentication: anyone on the LAN can use it. The MCP endpoint only accepts Host
headers for localhost and this machine's name (override with
`HOUSE_BROWSER_ALLOWED_HOSTS="host:*,other:*"`).

Run as a service (installed on vark):

```sh
cp deploy/house-browser.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now house-browser
journalctl --user -u house-browser -f
```

Scrape once a day (needs the service above):

```sh
uv run house-browser install-timer                # 04:00 local time
uv run house-browser install-timer --time 05:30   # run again to change the time
systemctl --user disable --now house-browser-scrape.timer   # stop daily scrapes
```

A run missed while the machine was off starts at the next boot.

After code changes: `systemctl --user restart house-browser`.

## Configure (`config.toml`)

| Section | What it sets |
|---|---|
| `stations` | Station name, `exact`/`nearby`, preference 0–10, prefecture. SUUMO codes are looked up automatically. |
| `[budget]` | Price range in 万円: min, ideal, target_max, hard_max. Override per type in `[budget.mansion]` / `[budget.house]`. |
| `[prefilter]`, `[strict]` | Thresholds for fetching detail pages and for the shortlist's first tier. |
| `[property.*]` | Station-walk target and the walk time where points bottom out. |
| `[amenities.*]` | Places to walk to: OSM tags, weight, ideal / max walk minutes. Add your own (park, gym, ...). |
| `[running]` | Running paths (OSM names) and points per distance band. |
| `[large_park]` | Minimum park size and points per walk-time band. |
| `[weights]` | Multiplier per scoring factor; 1.0 = reference. |
| `[keywords]` | Detail-page words for dishwasher, sunlight, ceiling height. |

Changes to stations, weights, budget, keywords or amenities take effect with
`rescore`; no re-scrape is needed unless you add stations.

## Scoring (weight 1.0)

| Factor | Points |
|---|---|
| station | 10 + preference × 1.5 (+0.5 per extra matched station, max +2); nearby stations less |
| station_walk, convenience, grocery | 20 at ≤ 3 min → 2 at max minutes → −2.5/min after (floor −10); unknown −4 |
| running_path | direct distance to the nearest path: 20 within 0.3 mi, 18 within 0.7, 13 within 1.0, else 0; plus the path's `bonus` (Zenpukuji River +5). The best-scoring path counts |
| large_park | walk to the edge of the nearest park of 10,000㎡ or more: 10 within 8 min, 5 within 10, else 0 |
| area | ≥75㎡ 18, ≥70 16, ≥65 12, ≥60 3, else −10 |
| layout | SLDK/+S 16, 3LDK+ 15, 2LDK 12, else −8 |
| price | peaks at 10.5 around `ideal`; falls off towards `hard_max` |
| age | 13 new → 10 at 10 yrs → 1 at 26 yrs → negative |
| dishwasher / brightness / ceiling | +10 or −3 / up to +8 / up to +5 |
| basement | −14 |
| freshness | +2 (≤3 days) … −2 (>60 days) |
| houses | 2-storey +3, 3-storey −3, land over 80㎡ up to +4 |

Rejected outright: no configured station within walking distance, price at or
over `hard_max`, leasehold land (houses).

Store walk time = straight-line distance × `detour_factor` (1.25) ÷ 80 m/min,
rounded up, measured from the listing's SUUMO map pin.
