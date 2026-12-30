"""Expected facts of one execution, declared in the profile's ``[expect]`` table and checked at level V0."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from fdo_verify.core.status import FAIL, INCONCLUSIVE, PASS

MAGIC = (
    (b"fgb", "FlatGeobuf"),
    (b"SQLite format 3\x00", "GeoPackage"),
    (b"PAR1", "Parquet"),
    (b"\x00\x00\x27\x0a", "Shapefile"),
)
AREA_RTOL = 0.01
AREA_SAMPLE = 500


def file_format(path: Path) -> str:
    """Format read from the leading bytes of the file, not from its name."""
    with open(path, "rb") as handle:
        head = handle.read(4096)
    for magic, name in MAGIC:
        if head.startswith(magic):
            return name
    if head.lstrip()[:1] in (b"{", b"["):
        return "GeoJSON" if b'"FeatureCollection"' in head or b'"Feature"' in head else "JSON"
    return "CSV" if path.suffix.lower() == ".csv" else "unknown"


def flatten(value, prefix: str = "") -> dict:
    """Nested tables as ``{"section.key": value}``."""
    if not isinstance(value, dict):
        return {prefix: value}
    flat = {}
    for key, item in value.items():
        flat.update(flatten(item, f"{prefix}.{key}" if prefix else str(key)))
    return flat


def _same(expected, found) -> bool:
    if isinstance(expected, bool) or isinstance(found, bool):
        return expected is found
    if isinstance(expected, (int, float)) and isinstance(found, (int, float)):
        return math.isclose(float(expected), float(found), rel_tol=1e-9, abs_tol=1e-12)
    return expected == found


def _item(check: str, expected, found, status: str, detail: str | None = None) -> dict:
    item = {"check": check, "expected": expected, "found": found, "status": status}
    if detail:
        item["detail"] = detail
    return item


def _median_area(table: Path) -> float | None:
    import pyogrio
    from pyproj import Geod

    frame = pyogrio.read_dataframe(table, columns=[], max_features=AREA_SAMPLE)
    if frame.geometry.isna().all():
        return None
    if frame.crs is not None and not frame.crs.is_geographic:
        frame = frame.to_crs(4326)
    geod = Geod(ellps="WGS84")
    return float(np.median([abs(geod.geometry_area_perimeter(g)[0]) for g in frame.geometry if g is not None]))


def _cell_area(table: Path, expected: float) -> dict:
    if table.suffix.lower() == ".csv":
        return _item("cell_area_m2", expected, None, INCONCLUSIVE, "no cell geometry: area not measured")
    try:
        area = _median_area(table)
    except ImportError:
        raise
    except Exception as exc:  # pyogrio and pyproj raise library-specific errors for unreadable geometry
        return _item("cell_area_m2", expected, None, INCONCLUSIVE, f"geometry not readable: {type(exc).__name__}")
    if area is None:
        return _item("cell_area_m2", expected, None, INCONCLUSIVE, "no cell geometry: area not measured")
    within = abs(area - expected) <= AREA_RTOL * expected
    return _item(
        "cell_area_m2",
        expected,
        round(area, 1),
        PASS if within else FAIL,
        None if within else f"median geodesic cell area differs by more than {AREA_RTOL:.0%}",
    )


def _inputs(record, expected: dict) -> dict:
    if not record.inputs:
        return _item("inputs", expected, None, INCONCLUSIVE, "the run record declares no inputs")
    found = {}
    for entry in record.inputs:
        role = entry.get("role") or entry.get("name")
        found[role] = found.get(role, 0) + max(1, len(entry.get("derived_from") or []))
    return _item("inputs", expected, found, PASS if found == expected else FAIL)


def _parameters(record, expected: dict) -> list[dict]:
    recorded = (record.effective_config or {}).get("parameters")
    expected = flatten(expected)
    if not isinstance(recorded, dict):
        return [_item("parameters", expected, None, INCONCLUSIVE, "the run record carries no parameter values")]
    recorded = flatten(recorded)
    items = []
    for key, value in expected.items():
        if key not in recorded:
            items.append(_item(f"parameter {key}", value, None, FAIL, "not in the run record"))
        else:
            items.append(_item(f"parameter {key}", value, recorded[key], PASS if _same(value, recorded[key]) else FAIL))
    return items


def check_expectations(table: Path, frame: pd.DataFrame | None, record, profile) -> dict | None:
    """``{status, items}`` for every fact of ``[expect]``; None when the profile declares none."""
    expect = profile.data.get("expect")
    if not expect:
        return None
    support = profile.support
    items = []
    if "file" in expect:
        items.append(_item("file", expect["file"], table.name, PASS if table.name == expect["file"] else FAIL))
    if "format" in expect:
        found = file_format(table)
        items.append(
            _item("format", expect["format"], found, PASS if found.lower() == str(expect["format"]).lower() else FAIL)
        )
    if "rows" in expect:
        found = None if frame is None else int(len(frame))
        items.append(
            _item(
                "rows",
                expect["rows"],
                found,
                INCONCLUSIVE if found is None else PASS if found == int(expect["rows"]) else FAIL,
            )
        )
    if "min_members" in expect:
        if frame is None or support["count"] not in frame.columns:
            items.append(_item("min_members", expect["min_members"], None, INCONCLUSIVE, "no member count"))
        else:
            counts = pd.to_numeric(frame[support["count"]], errors="coerce")
            below = int((counts < int(expect["min_members"])).sum() + counts.isna().sum())
            items.append(
                _item("min_members", expect["min_members"], {"cells_below": below}, PASS if below == 0 else FAIL)
            )
    if "cell_area_m2" in expect:
        items.append(_cell_area(table, float(expect["cell_area_m2"])))
    if "inputs" in expect:
        items.append(_inputs(record, dict(expect["inputs"])))
    if "parameters" in expect:
        items += _parameters(record, dict(expect["parameters"]))
    statuses = {item["status"] for item in items}
    status = FAIL if FAIL in statuses else INCONCLUSIVE if INCONCLUSIVE in statuses else PASS
    return {"status": status, "items": items}
