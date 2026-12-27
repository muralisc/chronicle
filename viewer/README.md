# Photo Frame — "On This Day"

A Raspberry Pi photo frame that shows a rotating subset of downsized photos from
`$CONVERTED`, one per minute, picking a fresh subset every few hours. The subset
favours **this day in prior years**, prefers **never-shown** photos, then the
**least-recently-shown**. You can flag photos for deletion, queue a clockwise
rotation fix (90°/180°/270°), or mark a photo **private** from the screen or
your phone. Delete/rotate are applied later by a separate desktop tool;
private is purely local to the viewer — a private photo is simply excluded
from every future subset selection, permanently, until unmarked.

Note: the slideshow's currently-selected batch of photos above is called the
**subset** (`selector.py`, `/api/subset`, `config.SUBSET_REFRESH_MINS`) — kept
distinct from "rotation", which always means the image-orientation fix below
(`rotate`/`rotate_deg`).

## Design at a glance

- **Datastore:** SQLite via stdlib `sqlite3` (WAL mode), no ORM. Paths are stored
  *relative to* `$CONVERTED` so the same DB/marks resolve on the Pi and the
  desktop even though they mount the tree at different points.
- **Web:** Flask served by `waitress` (the only two dependencies).
- **Frontend:** vanilla HTML/CSS/JS, no build step. Chromium honours EXIF
  orientation, so no image processing is needed.
- **Display:** Chromium `--kiosk` pointed at `http://localhost:5000/slideshow`
  — which also makes the UI reachable from a phone on the same wifi.
- **Routes:** `/` — index page linking to Slideshow and Stats; `/slideshow` —
  the fullscreen kiosk slideshow (moved off `/` so the index page could take
  its place); `/stats` — read-only library/viewing/pending-action counts,
  server-rendered, no JS.

Expected layout of the converted tree (anything else is logged and skipped):

```
$CONVERTED/YYYY/YYYY_MM_DD/[<model-subdir>/]<filename>.jpg
```

## Roles: host and viewer

| Role | Has | Runs |
|------|-----|------|
| **Host** | `$CONVERTED` + the sqlite DB | the web app: `chronicle-viewer.service` |
| **Viewer** | nothing but Chromium | the host's `/slideshow` full screen: `kiosk/chronicle-kiosk` |

One machine can do both, or an always-on server can be the host while a Pi with a
screen is only a viewer. A viewer needs no photos, DB, Python or checkout of this
repo. Marks and rotations made on its screen are saved in the host's DB, like those
made from a phone. Elsewhere in these docs, "the Pi" having the photos or the DB
means the host.

## Pi vs desktop split

| Machine | Has        | Runs                                   |
|---------|------------|----------------------------------------|
| Pi      | `$CONVERTED` only (no `$SOURCE`) | `cli.py index / serve / clear-ops` |
| Desktop | `$SOURCE` + `$CONVERTED`        | `../prune/delete_marked.py`, `../prune/apply_rotations.py`, `../sync/sync-converted` |

The Pi only writes delete-marks and pending operations (currently: rotate
fixes) into its own sqlite DB — it never runs the extraction. From the
desktop, `sync/sync-converted pull-marks` just rsyncs a copy of the Pi's DB to
M1; `prune/delete_marked.py` reads the marked rows straight from that copy (no
marks file, no remote CLI) and `purge` removes the **source originals** only.
The converted copies are reconciled by `prune/3prune-orphaned-converted.py`
and propagated to the Pi by the next `sync/sync-converted push` (whose `rsync
--delete` drops them and reindexes the Pi). See the top-level `../README.md`
for the full pipeline.

**Rotate fixes** follow a parallel path: tapping a rotate button in the
slideshow (`POST /api/rotate/<id>` with `{"deg": 90|180|270}`) queues a row in
a `pending_operations` table in the same DB (cumulative — each tap adds
another op; net rotation is the sum mod 360, shown instantly via a CSS
transform client-side). `prune/apply_rotations.py` reads that same pulled DB
copy, composes the net rotation with the SOURCE original's existing EXIF
`Orientation` tag (metadata-only, lossless, works across JPEG/HEIC/RAW), and
deletes the stale converted `.jpg` so the next `ingest/2encode-images-for-viewing.py`
run regenerates it. Unlike deletion, this is a **round trip**: after the
regenerated file is pushed to the Pi, `sync/sync-converted clear-ops` SSHes in
and runs `cli.py clear-ops` to delete the now-applied `pending_operations`
rows from the Pi's *live* DB (M1 never writes into that DB directly — only
the Pi's own Flask app and `cli.py` do). Run `clear-ops` only after the push
has actually delivered the rotated file, never before.

**Auto** takes the same round trip. The button measures the photo and picks levels
(removes haze), a midtone lift (up to +45%, for dark photos) and a colour boost (up to
+25%, for muted photos). Tap again to turn it off. **Auto set** does this for every
photo in the current set, each measured separately; once all are on, it turns all off.

The change shows straight away, as a browser filter. On the desktop,
`prune/apply_auto.py` stores the numbers in a sidecar next to the original
(`IMG_1907.CR3.chronicle.json`) and `2encode` bakes them in. Turning Auto off after
that only shows at the next sync, since the host has no unadjusted copy.

## Configuration (environment variables, with defaults)

| Var | Default | Meaning |
|-----|---------|---------|
| `CONVERTED` | `~/data00/footage_converted` | downsized images root |
| `SOURCE` | `~/data00/footage` | originals (desktop only) |
| `PHOTOFRAME_DB` | `~/photoframe.sqlite` | database (display history + delete marks + pending operations) |
| `PHOTOFRAME_PORT` | `5000` | web port |
| `PHOTOFRAME_N` | `10` | photos per subset (`n`) |
| `PHOTOFRAME_X_MINS` | `180` | minutes before a new subset (`x`) |
| `PHOTOFRAME_WINDOW_DAYS` | `3` | ± days around today |
| `PHOTOFRAME_SLIDE_SECONDS` | `60` | per-photo dwell |
| `PHOTOFRAME_LOG` | `~/photoframe.log` | rotating app log (indexing, selection, marks) |

## Usage

```bash
python -m venv env && ./env/bin/pip install -r requirements.txt

# Pi (or dev): build the index, then serve
CONVERTED=~/data00/footage_converted ./env/bin/python cli.py index
./env/bin/python cli.py serve            # http://<host>:5000

# Inspect a selection without serving (optionally pretend it's another day)
./env/bin/python cli.py select --n 10 --date 2026-06-26

# M1-invoked over ssh by ../sync/sync-converted clear-ops -- not run manually
./env/bin/python cli.py clear-ops --ids-file /path/to/ids
```

The marks-pull and source deletion run on the desktop from the `prune/` and
`sync/` stages — see `../prune/README.md` and the top-level `../README.md`.

## Deploy

### Host (systemd user unit)

`chronicle-viewer.service` runs the web app in the background — install it on
the host (adjust `Environment=CONVERTED=` first if this host's mount
differs from the `~/data00/footage_converted` default):

```bash
mkdir -p ~/.config/systemd/user
cp systemd/chronicle-viewer.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now chronicle-viewer.service
loginctl enable-linger "$USER"   # so it runs without an active login
```

### Viewer (desktop autostart)

`kiosk/chronicle-kiosk` waits for the host to answer, then opens the slideshow full
screen. It starts with the desktop, so the machine needs a desktop and automatic
login. On Raspberry Pi OS Lite, add the Raspberry Pi desktop first:

```bash
sudo apt install --no-install-recommends rpd-wayland-core lightdm chromium curl
sudo raspi-config    # System Options: boot to the desktop, with automatic login
```

Then copy the two files from `kiosk/` to the viewer and, from the folder they are in:

```bash
install -D -m 755 chronicle-kiosk ~/.local/bin/chronicle-kiosk
install -D -m 644 chronicle-kiosk.desktop ~/.config/autostart/chronicle-kiosk.desktop
echo 'CHRONICLE_URL=http://<host>:5000/slideshow' > ~/.config/chronicle-kiosk.conf
```

It starts at the next login. Without the `.conf` file it opens
`http://localhost:5000/slideshow`, for a machine that is both host and viewer.
Alt+F4 closes the slideshow and leaves the desktop; `pkill -x chronicle-kiosk` does
the same over ssh.

### Host and viewer on one machine with a desktop

`photoframe-kiosk.service` launches Chromium in an existing graphical session once
the local web app answers (it depends on `chronicle-viewer.service` by name, so
install that first):

```bash
cp systemd/photoframe-kiosk.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now photoframe-kiosk.service
loginctl enable-linger "$USER"   # so the units run without an active login
```

The timer in [`pi5-rtc-sleep`](https://github.com/muralisc/pi5-rtc-sleep) (formerly
`raspberrypi-rtc`) governs the Pi's on/off hours, so no sleep logic lives here.
From midnight to 19:30 it halts the Pi every 30 minutes and wakes it 10 minutes
later. From 20:00 to midnight the Pi stays on. It needs a Pi 5, for the built-in
clock that can wake it.

## Icon

`static/icon.svg` is the master app icon. After editing it, run
`./export-icons.sh` (needs ffmpeg with librsvg) to regenerate `icon.png` (512),
`icon-192.png`, `apple-touch-icon.png` (180) and `favicon.ico` (16/32/48).
