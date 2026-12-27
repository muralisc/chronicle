#!/usr/bin/env python3
"""Offline tool for the viewer's Auto button -- runs on the desktop, where $SOURCE exists.

Reads the Auto on/off choices queued in the viewer from the DB copy that
``sync/sync-converted pull-marks`` rsyncs to M1, and records each one in a sidecar
next to the SOURCE original (``<original>.chronicle.json``, see
``common/auto_look.py``); turning Auto off removes the sidecar. The original itself
is never modified. The converted ``.jpg`` is deleted so the next
``ingest/2encode-images-for-viewing.py`` run regenerates it from the original.

The sidecar is the lasting record: deleting all of footage_converted and
re-running 2encode reproduces every Auto photo.

Safe to rerun: a queued row holds the wanted end state, so one that was already
applied changes nothing and is only passed on to ``clear-ops``.

Nothing is written without ``--yes`` (or an interactive confirmation); use
``--dry-run`` to preview. Stdlib-only.
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
import auto_look


def _expand(value: str) -> Path:
    return Path(value).expanduser()


CONVERTED = _expand(os.environ.get("CONVERTED", "~/data00/footage_converted"))
SOURCE = _expand(os.environ.get("SOURCE", "~/data00/footage"))
MARKS_DB = _expand(os.environ.get("CHRONICLE_MARKS_DB", "~/.cache/chronicle/photoframe.sqlite"))
AUTO_LOG = _expand(os.environ.get("CHRONICLE_AUTO_LOG", "~/chronicle-auto.log"))
AUTO_IDS_FILE = _expand(
    os.environ.get("CHRONICLE_AUTO_IDS_FILE", "~/.cache/chronicle/chronicle-auto-applied-ids.txt")
)

# Same extensions 2encode converts by default.
IMAGE_EXTS = {".heic", ".cr3", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _find_source(rel_path, source_root):
    """The original for a converted rel_path: same dir, same stem (2encode's own
    rule), which leaves sidecars and IMG_1 vs IMG_10 out of it."""
    rel = Path(rel_path)
    src_dir = source_root / rel.parent
    matches = sorted(
        p for p in (src_dir.iterdir() if src_dir.is_dir() else ())
        if p.stem == rel.stem and p.suffix.lower() in IMAGE_EXTS and p.is_file()
    )
    if not matches:
        raise ValueError("no source match")
    if len(matches) > 1:
        raise ValueError("ambiguous source: " + ", ".join(p.name for p in matches))
    return matches[0]


def _pending_from_db(db_path):
    """[(op_id, rel_path, wanted look or None)] for every queued Auto choice."""
    conn = sqlite3.connect(str(db_path))
    try:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(pending_operations)")}
        if "payload" not in columns:
            return []   # DB from a viewer that predates the Auto button
        rows = conn.execute(
            "SELECT po.id, p.rel_path, po.payload FROM pending_operations po "
            "JOIN photos p ON p.id = po.photo_id WHERE po.op = 'auto' ORDER BY p.rel_path"
        ).fetchall()
    finally:
        conn.close()
    return [(op_id, rel, json.loads(payload)) for op_id, rel, payload in rows]


def _build_plan(args):
    """(plan, skipped); plan = (op_id, rel, source, wanted, changed)."""
    plan, skipped = [], []
    for op_id, rel, wanted in _pending_from_db(args.from_db):
        try:
            if wanted is not None:
                auto_look.check(wanted)
            source = _find_source(rel, args.source)
            plan.append((op_id, rel, source, wanted, auto_look.load(source) != wanted))
        except (OSError, ValueError) as e:
            skipped.append((op_id, rel, str(e)))
    return plan, skipped


def _describe(look):
    return "Auto off" if look is None else "Auto on: " + " ".join(f"{k}={v}" for k, v in look.items())


def _print_plan(plan, skipped):
    changes = sum(p[4] for p in plan)
    print(f"{changes} photo(s) to change, {len(plan) - changes} with nothing to do, {len(skipped)} skipped.\n")
    for op_id, rel, source, wanted, changed in plan:
        print(f"{'AUTO  ' if changed else 'DONE  '} {rel}  op={op_id}\n    source: {source}\n    {_describe(wanted)}")
    for op_id, rel, reason in skipped:
        print(f"SKIP   {rel}  op={op_id} -- {reason}")


def cmd_list(args):
    _print_plan(*_build_plan(args))


def cmd_apply(args):
    plan, skipped = _build_plan(args)
    _print_plan(plan, skipped)
    changes = sum(p[4] for p in plan)
    if args.dry_run:
        print("\n[dry-run] nothing written.")
        return
    if changes and not args.yes:
        try:
            input(f"\nPress Enter to update {changes} sidecar(s), Ctrl-C to abort... ")
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            return

    done, failed = [], 0
    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as logf:
        for op_id, rel, source, wanted, changed in plan:
            try:
                if changed:
                    # Converted goes first: if the sidecar write then fails, a
                    # rerun still sees the choice as not applied.
                    (args.converted / rel).unlink(missing_ok=True)
                    auto_look.save(source, wanted)
                    logf.write(f"{_now_iso()}\t{rel}\t{op_id}\t{_describe(wanted)}\n")
                done.append(op_id)
            except OSError as e:
                failed += 1
                print(f"ERROR {rel}: {e}", file=sys.stderr)

    ids_path = Path(args.ids_file)
    ids_path.parent.mkdir(parents=True, exist_ok=True)
    ids_path.write_text("".join(f"{i}\n" for i in done))

    print(f"\n{len(done)} op(s) handled, {failed} failed; ids written to {ids_path}")
    if done:
        print("Next: ingest/2encode-images-for-viewing.py (regenerates the deleted converted files),")
        print("      then sync/sync-converted push, then sync/sync-converted clear-ops.")
    if failed:
        sys.exit(1)


def build_parser():
    p = argparse.ArgumentParser(prog="apply_auto", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--from-db", default=str(MARKS_DB), help="pulled sqlite DB to read (default: %(default)s)")
    p.add_argument("--converted", type=Path, default=CONVERTED, help="desktop $CONVERTED root")
    p.add_argument("--source", type=Path, default=SOURCE, help="desktop $SOURCE root")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("list", help="preview pending Auto choices, no writes")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("apply", help="write or remove sidecars for pending Auto choices")
    sp.add_argument("--dry-run", action="store_true", help="print plan only")
    sp.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    sp.add_argument("--log", default=str(AUTO_LOG), help="append applied choices here")
    sp.add_argument("--ids-file", default=str(AUTO_IDS_FILE),
                    help="write handled pending_operations ids here (overwritten)")
    sp.set_defaults(func=cmd_apply)
    return p


def main():
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
