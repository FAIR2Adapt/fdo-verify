"""Diagnostic comparison of two arbitrary cell files under a profile (level V3)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, spearmanr

from fdo_verify.core.cells import align, privacy_gate, read_cells
from fdo_verify.core.rules import load_rules
from fdo_verify.core.status import COMPARABLE, MISALIGNED, NOT_COMPARABLE, NOT_EVALUATED
from fdo_verify.levels.parity import compare_stages, precision_atol
from fdo_verify.runs.records import sha256_of_file, write_atomic

DIAGNOSTIC_SCHEMA = "fdo-verify-diagnostic/2"
LEVEL = "V3"


def diagnose(
    candidate_file: Path,
    reference_file: Path | None,
    profile,
    out_dir: Path,
    decimal_precision: str | int | None = None,
) -> dict:
    candidate_file, out_dir = Path(candidate_file), Path(out_dir)
    rules = load_rules()
    support = profile.support
    min_members = max(int(support.get("min_members_per_cell", 0)), int(rules["privacy"]["min_members_per_cell"]))
    kind = support.get("id_kind", "integer")
    candidate_cells = read_cells(
        candidate_file, support["cell_id"], support["count"], profile.aliases, support.get("id_range"), kind
    )
    candidate_cells, privacy_candidate = privacy_gate(candidate_cells, min_members, support["count"])
    if reference_file is None:
        report = _not_evaluated(candidate_file, candidate_cells, privacy_candidate, profile, rules, decimal_precision)
        _write(report, out_dir)
        return report
    reference_file = Path(reference_file)
    reference_cells = read_cells(
        reference_file, support["cell_id"], support["count"], profile.aliases, support.get("id_range"), kind
    )
    reference_cells, privacy_reference = privacy_gate(reference_cells, min_members, support["count"])
    alignment = align(candidate_cells, reference_cells, support, profile.all_fields)
    alignment["privacy"] = {"candidate": privacy_candidate, "reference": privacy_reference}
    atol = precision_atol(decimal_precision) if decimal_precision is not None else None
    parity = compare_stages(
        candidate_cells, reference_cells, profile, rules["tolerance"], atol, rules.get("tolerance_basis")
    )
    agreement = agreement_readings(candidate_cells, reference_cells, profile, int(profile.numerics["min_observations"]))
    readable = any(v.get("status") == READ for v in agreement["variables"].values())
    status = COMPARABLE if alignment["status"] != MISALIGNED and readable else NOT_COMPARABLE
    report = {
        "level": LEVEL,
        "status": status,
        "declared_precision": decimal_precision,
        "precision_note": (
            "tiers under the one-unit rule of the declared precision"
            if atol is not None
            else "no declared precision: the absolute floor of the rules applies; differences of a few units "
            "in the last decimal read as statistical or differs"
        ),
        "schema": DIAGNOSTIC_SCHEMA,
        "kind": "DIAGNOSTIC",
        "verified": False,
        "note": "two files compared outside any run record: no identity, no binding, no integrity, no verdict; "
        "the tiers below are descriptive and never stand for a pass",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "profile": profile.identity(),
        "rules": {"version": rules.version, "sha256": rules.sha256},
        "files": {
            "candidate": {"name": candidate_file.name, "sha256": sha256_of_file(candidate_file)},
            "reference": {"name": reference_file.name, "sha256": sha256_of_file(reference_file)},
        },
        "support": alignment,
        "parity": parity,
        "agreement": agreement,
    }
    _write(report, out_dir)
    return report


def _not_evaluated(candidate_file: Path, cells, privacy: dict, profile, rules, decimal_precision) -> dict:
    return {
        "level": LEVEL,
        "status": NOT_EVALUATED,
        "reason": "no reference: readings need a second origin; the candidate was read only",
        "declared_precision": decimal_precision,
        "precision_note": "no comparison: no tier applies",
        "schema": DIAGNOSTIC_SCHEMA,
        "kind": "DIAGNOSTIC",
        "verified": False,
        "note": "one file read without a reference: no identity, no binding, no integrity, no readings, no verdict",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "profile": profile.identity(),
        "rules": {"version": rules.version, "sha256": rules.sha256},
        "files": {
            "candidate": {"name": candidate_file.name, "sha256": sha256_of_file(candidate_file)},
            "reference": None,
        },
        "support": {
            "status": NOT_EVALUATED,
            "reason": "no reference",
            "n_candidate": int(len(cells)),
            "privacy": {"candidate": privacy, "reference": None},
        },
        "parity": None,
        "agreement": {"variables": {}, "present": [f for f in profile.all_fields if f in cells.columns]},
    }


def _write(report: dict, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    write_atomic(out_dir / "diagnostic.json", json.dumps(report, indent=1, default=str))
    write_atomic(out_dir / "summary.md", summary_text(report))


def summary_text(report: dict) -> str:
    head = (
        f"# DIAGNOSTIC comparison, level {report['level']} {report['status']} (not a verdict; {report['schema']}; "
        f"profile {report['profile']['id']})"
    )
    if report["status"] == NOT_EVALUATED:
        present = ", ".join(report["agreement"]["present"])
        return (
            "\n".join(
                [
                    head,
                    "",
                    report["note"],
                    "",
                    f"Reason: {report['reason']}",
                    f"Candidate: {report['files']['candidate']['name']}, {report['support']['n_candidate']:,} "
                    f"cells after the member floor; variables present: {present}",
                ]
            )
            + "\n"
        )
    declared = report.get("declared_precision")
    declared = "not declared" if declared is None else declared
    lines = [
        head,
        "",
        report["note"],
        "",
        f"Declared precision: {declared} ({report.get('precision_note')})",
        f"Support: {report['support']['status']} ({report['support']['reason']})",
        f"Parity on {report['parity']['n_common_cells']:,} common cells "
        f"({report['parity']['n_variables_compared']} variables):",
    ]
    for stage in report["parity"]["stages"]:
        worst = f" (worst: {stage['worst_variable']})" if stage["worst_variable"] else ""
        lines.append(f"- {stage['stage']}: {stage['tier']}{worst}")
    lines.append("Agreement readings (describe, never pass):")
    for name, reading in report["agreement"]["variables"].items():
        if reading.get("status") != READ:
            lines.append(f"- {name}: {reading.get('status')} ({reading.get('reason')})")
            continue
        lines.append(
            f"- {name}: spearman {reading['spearman']:.3f}, pearson {reading['pearson']:.3f}, concordance "
            f"{reading['concordance']:.3f}, scale {reading['scale_ratio_candidate_over_reference']:.3f}, "
            f"top-decile overlap {reading['top_decile_overlap']:.2f}"
            + (f", class agreement {reading['classes']['overall_agreement']:.3f}" if "classes" in reading else "")
        )
        for criterion in reading.get("criteria", []):
            lines.append(
                f"  - criterion {criterion['criterion']} ({criterion['pairs']}): {criterion['measured']:.3f}, "
                f"required {criterion['required']:g}: {'met' if criterion['met'] else 'not met'}"
            )
    return "\n".join(lines) + "\n"


TOP_SHARE = 0.1
READ = "READ"


def concordance(x: np.ndarray, y: np.ndarray) -> float:
    """Lin's concordance correlation coefficient: agreement with the identity line, not with any line."""
    mean_x, mean_y = x.mean(), y.mean()
    covariance = ((x - mean_x) * (y - mean_y)).mean()
    denominator = x.var() + y.var() + (mean_x - mean_y) ** 2
    return float(2.0 * covariance / denominator) if denominator > 0 else float("nan")


def bland_altman(x: np.ndarray, y: np.ndarray) -> dict:
    differences = x - y
    mean_difference = float(differences.mean())
    spread = float(differences.std(ddof=1)) if len(differences) > 1 else float("nan")
    return {
        "mean_difference": mean_difference,
        "sd_difference": spread,
        "limits_of_agreement": [mean_difference - 1.96 * spread, mean_difference + 1.96 * spread],
    }


def top_share_overlap(x: np.ndarray, y: np.ndarray, share: float = TOP_SHARE) -> float:
    """Jaccard overlap of the cells in the top *share* of each side (the hotspot reading)."""
    k = max(1, int(round(share * len(x))))
    top_x = set(np.argsort(-x, kind="stable")[:k].tolist())
    top_y = set(np.argsort(-y, kind="stable")[:k].tolist())
    return float(len(top_x & top_y) / len(top_x | top_y))


def class_disagreement(reference: np.ndarray, candidate: np.ndarray) -> dict:
    """Overall agreement with its quantity and allocation components (Pontius and Millones, 2011)."""
    classes = np.union1d(reference, candidate)
    n = len(reference)
    index = {c: i for i, c in enumerate(classes)}
    matrix = np.zeros((len(classes), len(classes)))
    for r, c in zip(reference, candidate):
        matrix[index[r], index[c]] += 1.0 / n
    row_totals, column_totals = matrix.sum(axis=1), matrix.sum(axis=0)
    diagonal = np.diag(matrix)
    quantity = float(np.abs(row_totals - column_totals).sum() / 2.0)
    allocation = float((2.0 * np.minimum(row_totals - diagonal, column_totals - diagonal)).sum() / 2.0)
    return {
        "overall_agreement": float(diagonal.sum()),
        "quantity_disagreement": quantity,
        "allocation_disagreement": allocation,
        "n_classes": int(len(classes)),
    }


def _readings(x: np.ndarray, y: np.ndarray, integer: bool) -> dict:
    constant = bool(x.max() == x.min() or y.max() == y.min())
    reading = {
        "n": int(len(x)),
        "constant_side": constant,
        "pearson": float(pearsonr(x, y).statistic) if not constant else float("nan"),
        "spearman": float(spearmanr(x, y).statistic) if not constant else float("nan"),
        "concordance": concordance(x, y),
        "scale_ratio_candidate_over_reference": float(x.mean() / y.mean()) if y.mean() != 0 else float("nan"),
        "bland_altman": bland_altman(x, y),
        "top_decile_overlap": top_share_overlap(x, y),
    }
    if integer:
        reading["classes"] = class_disagreement(np.round(y).astype(int), np.round(x).astype(int))
    return reading


def criteria_readings(x: np.ndarray, y: np.ndarray, semantics: dict) -> list[dict]:
    """The acceptance criteria a variable declares, measured on the pairs they name (met or not, never a verdict)."""
    if "min_spearman" not in semantics and "within_one_class" not in semantics:
        return []
    positive = bool(semantics.get("positive_only"))
    keep = (x > 0) | (y > 0) if positive else np.ones(len(x), dtype=bool)
    x, y = x[keep], y[keep]
    pairs = "values > 0" if positive else "all pairs"
    readings = []
    if "min_spearman" in semantics:
        required = float(semantics["min_spearman"])
        ranked = len(x) > 2 and x.max() != x.min() and y.max() != y.min()
        value = float(spearmanr(x, y).statistic) if ranked else float("nan")
        readings.append(
            {
                "criterion": "spearman",
                "required": required,
                "measured": value,
                "n": int(len(x)),
                "pairs": pairs,
                "met": bool(np.isfinite(value) and value >= required),
            }
        )
    if "within_one_class" in semantics:
        required = float(semantics["within_one_class"])
        breaks = np.asarray(semantics["classes"], dtype=float)
        shift = np.abs(np.digitize(x, breaks) - np.digitize(y, breaks))
        value = float((shift <= 1).mean()) if len(x) else float("nan")
        readings.append(
            {
                "criterion": "within_one_class",
                "required": required,
                "measured": value,
                "n": int(len(x)),
                "pairs": pairs,
                "met": bool(np.isfinite(value) and value >= required),
            }
        )
    return readings


def agreement_readings(candidate: pd.DataFrame, reference: pd.DataFrame, profile, min_observations: int) -> dict:
    """``{variable: readings}`` for every profile variable present on both sides."""
    common = candidate.index.intersection(reference.index)
    variables = {}
    for field in profile.all_fields:
        if field not in candidate.columns or field not in reference.columns:
            continue
        x = pd.to_numeric(candidate.loc[common, field], errors="coerce").to_numpy(float)
        y = pd.to_numeric(reference.loc[common, field], errors="coerce").to_numpy(float)
        finite = np.isfinite(x) & np.isfinite(y)
        if int(finite.sum()) < int(min_observations):
            variables[field] = {
                "status": NOT_COMPARABLE,
                "n": int(finite.sum()),
                "reason": f"fewer than {min_observations} finite pairs",
            }
            continue
        semantics = profile.variables.get(field, {})
        integer = str(semantics.get("kind", "float")) == "integer"
        variables[field] = {"status": READ, **_readings(x[finite], y[finite], integer)}
        criteria = criteria_readings(x[finite], y[finite], semantics)
        if criteria:
            variables[field]["criteria"] = criteria
    return {
        "n_common_cells": int(len(common)),
        "top_share": TOP_SHARE,
        "variables": variables,
        "note": "readings of agreement between two origins; they locate differences and support no PASS",
    }
