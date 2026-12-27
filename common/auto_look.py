"""The "Auto" look, kept in a sidecar next to the SOURCE original.

``IMG_1907.CR3`` -> ``IMG_1907.CR3.chronicle.json``::

    {"version": 1, "auto": {"recipe": "auto-1", "black": 0.01, "white": 0.97,
                            "gamma": 1.45, "saturation": 1.2}}

The viewer measures the photo and picks the numbers (measureAuto() in
viewer/static/slideshow.js); they are stored, not recomputed, so a re-encode
always gives the same result. ``recipe`` names the version of that measurement.
Written by prune/apply_auto.py, read by ingest/2encode-images-for-viewing.py.
Stdlib-only.

magick_args() must stay identical to autoFilter() in slideshow.js, which previews
the same numbers as an SVG filter; otherwise the preview lies.
"""

import json
import os
from pathlib import Path

SIDECAR_SUFFIX = ".chronicle.json"
VERSION = 1

# name -> (min, max). Keep in sync with viewer/photoframe/db.py.
RANGES = {"black": (0.0, 0.4), "white": (0.6, 1.0), "gamma": (0.4, 2.5), "saturation": (0.0, 2.5)}
_LUMA = (0.213, 0.715, 0.072)        # same weights as CSS/SVG saturate


def sidecar_path(source: Path) -> Path:
    return source.with_name(source.name + SIDECAR_SUFFIX)


def check(auto: dict) -> None:
    if not isinstance(auto, dict) or set(auto) != {"recipe", *RANGES}:
        raise ValueError(f"expected exactly recipe, {', '.join(RANGES)}")
    for name, (lo, hi) in RANGES.items():
        value = auto[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"{name}={value!r} is not a number in {lo}..{hi}")


def load(source: Path) -> dict | None:
    """The stored look, or None without a sidecar. Raises ValueError if the
    sidecar is unusable, so an edit is never dropped silently."""
    path = sidecar_path(source)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or data.get("version") != VERSION:
            raise ValueError(f"not a version {VERSION} sidecar")
        check(data.get("auto"))
    except ValueError as e:
        raise ValueError(f"bad sidecar {path.name}: {e}") from e
    return data["auto"]


def save(source: Path, auto: dict | None) -> None:
    """Atomically write the sidecar, or remove it for None."""
    path = sidecar_path(source)
    if auto is None:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": VERSION, "auto": auto}, indent=2) + "\n")
    os.replace(tmp, path)


def magick_args(auto: dict | None) -> list[str]:
    """ImageMagick operators for the look (empty for None)."""
    if auto is None:
        return []
    sat = auto["saturation"]
    matrix = " ".join(
        f"{_LUMA[col] * (1 - sat) + (sat if row == col else 0):.6f}"
        for row in range(3) for col in range(3)
    )
    return [
        "-colorspace", "sRGB",
        "-level", f"{auto['black'] * 100:.3f}%,{auto['white'] * 100:.3f}%", "-clamp",
        "-gamma", f"{auto['gamma']:g}",
        "-color-matrix", matrix, "-clamp",
    ]
