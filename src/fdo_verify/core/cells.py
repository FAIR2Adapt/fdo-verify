"""Public-tier cell tables: locating the file, reading it under the profile's names, and the privacy gate."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from fdo_verify.core.status import ALIGNED, MISALIGNED, PARTIAL


def find_cells_file(folder: Path, patterns: list[str], explicit: Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit)
    folder = Path(folder)
    candidates = []
    for pattern in patterns:
        candidates += sorted(folder.rglob(pattern))
    candidates = sorted(set(candidates))
    if not candidates:
        raise FileNotFoundError(f"no cell file matching {', '.join(patterns)} under {folder.name}")
    if len(candidates) > 1:
        names = ", ".join(str(c.relative_to(folder)) for c in candidates)
        raise ValueError(
            f"several cell files match {', '.join(patterns)}: {names}; name one explicitly (--cells for "
            "compare, --output <role>=<path> for conform)"
        )
    return candidates[0]


def read_cells(
    path: Path,
    cell_id: str,
    count: str,
    aliases: dict | None = None,
    id_range: list | tuple | None = None,
    id_kind: str = "integer",
) -> pd.DataFrame:
    """Cell table indexed by the cell identifier; foreign column names are mapped through *aliases*."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        frame = pd.read_csv(path)
    else:
        import pyogrio

        frame = pd.DataFrame(pyogrio.read_dataframe(path, read_geometry=False))
    aliases = aliases or {}
    frame = frame.rename(columns={k: v for k, v in aliases.items() if k in frame.columns})
    if cell_id not in frame.columns:
        raise ValueError(f"{path.name}: column '{cell_id}' is required to join cells across runs")
    if frame[cell_id].isna().any():
        raise ValueError(f"{path.name}: {int(frame[cell_id].isna().sum())} rows without a {cell_id}")
    if str(id_kind) == "string":
        frame[cell_id] = frame[cell_id].astype(str)
    elif str(id_kind) == "integer":
        frame[cell_id] = frame[cell_id].astype("int64")
    else:
        raise ValueError(f"id_kind {id_kind!r} is not 'integer' or 'string'")
    duplicated = int(frame[cell_id].duplicated().sum())
    if duplicated:
        raise ValueError(f"{path.name}: {duplicated} duplicated {cell_id} values; one row per cell is required")
    if id_range and str(id_kind) == "integer":
        low, high = int(id_range[0]), int(id_range[1])
        outside = int(((frame[cell_id] < low) | (frame[cell_id] > high)).sum())
        if outside:
            raise ValueError(f"{path.name}: {outside} {cell_id} values outside the valid range [{low}, {high}]")
    if count not in frame.columns:
        frame[count] = np.nan
    return frame.set_index(cell_id).sort_index()


def privacy_gate(cells: pd.DataFrame, min_members: int, count_column: str) -> tuple[pd.DataFrame, dict]:
    """Drops cells below the minimum member count and cells without a count (fail closed)."""
    counts = pd.to_numeric(cells[count_column], errors="coerce")
    below = counts.notna() & (counts < int(min_members))
    unknown = counts.isna()
    kept = cells[~below & ~unknown]
    report = {
        "min_members_per_cell": int(min_members),
        "cells_total": int(len(cells)),
        "cells_below_minimum_dropped": int(below.sum()),
        "cells_without_count_dropped": int(unknown.sum()),
    }
    return kept, report


def missing_values(candidate: pd.DataFrame, reference: pd.DataFrame, common, fields) -> dict:
    pattern = {}
    for name in fields or []:
        if name in candidate.columns and name in reference.columns:
            a = pd.to_numeric(candidate.loc[common, name], errors="coerce")
            b = pd.to_numeric(reference.loc[common, name], errors="coerce")
            pattern[name] = {
                "candidate_missing": int(a.isna().sum()),
                "reference_missing": int(b.isna().sum()),
                "one_sided_missing": int((a.isna() != b.isna()).sum()),
            }
    return pattern


def align(candidate: pd.DataFrame, reference: pd.DataFrame, policy: dict, fields=None) -> dict:
    common = candidate.index.intersection(reference.index)
    only_candidate = candidate.index.difference(reference.index)
    only_reference = reference.index.difference(candidate.index)
    fraction = float(len(common) / len(reference)) if len(reference) else 0.0
    rule = str(policy.get("policy", "coverage"))
    minimum = float(policy.get("min_common_fraction", 0.95))
    identical = len(only_candidate) == 0 and len(only_reference) == 0
    if identical:
        status, reason = ALIGNED, "identical cell sets"
        claim = f"exact support: the same {len(common)} cells on both sides"
    elif rule == "exact":
        status, reason = MISALIGNED, "exact support required: the cell sets differ"
        claim = "no comparable support under the strict policy"
    elif fraction < minimum:
        status, reason = MISALIGNED, f"only {fraction:.1%} of the reference cells are present (minimum {minimum:.0%})"
        claim = "no comparable support: coverage below the minimum"
    else:
        status, reason = PARTIAL, f"{fraction:.1%} of the reference cells present; comparison on the common cells"
        claim = (
            f"coverage comparison on {len(common)} of {len(reference)} reference cells ({fraction:.1%}); "
            "not the exact support of the reference"
        )
    return {
        "status": status,
        "reason": reason,
        "claim": claim,
        "policy": rule,
        "mode": "exact comparison" if rule == "exact" else "coverage comparison",
        "min_common_fraction": minimum,
        "n_candidate": int(len(candidate)),
        "n_reference": int(len(reference)),
        "n_common": int(len(common)),
        "only_candidate": int(len(only_candidate)),
        "only_reference": int(len(only_reference)),
        "common_fraction_of_reference": fraction,
        "missing_values": missing_values(candidate, reference, common, fields),
    }
