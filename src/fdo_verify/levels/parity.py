"""Stage-wise parity of two cell tables on their common cells under a profile."""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, spearmanr

from fdo_verify.core.status import NOT_COMPARABLE, TIERS

TIER_RANK = {t: i for i, t in enumerate(TIERS)}
TIER_RANK[NOT_COMPARABLE] = len(TIERS)
TIER_RANK["not compared"] = -1
NOT_ESTABLISHED = "NOT_ESTABLISHED"
DIVERGENCE_NOTE = (
    "earliest divergence along the profile's stage order (a reading order, not a causal chain): "
    "where to look first; this comparison establishes no cause"
)
CALIBRATION_NOTE = (
    "the numerical tolerance is an a-priori bound, not calibrated on another platform: a PASS at "
    "the numerical tier (not bitwise) is a PASS within a declared, uncalibrated tolerance"
)


def precision_atol(*precisions) -> float | None:
    """One unit of the coarsest declared output precision (10^-d), or None when none is declared."""
    decimals = [int(str(p)) for p in precisions if str(p).isdigit()]
    return 10.0 ** -min(decimals) if decimals else None


def tolerance_block(tolerance: dict, floor_atol: float, from_precision: float | None, basis: dict | None) -> dict:
    """The tolerance that decided the tiers, with the basis of every value as the rules declare it."""
    missing = [k for k in tolerance if k not in (basis or {})]
    return {
        "values": {k: float(v) for k, v in tolerance.items()},
        "numerical_atol_floor": float(floor_atol),
        "numerical_atol_from_declared_precision": from_precision,
        "basis": dict(basis or {}),
        "basis_complete": not missing,
        "missing_basis": missing,
        "calibration_note": CALIBRATION_NOTE,
    }


def compare_stages(
    candidate: pd.DataFrame,
    reference: pd.DataFrame,
    profile,
    tolerance: dict,
    atol: float | None = None,
    basis: dict | None = None,
) -> dict:
    tolerance = dict(tolerance)
    floor_atol = float(tolerance["numerical_atol"])
    if atol is not None:
        tolerance["numerical_atol"] = max(floor_atol, float(atol))
    common = candidate.index.intersection(reference.index)
    variables, stages, missing = [], [], []
    first = None
    for stage in profile.stages["order"]:
        fields = profile.stage_fields(stage)
        present = [f for f in fields if f in candidate.columns and f in reference.columns]
        missing += [f for f in fields if f not in present]
        worst, worst_variable = "not compared", None
        for field in present:
            semantics = profile.variables.get(field, {})
            integer = str(semantics.get("kind", "float")) == "integer"
            declared = {k: float(semantics[k]) for k in ("rtol", "atol") if k in semantics}
            field_tolerance = {**tolerance, **{f"numerical_{k}": v for k, v in declared.items()}}
            candidate_values = pd.to_numeric(candidate.loc[common, field], errors="coerce").to_numpy(float)
            reference_values = pd.to_numeric(reference.loc[common, field], errors="coerce").to_numpy(float)
            tier, facts = compare_variable(
                candidate_values, reference_values, field_tolerance, profile.numerics, integer
            )
            if declared:
                facts["declared_tolerance"] = declared  # replaces the rules value for this variable
            variables.append({"stage": stage, "variable": field, "tier": tier, **facts})
            if TIER_RANK[tier] > TIER_RANK[worst]:
                worst, worst_variable = tier, field
        required = stage in profile.required_stages
        stages.append(
            {
                "stage": stage,
                "tier": worst,
                "worst_variable": worst_variable,
                "n_variables": len(present),
                "n_missing_variables": len(fields) - len(present),
                "required": required,
            }
        )
        if first is None and worst in ("statistical", "differs", NOT_COMPARABLE):
            first = {"stage": stage, "variable": worst_variable, "tier": worst}
    not_within = [s["stage"] for s in stages if s["required"] and s["tier"] not in ("bitwise", "numerical")]
    return {
        "numerical_atol_used": float(tolerance["numerical_atol"]),
        "n_common_cells": int(len(common)),
        "stages": stages,
        "variables": variables,
        "earliest_detected_divergence": first,
        "first_divergence": first,  # alias of earliest_detected_divergence
        "causal_explanation": NOT_ESTABLISHED,
        "divergence_note": DIVERGENCE_NOTE,
        "n_variables_compared": sum(s["n_variables"] for s in stages),
        "n_variables_numerical_tier": sum(1 for v in variables if v["tier"] == "numerical"),
        "missing_variables": missing,
        "required_stages_not_within_numerical_tier": not_within,
        "tolerance": tolerance_block(tolerance, floor_atol, atol, basis),
    }


MAX_TRANSITIONS = 12


def _transitions(reference: np.ndarray, candidate: np.ndarray) -> dict:
    """``{"<reference class>-><candidate class>": count}`` of the mismatching pairs, largest first."""
    changed = reference != candidate
    if not changed.any():
        return {}
    pairs, counts = np.unique(np.stack([reference[changed], candidate[changed]], axis=1), axis=0, return_counts=True)
    order = np.argsort(-counts)[:MAX_TRANSITIONS]
    return {f"{int(pairs[i][0])}->{int(pairs[i][1])}": int(counts[i]) for i in order}


def compare_variable(
    candidate_values: np.ndarray, reference_values: np.ndarray, tolerance: dict, numerics: dict, integer: bool
) -> tuple[str, dict]:
    n_total = len(candidate_values)
    finite = np.isfinite(candidate_values) & np.isfinite(reference_values)
    one_sided = int((np.isfinite(candidate_values) != np.isfinite(reference_values)).sum())
    nonfinite_fraction = float((~finite).sum() / n_total) if n_total else 1.0
    candidate_values, reference_values = candidate_values[finite], reference_values[finite]
    facts = {
        "n": int(len(candidate_values)),
        "n_total": int(n_total),
        "n_one_sided_missing": one_sided,
        "nonfinite_fraction": nonfinite_fraction,
        "max_abs_diff": np.nan,
        "mean_abs_diff": np.nan,
        "rmse": np.nan,
        "max_rel_diff": np.nan,
        "n_outside_tolerance": None,
        "pearson": np.nan,
        "spearman": np.nan,
        "constant_candidate": False,
        "constant_reference": False,
        "reason": None,
    }
    minimum = int(numerics.get("min_observations", 30))
    if len(candidate_values) < minimum:
        facts["reason"] = f"{len(candidate_values)} finite pairs, fewer than the minimum of {minimum}"
        return NOT_COMPARABLE, facts
    if nonfinite_fraction > float(numerics.get("max_nonfinite_fraction", 0.01)):
        facts["reason"] = f"{nonfinite_fraction:.1%} of the pairs are not finite"
        return NOT_COMPARABLE, facts
    rtol, atol = float(tolerance["numerical_rtol"]), float(tolerance["numerical_atol"])
    diff = np.abs(candidate_values - reference_values)
    within = diff <= atol + rtol * np.abs(reference_values)
    scale = np.abs(reference_values)
    relative = np.where(scale > atol, diff / np.where(scale > atol, scale, 1.0), np.nan)
    facts.update(
        {
            "max_abs_diff": float(diff.max()),
            "mean_abs_diff": float(diff.mean()),
            "rmse": float(np.sqrt(np.mean(diff**2))),
            "max_rel_diff": float(np.nanmax(relative)) if np.isfinite(relative).any() else np.nan,
            "n_outside_tolerance": int((~within).sum()),
            "constant_candidate": bool(candidate_values.max() == candidate_values.min()),
            "constant_reference": bool(reference_values.max() == reference_values.min()),
        }
    )
    if integer:
        mismatch = int((diff > 0).sum())
        facts.update(
            {
                "n_mismatch": mismatch,
                "mismatch_fraction": float(mismatch / len(candidate_values)),
                "transitions": _transitions(np.round(reference_values), np.round(candidate_values)),
            }
        )
    constant = facts["constant_candidate"] or facts["constant_reference"]
    if one_sided > float(tolerance.get("max_one_sided_missing_fraction", 0.0)) * n_total:
        facts["reason"] = f"{one_sided} value(s) present on one side only"
        return "differs", facts
    if not constant and len(candidate_values) > 2:
        facts["pearson"] = float(pearsonr(candidate_values, reference_values).statistic)
        facts["spearman"] = float(spearmanr(candidate_values, reference_values).statistic)
    if facts["max_abs_diff"] <= float(tolerance["bitwise_atol"]):
        return "bitwise", facts
    if integer:
        facts["reason"] = "integer classes must be identical"
        return "differs", facts
    if bool(within.all()):
        return "numerical", facts
    if constant:
        facts["reason"] = "constant field on one side: ranking undefined, statistical tier not applicable"
        return "differs", facts
    if np.isfinite(facts["spearman"]) and facts["spearman"] >= float(tolerance["statistical_spearman"]):
        return "statistical", facts
    return "differs", facts
