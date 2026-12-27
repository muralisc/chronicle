"""SQLite layer (stdlib ``sqlite3``, no ORM).

The only persistent state is per-photo display history plus delete marks. Paths
are stored *relative to* ``$CONVERTED`` so the same database resolves on the Pi
and on the desktop even though they mount the converted tree at different points.
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    id                INTEGER PRIMARY KEY,
    rel_path          TEXT UNIQUE NOT NULL,
    photo_date        TEXT NOT NULL,          -- 'YYYY-MM-DD'
    added_ts          TEXT NOT NULL,
    last_displayed    TEXT,                   -- NULL = never shown
    display_count     INTEGER NOT NULL DEFAULT 0,
    marked_for_delete INTEGER NOT NULL DEFAULT 0,
    marked_ts         TEXT,
    is_private        INTEGER NOT NULL DEFAULT 0,
    private_ts        TEXT,
    auto_applied      TEXT                    -- JSON look baked into the converted file
);

CREATE TABLE IF NOT EXISTS subset (
    photo_id    INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    selected_at TEXT NOT NULL
);

-- Single-row (id = 1) summary of the active subset's selection window.
CREATE TABLE IF NOT EXISTS subset_meta (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    window_days INTEGER NOT NULL,
    available   INTEGER NOT NULL,   -- non-deleted photos in the window
    viewed      INTEGER NOT NULL,   -- of those, how many have been shown
    selected_at TEXT NOT NULL
);

-- Operations queued by the viewer (e.g. rotate fixes) for M1 to apply to the
-- SOURCE original later. AUTOINCREMENT so ids are never reused: M1 references
-- specific row ids from a stale pulled-DB snapshot to clear them afterwards.
CREATE TABLE IF NOT EXISTS pending_operations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id   INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    op         TEXT NOT NULL,          -- 'rotate_90' | 'rotate_180' | 'rotate_270' | 'auto'
    created_ts TEXT NOT NULL,
    payload    TEXT                    -- 'auto' only: JSON look, or null for off
);

CREATE INDEX IF NOT EXISTS idx_photos_date ON photos(photo_date);
CREATE INDEX IF NOT EXISTS idx_photos_last_displayed ON photos(last_displayed);
CREATE INDEX IF NOT EXISTS idx_pending_operations_photo ON pending_operations(photo_id);
"""

_ROTATE_DEGREES = (90, 180, 270)

# The Auto look: name -> (min, max). Keep in sync with common/auto_look.py (M1).
AUTO_RANGES = {"black": (0.0, 0.4), "white": (0.6, 1.0), "gamma": (0.4, 2.5), "saturation": (0.0, 2.5)}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the database in WAL mode with row access by name."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Columns added for the Auto look; older DBs lack them.
    for table, column in (("pending_operations", "payload"), ("photos", "auto_applied")):
        if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    conn.commit()


def get_photo(conn: sqlite3.Connection, photo_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()


def toggle_mark(conn: sqlite3.Connection, photo_id: int) -> bool:
    """Flip ``marked_for_delete`` for a photo. Returns the new state."""
    row = get_photo(conn, photo_id)
    if row is None:
        raise KeyError(f"no photo with id {photo_id}")
    new_state = 0 if row["marked_for_delete"] else 1
    conn.execute(
        "UPDATE photos SET marked_for_delete = ?, marked_ts = ? WHERE id = ?",
        (new_state, now_iso() if new_state else None, photo_id),
    )
    conn.commit()
    return bool(new_state)


def toggle_private(conn: sqlite3.Connection, photo_id: int) -> bool:
    """Flip ``is_private`` for a photo. Returns the new state."""
    row = get_photo(conn, photo_id)
    if row is None:
        raise KeyError(f"no photo with id {photo_id}")
    new_state = 0 if row["is_private"] else 1
    conn.execute(
        "UPDATE photos SET is_private = ?, private_ts = ? WHERE id = ?",
        (new_state, now_iso() if new_state else None, photo_id),
    )
    conn.commit()
    return bool(new_state)


def queue_rotate_op(conn: sqlite3.Connection, photo_id: int, degrees: int) -> int:
    """Queue a pending clockwise-rotation op. Returns the photo's new net
    pending rotation (0/90/180/270), i.e. the sum of all its pending rotate
    ops mod 360, for immediate UI feedback."""
    if degrees not in _ROTATE_DEGREES:
        raise ValueError(f"degrees must be one of {_ROTATE_DEGREES}, got {degrees}")
    if get_photo(conn, photo_id) is None:
        raise KeyError(f"no photo with id {photo_id}")
    conn.execute(
        "INSERT INTO pending_operations (photo_id, op, created_ts) VALUES (?, ?, ?)",
        (photo_id, f"rotate_{degrees}", now_iso()),
    )
    conn.commit()
    return pending_rotate_degrees(conn, [photo_id]).get(photo_id, 0)


def pending_rotate_degrees(conn: sqlite3.Connection, photo_ids: list[int]) -> dict[int, int]:
    """Bulk net pending clockwise rotation (mod 360) per photo id. A photo id
    absent from the returned dict has no pending rotation (net 0)."""
    if not photo_ids:
        return {}
    placeholders = ",".join("?" * len(photo_ids))
    rows = conn.execute(
        f"SELECT photo_id, op FROM pending_operations "
        f"WHERE photo_id IN ({placeholders}) AND op LIKE 'rotate_%'",
        photo_ids,
    ).fetchall()
    totals: dict[int, int] = {}
    for r in rows:
        deg = int(r["op"].removeprefix("rotate_"))
        totals[r["photo_id"]] = (totals.get(r["photo_id"], 0) + deg) % 360
    return totals


def parse_auto(raw) -> dict:
    """Validate a look from the client; raises ValueError."""
    if not isinstance(raw, dict) or set(raw) != {"recipe", *AUTO_RANGES}:
        raise ValueError(f"expected exactly recipe, {', '.join(AUTO_RANGES)}")
    if not isinstance(raw["recipe"], str) or not 0 < len(raw["recipe"]) <= 40:
        raise ValueError("recipe must be a short string")
    for name, (lo, hi) in AUTO_RANGES.items():
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"{name} must be a number in {lo}..{hi}")
    return raw


def queue_auto_op(conn: sqlite3.Connection, photo_id: int, look: dict | None) -> dict:
    """Queue the wanted Auto look (None = off), replacing any choice still pending.

    The row is the wanted end state, not a change, and "off" is queued even for a
    photo that never had Auto delivered: M1 may already have pulled the "on".
    Returns the photo's new state, as auto_states() does."""
    if get_photo(conn, photo_id) is None:
        raise KeyError(f"no photo with id {photo_id}")
    conn.execute("DELETE FROM pending_operations WHERE photo_id = ? AND op = 'auto'", (photo_id,))
    conn.execute(
        "INSERT INTO pending_operations (photo_id, op, created_ts, payload) VALUES (?, 'auto', ?, ?)",
        (photo_id, now_iso(), json.dumps(look)),
    )
    conn.commit()
    return auto_states(conn, [photo_id])[photo_id]


def auto_states(conn: sqlite3.Connection, photo_ids: list[int]) -> dict[int, dict]:
    """{photo_id: {"auto": wanted look | None, "auto_baked": look in the file | None}}."""
    if not photo_ids:
        return {}
    placeholders = ",".join("?" * len(photo_ids))
    rows = conn.execute(
        "SELECT p.id, p.auto_applied, po.id AS op_id, po.payload FROM photos p "
        "LEFT JOIN pending_operations po ON po.photo_id = p.id AND po.op = 'auto' "
        f"WHERE p.id IN ({placeholders})",
        photo_ids,
    ).fetchall()
    out = {}
    for r in rows:
        baked = json.loads(r["auto_applied"]) if r["auto_applied"] else None
        wanted = json.loads(r["payload"]) if r["op_id"] is not None else baked
        out[r["id"]] = {"auto": wanted, "auto_baked": baked}
    return out


def clear_pending_operations(conn: sqlite3.Connection, op_ids: list[int]) -> int:
    """Delete specific pending_operations rows by id. Returns rows actually
    deleted -- fewer than requested is not an error (a row may already be gone)."""
    if not op_ids:
        return 0
    placeholders = ",".join("?" * len(op_ids))
    # A cleared Auto choice has been delivered: remember what the file now contains.
    for r in conn.execute(
        f"SELECT photo_id, payload FROM pending_operations WHERE op = 'auto' AND id IN ({placeholders})",
        op_ids,
    ).fetchall():
        look = None if r["payload"] == "null" else r["payload"]
        conn.execute("UPDATE photos SET auto_applied = ? WHERE id = ?", (look, r["photo_id"]))
    cur = conn.execute(f"DELETE FROM pending_operations WHERE id IN ({placeholders})", op_ids)
    conn.commit()
    return cur.rowcount


def record_displayed(conn: sqlite3.Connection, photo_ids: list[int]) -> None:
    """Mark a set of photos as shown now (advances them to the back of the queue)."""
    if not photo_ids:
        return
    ts = now_iso()
    conn.executemany(
        "UPDATE photos SET last_displayed = ?, display_count = display_count + 1 "
        "WHERE id = ?",
        [(ts, pid) for pid in photo_ids],
    )
    conn.commit()


def marked_rel_paths(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT rel_path FROM photos WHERE marked_for_delete = 1 ORDER BY rel_path"
    ).fetchall()
    return [r["rel_path"] for r in rows]


RECENT_ACTIVE_DAYS = 4


def get_stats(conn: sqlite3.Connection) -> dict:
    """Aggregate library/viewing/pending-action counts for the stats page."""
    total = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    earliest, latest = conn.execute(
        "SELECT MIN(photo_date), MAX(photo_date) FROM photos"
    ).fetchone()
    by_year = conn.execute(
        "SELECT substr(photo_date, 1, 4) AS year, COUNT(*) AS n FROM photos "
        "GROUP BY year ORDER BY year"
    ).fetchall()
    never_shown = conn.execute(
        "SELECT COUNT(*) FROM photos WHERE last_displayed IS NULL"
    ).fetchone()[0]
    total_displays = conn.execute(
        "SELECT COALESCE(SUM(display_count), 0) FROM photos"
    ).fetchone()[0]
    # Photos shown over the last N "active" days (days on which at least one
    # photo was shown), per day. Only last_displayed is stored, so a photo shown
    # on several of those days counts once, on the latest; the total is exact.
    recent_by_day = conn.execute(
        "SELECT substr(last_displayed, 1, 10) AS d, COUNT(*) AS n FROM photos "
        "WHERE last_displayed IS NOT NULL GROUP BY d ORDER BY d DESC LIMIT ?",
        (RECENT_ACTIVE_DAYS,),
    ).fetchall()
    marked_for_delete = conn.execute(
        "SELECT COUNT(*) FROM photos WHERE marked_for_delete = 1"
    ).fetchone()[0]
    private = conn.execute("SELECT COUNT(*) FROM photos WHERE is_private = 1").fetchone()[0]
    pending_rotate_ops = conn.execute(
        "SELECT COUNT(*) FROM pending_operations WHERE op LIKE 'rotate_%'"
    ).fetchone()[0]
    pending_rotate_photos = conn.execute(
        "SELECT COUNT(DISTINCT photo_id) FROM pending_operations WHERE op LIKE 'rotate_%'"
    ).fetchone()[0]
    return {
        "total": total,
        "earliest": earliest,
        "latest": latest,
        "by_year": [(r["year"], r["n"]) for r in by_year],
        "never_shown": never_shown,
        "shown": total - never_shown,
        "total_displays": total_displays,
        "recent_active_days": RECENT_ACTIVE_DAYS,
        "recent_by_day": [(r["d"], r["n"]) for r in recent_by_day],
        "recent_shown": sum(r["n"] for r in recent_by_day),
        "marked_for_delete": marked_for_delete,
        "private": private,
        "pending_rotate_ops": pending_rotate_ops,
        "pending_rotate_photos": pending_rotate_photos,
        "auto_delivered": conn.execute(
            "SELECT COUNT(*) FROM photos WHERE auto_applied IS NOT NULL"
        ).fetchone()[0],
        "auto_pending": conn.execute(
            "SELECT COUNT(*) FROM pending_operations WHERE op = 'auto'"
        ).fetchone()[0],
    }
