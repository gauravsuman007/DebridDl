# DebridDl

A small qBittorrent-compatible API that hands torrents to a debrid service,
tracks them, and downloads the finished files to disk. Nothing else: no search,
no library, no seeding.

Providers: **TorBox, Real-Debrid, AllDebrid, Debrid-Link** (one per instance).
Images: `ghcr.io/gauravsuman007/debriddl`, `linux/amd64` and `linux/arm64`.

## Run

```bash
docker run -d -p 8080:8080 --user "$(id -u):$(id -g)" \
  -e TORBOX_API_KEY=... -e QBT_PASSWORD=choose-one \
  -v "$PWD/data:/data" -v "$PWD/downloads:/downloads" \
  ghcr.io/gauravsuman007/debriddl:latest
```

Create the folders first so they belong to that user. See `docker-compose.yml`
for a compose file. In Sonarr, Radarr and similar, add a **qBittorrent**
download client pointing at this host and port.

## Web UI

Open `http://host:8080/` to set the provider and API key, folders per tag,
concurrency and the other options, and to see and manage torrents. It uses the
same login as the API. Saved options are kept in `DATA_DIR/settings.json`
(readable only by the container user, API keys in plain text) and **override**
the environment variables below. The login, port and `DOWNLOAD_DIR` are set only
by environment variables. The app starts without a key so you can enter it there.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TORBOX_API_KEY`, `REALDEBRID_API_KEY`, `ALLDEBRID_API_KEY`, `DEBRIDLINK_API_KEY` | | Key for your provider |
| `DEBRID_PROVIDER` | the only key set | `torbox`, `realdebrid`, `alldebrid`, `debridlink` |
| `QBT_USERNAME` / `QBT_PASSWORD` | empty | Login for the API (username defaults to `admin`). Leave both empty for no authentication: any login is then accepted. Only do that on a trusted network |
| `DOWNLOAD_DIR` | `/downloads` | Base folder |
| `TAG_PATHS` | | `tag=/path;tag2=/path2`, or JSON |
| `DATA_DIR` | `/data` | Job database |
| `PORT` | `8080` | |
| `CONCURRENCY` | `2` | Torrents downloading to disk at once |
| `POLL_INTERVAL` | `30` | Seconds between provider checks |
| `REMOVE_REMOTE` | `true` | Deleting a torrent also deletes it at the provider |
| `PROXY_URL` | | Proxy for provider API calls (not for file downloads) |
| `TORBOX_MAINTENANCE` | `false` | Riven's housekeeping, which pauses and stops torrents on the account |

## Where files go

1. The save path sent with the request (inside `DOWNLOAD_DIR` or a `TAG_PATHS` folder)
2. The first `TAG_PATHS` rule matching a tag **or category**, in the order written
3. The category's save path, if one was set through the API
4. `DOWNLOAD_DIR/<category, else first tag>`
5. `DOWNLOAD_DIR`

Mount every `TAG_PATHS` folder into the container. The folder is chosen when a
torrent is added; changing tags later does not move files.

## Limits

- Real-Debrid, AllDebrid and Debrid-Link receive only the infohash, as Riven
  does. Trackers are dropped, so private or uncached torrents may never start.
  TorBox receives the `.torrent` file when you upload one or send a link to one,
  but magnets are reduced to the infohash there too.
- Real-Debrid sometimes packs files into one archive; that is reported as an error.
- Only a subset of the qBittorrent Web API is implemented. Ratio and seeding
  values are placeholders.
- A rate-limited (429) download waits ten minutes before retrying.
- Tested against fake provider APIs. Real accounts are only checked for login,
  by the weekly workflow, when the matching repository secret is set.

## Maintenance

The provider clients are verbatim copies from
[Riven](https://github.com/rivenmedia/riven) (TorBox from the
[riven-tpdb](https://github.com/gauravsuman007/riven-tpdb) fork), pinned in
`upstream.json`. Do not edit them; update with:

```bash
python scripts/sync_upstream.py --update && python -m unittest
```

The weekly workflow rebuilds and tests on both architectures, tests the published
image, and opens an issue when the upstream files change. GitHub pauses
scheduled workflows after 60 days without repository activity.

GPL-3.0, like Riven.
