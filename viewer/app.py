"""Flask web app: fullscreen slideshow + mark-for-delete API.

Runs on the Pi (Chromium kiosk) and is reachable from a phone on the same wifi.
Only ``$CONVERTED`` and the SQLite DB are needed here -- no ``$SOURCE``.
"""

import logging
import os
from datetime import date, datetime, timedelta

from flask import Flask, abort, g, jsonify, render_template, request, send_file

from photoframe import config, db, indexer, logging_setup, selector

# Configure logging however the app is launched (waitress, flask dev server, …).
logging_setup.setup_logging(config.LOG_FILE)
log = logging.getLogger(__name__)

app = Flask(__name__)

# Ensure the schema exists once at import time.
db.init_schema(db.connect(config.DB_PATH))


def _get_conn():
    """One SQLite connection per request thread (WAL handles concurrency)."""
    if "conn" not in g:
        g.conn = db.connect(config.DB_PATH)
        g.conn.execute("PRAGMA busy_timeout=5000;")
    return g.conn


@app.teardown_appcontext
def _close_conn(exc):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def _photo_url(row):
    # Versioned by mtime, so a page that stays open for weeks (the kiosk) picks up
    # a re-encoded file instead of reusing the image it already has in memory.
    try:
        version = (config.CONVERTED / row["rel_path"]).stat().st_mtime_ns
    except OSError:
        version = 0
    return f"/photo/{row['id']}?v={version}"


def _subset_payload(conn, rows):
    today_year = date.today().year
    ids = [r["id"] for r in rows]
    net = db.pending_rotate_degrees(conn, ids)
    auto = db.auto_states(conn, ids)
    payload = []
    for r in rows:
        photo_year = int(r["photo_date"][:4])
        payload.append(
            {
                "id": r["id"],
                "url": _photo_url(r),
                "date": r["photo_date"],
                "years_ago": today_year - photo_year,
                "rel_path": r["rel_path"],
                "marked": bool(r["marked_for_delete"]),
                "rotate_deg": net.get(r["id"], 0),
                "private": bool(r["is_private"]),
                **auto[r["id"]],
            }
        )
    return payload


def _subset_meta_payload(conn):
    """subset_meta() plus next_refresh_at, the ISO timestamp of the next
    scheduled reselection (None if no subset has been selected yet)."""
    meta = selector.subset_meta(conn)
    next_refresh_at = None
    if meta["selected_at"]:
        next_refresh_at = (
            datetime.fromisoformat(meta["selected_at"])
            + timedelta(minutes=config.SUBSET_REFRESH_MINS)
        ).isoformat(timespec="seconds")
    return {**meta, "next_refresh_at": next_refresh_at}


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/favicon.ico")
def favicon():
    # Browsers and dashboards (e.g. Homepage) probe this path by default.
    return send_file(os.path.join(app.static_folder, "favicon.ico"), mimetype="image/vnd.microsoft.icon")


@app.route("/slideshow")
def slideshow_page():
    return render_template("slideshow.html", slide_seconds=config.SLIDE_SECONDS)


@app.route("/stats")
def stats_page():
    return render_template("stats.html", stats=db.get_stats(_get_conn()))


@app.route("/api/subset")
def api_subset():
    conn = _get_conn()
    rows = selector.ensure_subset(
        conn, config.SUBSET_SIZE, config.WINDOW_DAYS, config.SUBSET_REFRESH_MINS
    )
    return jsonify({"photos": _subset_payload(conn, rows), **_subset_meta_payload(conn)})


@app.route("/api/subset/reselect", methods=["POST"])
def api_reselect():
    conn = _get_conn()
    log.info("on-demand reselection requested")
    rows = selector.select_subset(conn, config.SUBSET_SIZE, config.WINDOW_DAYS)
    return jsonify({"photos": _subset_payload(conn, rows), **_subset_meta_payload(conn)})


@app.route("/photo/<int:photo_id>")
def photo(photo_id):
    row = db.get_photo(_get_conn(), photo_id)
    if row is None:
        log.warning("photo %s not in database", photo_id)
        abort(404)
    path = config.CONVERTED / row["rel_path"]
    if not path.exists():
        log.warning("photo %s file missing on disk: %s", photo_id, path)
        abort(404)
    return send_file(path)


_VALID_ROTATE_DEGREES = {90, 180, 270}


@app.route("/api/rotate/<int:photo_id>", methods=["POST"])
def api_rotate(photo_id):
    body = request.get_json(silent=True) or {}
    deg = body.get("deg")
    if deg not in _VALID_ROTATE_DEGREES:
        abort(400)
    try:
        net = db.queue_rotate_op(_get_conn(), photo_id, deg)
    except KeyError:
        log.warning("rotate requested for unknown photo %s", photo_id)
        abort(404)
    log.info("photo %s queued rotate +%s deg (net now %s)", photo_id, deg, net)
    return jsonify({"id": photo_id, "rotate_deg": net})


@app.route("/api/auto/<int:photo_id>", methods=["POST"])
def api_auto(photo_id):
    """Body: {"auto": {recipe, black, white, gamma, saturation}} or {"auto": null} for off."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "auto" not in body:
        abort(400)
    try:
        look = None if body["auto"] is None else db.parse_auto(body["auto"])
        state = db.queue_auto_op(_get_conn(), photo_id, look)
    except ValueError as e:
        log.warning("bad auto look for photo %s: %s", photo_id, e)
        abort(400)
    except KeyError:
        log.warning("auto requested for unknown photo %s", photo_id)
        abort(404)
    log.info("photo %s auto now %s", photo_id, look or "off")
    return jsonify({"id": photo_id, **state})


@app.route("/api/mark/<int:photo_id>", methods=["POST"])
def api_mark(photo_id):
    try:
        new_state = db.toggle_mark(_get_conn(), photo_id)
    except KeyError:
        log.warning("mark requested for unknown photo %s", photo_id)
        abort(404)
    log.info("photo %s mark %s", photo_id, "set" if new_state else "cleared")
    return jsonify({"id": photo_id, "marked": new_state})


@app.route("/api/private/<int:photo_id>", methods=["POST"])
def api_private(photo_id):
    try:
        new_state = db.toggle_private(_get_conn(), photo_id)
    except KeyError:
        log.warning("private toggle requested for unknown photo %s", photo_id)
        abort(404)
    log.info("photo %s private %s", photo_id, "set" if new_state else "cleared")
    return jsonify({"id": photo_id, "private": new_state})


def main():
    """Serve via waitress (production) for ``cli.py serve``."""
    from waitress import serve

    # Index once at startup so a fresh DB is populated.
    startup_conn = db.connect(config.DB_PATH)
    db.init_schema(startup_conn)
    stats = indexer.index(startup_conn, config.CONVERTED, config.INDEX_ERROR_LOG)
    startup_conn.close()
    print(f"[photoframe] index: {stats}")
    print(f"[photoframe] serving on http://{config.HOST}:{config.PORT}")
    log.info("serving on http://%s:%s", config.HOST, config.PORT)
    serve(app, host=config.HOST, port=config.PORT)


if __name__ == "__main__":
    main()
