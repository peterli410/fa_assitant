# NAS To TV Over DLNA

`nas_dlna_mcp_server.py` can run standalone or as an MCP server started by the
agent manager. The MCP client's LLM is the AI agent: it interprets
natural-language requests using the server instructions, tools and
`show_media_on_tv` prompt. There is no embedded second LLM, API key, media
server, image analysis, thumbnail generation or transcoding.

```text
User -> AI MCP client -> MCP server -> TV (SSDP / AVTransport SOAP)
                            |
                            +-> NAS read-only mount (directory/stat metadata)
                            +-> local SQLite metadata index

TV -------------------------> NAS HTTP(S) media endpoint (media bytes)
```

## Prerequisites

- Python 3.11 or newer. Install only this server's dependencies if you do not
  need the voice assistant's full environment:

  ```powershell
  python -m pip install mcp==2.3.0 async-upnp-client==0.49.0 tzdata==2026.5
  ```

- A NAS share mounted read-only through the OS: for example
  `\\192.168.1.20\photos` on Windows, or `/mnt/nas/photos` on Linux. Configure
  share authentication in the OS, not MCP tool arguments. The server process
  needs directory-list/stat access. Ensure the mount is healthy before scanning;
  an unmounted Linux directory can appear empty rather than report an error.
- An existing HTTP(S) endpoint **on the NAS** serving the same directory with
  the same relative paths. SMB/NFS paths are not playable DLNA URIs. Enable a
  static/media HTTP service on the NAS if it does not already have one. NAS
  DLNA servers that expose opaque resource IDs rather than a matching directory
  URL are not supported by this filesystem-to-HTTP mapping implementation.
- The TV must reach that NAS URL directly, without browser login, cookies or
  custom authorization headers. Do not use `localhost`, a URL on the MCP host,
  or a share URL such as `smb://...`. Credentials, queries and fragments are
  rejected in the base URL. HTTPS must have a certificate trusted by the TV;
  many renderers work best with ordinary HTTP on a trusted private LAN.
- Enable the TV's DLNA **renderer/remote playback** mode and approve LAN remote
  control if prompted. DLNA browsing alone, Chromecast, AirPlay and Miracast
  are not equivalent to an AVTransport renderer. Codec/image format support
  depends on the TV. HEIC, WebP, MKV and particular video codecs may be indexed
  but not renderable; there is deliberately no conversion fallback.
- MCP host, NAS and TV should be on the same trusted LAN. Allow SSDP multicast
  `239.255.255.250:1900/UDP`, TV control traffic and TV-to-NAS HTTP access. Guest
  Wi-Fi isolation, VPN routing and multicast-blocking VLANs can prevent discovery.
  Discovery currently uses IPv4. With multiple interfaces specify the MCP
  machine's LAN IPv4 using `--source-ip`.

Mapping example:

```text
NAS root:       \\192.168.1.20\photos
HTTP base:      http://192.168.1.20:8080/photos/
Indexed file:   Family trip/2026-10-20 #1.jpg
TV receives:    http://192.168.1.20:8080/photos/Family%20trip/2026-10-20%20%231.jpg
```

The server uses `stat` metadata, never opens the media file, and never checks
that HTTP media URL by downloading it. Check NAS URL reachability independently
from the TV. The NAS must provide suitable MIME types and byte-range support
for video seeking. URL mappings are a trusted administrator setting.

## Configure MCP

The project `config.yaml` includes an `mcp.servers.nas_dlna` example, which the
agent manager starts with its other MCP servers. Replace its NAS root, HTTP
base URL, and source IP with values for your network. The standalone client
configuration below is an alternative when not using the agent manager.

Example local stdio client configuration, replacing addresses and paths with
your own values:

```json
{
  "mcpServers": {
    "nas-tv": {
      "command": "C:/project/100_research/fa_assitant/.venv/Scripts/python.exe",
      "args": [
        "C:/project/100_research/fa_assitant/nas_dlna_mcp_server.py",
        "--nas-root", "\\\\192.168.1.20\\photos",
        "--nas-base-url", "http://192.168.1.20:8080/photos/",
        "--database", "C:/project/100_research/fa_assitant/nas_media_index.sqlite3",
        "--timezone", "Asia/Shanghai",
        "--source-ip", "192.168.1.10"
      ]
    }
  }
}
```

Alternatively start loopback Streamable HTTP MCP:

```powershell
python nas_dlna_mcp_server.py --nas-root "\\192.168.1.20\photos" --nas-base-url "http://192.168.1.20:8080/photos/" --timezone Asia/Shanghai --transport streamable-http --port 8004
```

Connect the MCP client to `http://127.0.0.1:8004/mcp`. This is a protocol
endpoint, not a web UI. Stdio is also a protocol stream, not an interactive
command prompt. Neither mode starts a media HTTP server. HTTP MCP binds only
to loopback and has no authentication; do not expose it publicly. DLNA itself
has no authentication. Use only on a trusted LAN; SSDP device descriptions are
not a security trust boundary. Discovery accepts private/link-local IP device
locations, not arbitrary URLs supplied by a model.

The NAS MCP server uses DEBUG logging. Logs go to stderr, keeping stdout
reserved for the stdio MCP protocol.

## Tools

| Tool | Purpose |
| --- | --- |
| `get_media_context` | Current time, index readiness, refresh status/error/result and last scan |
| `refresh_media_index` | Request a recursive background refresh; returns immediately |
| `discover_tvs` | SSDP discovery, renderer IDs/names and supported actions |
| `search_media` | Filename or directory-name prefix, image/video type, dates, sort and pagination |
| `cast_media` | Direct NAS URI handoff, ordered queue, optional timed photo slideshow |
| `control_tv` | `next`, `previous`, `pause`, `play`, `stop`, `status` |

The server starts a recursive background refresh at every startup without
waiting for the scan. Searches remain available using the last completed
index. Separate SQLite reader/writer connections and WAL mode keep searches
responsive; updates and deletions become visible together only after a
successful scan commits.

Use `get_media_context` to check `index_ready`, `refresh_status` (`idle`,
`running`, `completed`, `failed`, or `cancelled`), `refresh_error`, and
`refresh_result` (added/updated/unchanged/removed counts on completion).
Before the first successful scan, `index_ready` is false and searches return
an explicit not-ready error rather than an empty-library result. After a
successful empty scan, the index is ready even if its count is zero.
Refresh errors are logged to stderr and reported in the context; they preserve
the previous index and do not stop the server.

Mount the NAS before starting the server. Refresh after subsequent NAS changes
with `refresh_media_index`, which returns refresh status immediately.
Repeated requests during a scan reuse that scan rather than starting another.
Check context later for completion instead of waiting on the refresh tool.
On shutdown, scanning is stopped between filesystem operations, pending changes
are rolled back, and the worker is joined before closing the database. A blocked
SMB filesystem operation must return before shutdown can finish.

There is no automatic retry after failure;
there is no filesystem watcher or periodic scan. SQLite stores only paths,
names, MIME types inferred from extensions, sizes and filesystem timestamps.
Filename keys, directory-name keys, type and date columns have database indexes.
Search with `filename_prefix` to match filenames or `directory_prefix` to match
any ancestor directory name; Chinese names are supported with Unicode-aware
case folding. When both prefixes are supplied, either may match. These are
prefix searches, not semantic search or arbitrary substring matching. Existing
indexes are migrated to include directory names on first startup after upgrading.
Scans are transactional, skip symlinks and avoid rewriting
unchanged records. A failed scan retains the previous index. Scanning still
visits directory entries to discover changed files. Search uses SQLite, not a
fresh NAS traversal. Keep the SQLite database on a local disk, outside the NAS
share, and use one server process per database. A database is bound to its NAS
root; use a different database when changing roots. Renames change media IDs.

For example, to find photos in folders whose names start with `春节`, call
`search_media` with:

```json
{
  "directory_prefix": "春节",
  "media_type": "image"
}
```

### NAS root mismatch on Linux

If startup reports that the database belongs to a different NAS root, do not
edit the database's saved root. Restore the original `--nas-root`, or select a
new local `--database` path; the index is populated in the background at startup.
The old database can be kept unchanged.

Windows UNC paths such as `\\192.168.0.200\share\photo` are not mounted NAS
directories on Linux. Mount the SMB share first, then configure `--nas-root`
with its local mount path. For example, with `mount.cifs` installed:

```bash
sudo mkdir -p /mnt/nas-photo
sudo mount -t cifs //192.168.0.200/share /mnt/nas-photo \
  -o ro,vers=3.0,username=YOUR_NAS_USERNAME,prefixpath=photo
findmnt /mnt/nas-photo
ls /mnt/nas-photo
```

Replace the username with your NAS account; let the mount command prompt for
the password instead of putting it in the command line or project configuration.
This mounts only the share's `photo` subdirectory at `/mnt/nas-photo`. Use that
directory as `--nas-root` and a new database such as
`nas_media_photo_index.sqlite3`. Confirm the assistant's OS user has directory
listing access and that `--nas-base-url` serves the same photo directory.
The example mount does not survive a reboot; configure an OS-managed mount
before enabling automatic assistant startup.

## Natural-Language Date Workflow

For "Please show the images from October 20, 2026 on the living room TV":

1. Call `get_media_context`, then `refresh_media_index` if needed.
2. Clarify whether the day means filesystem creation time, modification time,
   or a date embedded in filenames. Neither filesystem timestamp proves when
   a photo was taken. Copies/downloads can change those timestamps.
3. Call `discover_tvs`, selecting the living room's returned `tv_id`; ask the
   user if TV selection is ambiguous.
4. For modification time, call `search_media` with:

   ```json
   {
     "media_type": "image",
     "start_date": "2026-10-20",
     "end_date": "2026-10-20",
     "date_field": "modified",
     "sort_by": "name",
     "limit": 200
   }
   ```

5. Call `cast_media` with that TV ID, the returned media IDs in the desired
   order, and `slide_seconds: 10` for a slideshow. Each transition sends
   `SetAVTransportURI` with DIDL-Lite metadata followed by `Play`. The TV fetches
   the NAS URL directly. If there are more than 200 matches, disclose this and
   let the user select a subset or later batch; queues are limited to 200.
6. Call `control_tv` with `command: "status"` to query `GetTransportInfo`.
   Commands being accepted does not prove a visible image or successful decode.

Date bounds are inclusive calendar dates in `--timezone` (UTC by default),
implemented as start-of-day through, but not including, the next day's start.
For `date_field: "created"`, Windows creation time or filesystem birth time is
used. On filesystems without a birth timestamp, `created_at` is null and cannot
match a creation-date filter; Unix ctime is **not** used as a creation date.
No EXIF/capture date is read. If names start with a date, use
`filename_prefix: "2026-10-20"` instead of pretending it is a capture timestamp.

Photo slideshows run once in order and leave the final photo on screen. Video
queues do not automatically advance at completion; use next/previous, or cast
one video at a time. Pause, stop or manual navigation cancels the slideshow
timer; play resumes the current media only. To restart a timer, cast again.
Queues and discovered TV IDs are in memory, not persisted. Server shutdown
cancels timers but does not stop the TV's existing playback. No service is
installed, firewall modified, NAS mounted or TV controlled just by installing
these files.

## Verification

```powershell
python -m unittest discover -s test -p test_nas_media_service.py -v
python -m unittest discover -s test -p "*dlna*.py" -v
```

Tests use temporary metadata libraries, mocked SSDP, a local simulated UPnP TV
with real description XML/SOAP requests, and a real stdio MCP subprocess. They
check metadata-only reads, URL escaping, date boundaries, unknown creation time,
incremental updates, rollback on scan failure, index restart, discovery,
AVTransport handoff, queue/slideshow behavior and MCP schemas/errors. They do
not establish real NAS reachability, LAN multicast behavior or TV compatibility.
Complete a hardware check with your NAS URL and TV before relying on playback.