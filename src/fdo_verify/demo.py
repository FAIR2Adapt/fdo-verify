"""End-to-end demonstration of ``compare`` on the synthetic transfer case."""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from pathlib import Path

import numpy as np
import pandas as pd

from fdo_verify.core.profile import PROFILE_FILE, load_profile
from fdo_verify.core.status import PENDING, PROVISIONAL, SAME_IMPLEMENTATION, SELF_REPORTED
from fdo_verify.levels.compare import compare_runs
from fdo_verify.runs.records import (
    RunRecord,
    effective_config,
    finalize_run,
)
from fdo_verify.runs.reference import write_bundle

CASE_ROOT = (
    Path(__file__).resolve().parents[2] / "cases" / "synthetic" / "transfer_demo"
)  # repository root of a source checkout


def demo_case_root(case_root: Path = CASE_ROOT) -> Path:
    """The synthetic case folder: the source checkout's, else ``cases/synthetic/transfer_demo``."""
    for folder in (case_root, Path.cwd() / "cases" / "synthetic" / "transfer_demo"):
        if (folder / "case.toml").exists():
            return folder
    raise FileNotFoundError(
        "synthetic case folder not found: run from the repository checkout (cases/synthetic/transfer_demo)"
    )


EXPECTED = {
    "identical": "PASS",
    "numerical_noise": "PASS",
    "hazard_permuted_other_commit": "FAIL",
    "no_record": "INCONCLUSIVE",
    "stale_record": "FAIL",
    "half_support_weaker_policy_requested": "FAIL",
    "inconsistent_relation": "FAIL",
    "cells_substitution": "FAIL",
}
# candidates compared with an explicit --cells file that is not the declared artifact
RESULTS_FILE = "demo_results.json"
EXPLICIT_CELLS = {"cells_substitution": Path("reference") / "public" / "cells.csv"}


def candidates(out_dir: Path) -> dict[str, Path]:
    units, cells = fixture_cells()
    rng = np.random.default_rng(1)
    folders = {}
    folders["identical"] = write_candidate(out_dir / "identical", cells, base_record(units, DECLARED))
    noisy = cells.copy()
    for col in ("exposure_density", "depth_index", "risk_score"):  # relative noise of 1e-8 that keeps the ranges
        noisy[col] = noisy[col] * (1 - rng.uniform(0, 2e-8, len(noisy)))
    folders["numerical_noise"] = write_candidate(out_dir / "numerical_noise", noisy, base_record(units, DECLARED))
    permuted = cells.copy()
    order = rng.permutation(len(permuted))
    for col in ("depth_index", "risk_score", "risk_class"):
        permuted[col] = permuted[col].to_numpy()[order]
    other = base_record(units, DECLARED)
    other.software = {**other.software, "commit": "def5678"}
    folders["hazard_permuted_other_commit"] = write_candidate(out_dir / "hazard_permuted_other_commit", permuted, other)
    folders["no_record"] = write_candidate(out_dir / "no_record", cells, None)
    stale = write_candidate(out_dir / "stale_record", cells, base_record(units, DECLARED))
    altered = cells.copy()
    altered.loc[altered.index[:3], "risk_score"] = altered.loc[altered.index[:3], "risk_score"] + 1.0
    altered.to_csv(stale / "cells.csv", index=False)
    folders["stale_record"] = stale
    half = cells.iloc[: len(cells) // 2]
    weaker = base_record(units, DECLARED)
    weaker.requested_profile = {"support": {"policy": "coverage", "min_common_fraction": 0.1}}
    folders["half_support_weaker_policy_requested"] = write_candidate(
        out_dir / "half_support_weaker_policy_requested", half, weaker
    )
    # risk column not equal to the product of its factors: the mandatory consistency relation is violated
    inconsistent = cells.copy()
    inconsistent["risk_score"] = (inconsistent["risk_score"] + 0.5).round(6)
    folders["inconsistent_relation"] = write_candidate(
        out_dir / "inconsistent_relation", inconsistent, base_record(units, DECLARED)
    )
    # a corrupted output, a record finalized against it, the reference file passed through --cells
    corrupted = cells.copy()
    corrupted["risk_score"] = (corrupted["risk_score"] * 3.0 + 1.0).round(6)
    folders["cells_substitution"] = write_candidate(
        out_dir / "cells_substitution", corrupted, base_record(units, DECLARED)
    )
    return folders


def build_demo(out_dir: Path, case_root: Path = CASE_ROOT) -> dict:
    case_root = demo_case_root(case_root)
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        if not (out_dir / RESULTS_FILE).exists():
            raise FileExistsError(f"{out_dir} is not empty and holds no earlier demo output; choose another --out")
        shutil.rmtree(out_dir)  # an earlier demo output only
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = load_profile(Path(case_root) / PROFILE_FILE)
    reference = Path(case_root) / "reference"
    results = {}
    for name, folder in candidates(out_dir / "candidates").items():
        explicit = Path(case_root) / EXPLICIT_CELLS[name] if name in EXPLICIT_CELLS else None
        verdict = compare_runs(folder, reference, out_dir / "verdicts" / name, profile, cells=explicit)
        parity = verdict["parity"] or {}
        stages = {s["stage"]: s["tier"] for s in parity.get("stages", [])}
        first = parity.get("first_divergence")
        results[name] = {
            "overall": verdict["overall"]["status"],
            "exit_code": verdict["overall"]["exit_code"],
            "identity": verdict["identity"]["status"],
            "support": verdict["support"]["status"],
            "output_contract": verdict["output_contract"]["status"],
            "consistency": (verdict.get("consistency") or {}).get("status"),
            "stages": stages,
            "first_divergence": first["stage"] if first else None,
            "expected": EXPECTED.get(name),
        }
    (out_dir / RESULTS_FILE).write_text(json.dumps(results, indent=1), encoding="utf-8")
    return results


def print_results(results: dict) -> None:
    print(
        f"{'candidate':38} {'overall':12} {'exit':4} {'identity':9} {'contract':15} {'support':10} "
        f"{'consistency':13} {'risk':14} first divergence"
    )
    for name, r in results.items():
        risk = r["stages"].get("risk", "-")
        flag = "" if r["overall"] == r["expected"] else f"   <-- expected {r['expected']}"
        print(
            f"{name:38} {r['overall']:12} {r['exit_code']:<4} {r['identity']:9} {r['output_contract']:15} "
            f"{r['support']:10} {str(r['consistency']):13} {risk:14} {r['first_divergence']}{flag}"
        )


CASE = "synthetic_transfer_demo"
SOFTWARE = {
    "name": "synthetic-two-stage-risk",
    "version": "0.1.0",
    "commit": "0000000",
    "dirty": False,
    "driver": "none",
    "site": "fixture generator",
}
DECLARED = {"model": {"depth_scale": 1.0, "n_classes": 4}, "grid": {"n_cells": 240, "seed": 7}}
FIXTURE_TIME = "2026-01-01T00:00:00"
FIXTURE_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
VARIABLES = {
    "exposure_density": {"kind": "float", "unit": "units per cell", "support": "cell", "smoothing": "none"},
    "depth_index": {"kind": "float", "unit": "index [0, 1]", "support": "cell", "smoothing": "none"},
    "risk_score": {"kind": "float", "unit": "product", "support": "cell", "smoothing": "none"},
    "risk_class": {"kind": "integer", "unit": "class 1-4", "support": "cell", "smoothing": "none"},
}


def units_table(seed: int, n_cells: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame(
        {
            "cell_id": np.arange(1, n_cells + 1),
            "n_units": rng.integers(1, 31, n_cells),
            "depth_cm": rng.integers(0, 120, n_cells),
        }
    )


def compute(units: pd.DataFrame, config: dict) -> pd.DataFrame:
    """The 'model': exposure from the unit count, a depth index, their product and quantile classes."""
    rng = np.random.default_rng(int(config["grid"]["seed"]) + 1)
    cells = pd.DataFrame({"cell_id": units["cell_id"], "n_units": units["n_units"]})
    cells["exposure_density"] = (units["n_units"] * rng.uniform(0.8, 1.2, len(units))).round(6)
    depth = units["depth_cm"] / 100.0 * float(config["model"]["depth_scale"])
    cells["depth_index"] = np.clip(depth, 0, 1).round(6)
    cells["risk_score"] = (cells["exposure_density"] * cells["depth_index"]).round(6)
    edges = np.quantile(cells["risk_score"], np.linspace(0, 1, int(config["model"]["n_classes"]) + 1)[1:-1])
    cells["risk_class"] = (np.searchsorted(edges, cells["risk_score"], side="right") + 1).astype("int64")
    return cells


def input_digest(units: pd.DataFrame) -> str:
    return hashlib.sha256(units.to_csv(index=False).encode("utf-8")).hexdigest()


def base_record(units: pd.DataFrame, config: dict, overrides: dict | None = None) -> RunRecord:
    return RunRecord(
        case=CASE,
        software=dict(SOFTWARE),
        declared_config={"file": "case.toml (fixture)", "sha256": effective_config(DECLARED)["declared_sha256"]},
        effective_config=effective_config(DECLARED, overrides, resolved=config),
        decimal_precision="6",
        inputs=[
            {
                "name": "units.csv",
                "role": "units",
                "kind": "generated",
                "access": "public",
                "sha256": input_digest(units),
                "pid": None,
            }
        ],
        environment={"python": "fixture", "numpy": "fixture", "pandas": "fixture"},
        trust={"basis": SELF_REPORTED, "evidence": None},
        variables=dict(VARIABLES),
    )


def write_candidate(folder: Path, cells: pd.DataFrame, record: RunRecord | None, fixed_time: bool = False) -> Path:
    """A candidate run folder: cells.csv and, when a record is given, a finalized run record."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    cells.to_csv(folder / "cells.csv", index=False)
    if record is not None:
        if fixed_time:
            record.run_id = str(uuid.uuid5(FIXTURE_NAMESPACE, "synthetic reference execution"))
            record.started = FIXTURE_TIME
        finalize_run(folder, record, {"public_cells": "cells.csv"})
        if fixed_time:
            record.completed = FIXTURE_TIME
            from fdo_verify.runs.records import RECORD_FILE, write_run_record

            write_run_record(folder / RECORD_FILE, record)
    return folder


def fixture_cells(config: dict = DECLARED) -> tuple[pd.DataFrame, pd.DataFrame]:
    units = units_table(int(config["grid"]["seed"]), int(config["grid"]["n_cells"]))
    return units, compute(units, config)


def build_reference(case_root: Path, out_dir: Path | None = None, pin: bool = True) -> Path:
    """The reference bundle of the synthetic case, rebuilt byte for byte from the seed."""
    from fdo_verify.core.profile import PROFILE_FILE, load_profile

    case_root = Path(case_root)
    out_dir = Path(out_dir) if out_dir else case_root / "reference"
    profile = load_profile(case_root / PROFILE_FILE)
    units, cells = fixture_cells()
    staging = out_dir.with_name(out_dir.name + ".staging")
    if staging.exists():
        shutil.rmtree(staging)
    write_candidate(staging, cells, base_record(units, DECLARED), fixed_time=True)
    record_file = staging / "run_record.json"
    record = RunRecord(
        **{k: v for k, v in json.loads(record_file.read_text()).items() if k in RunRecord.__dataclass_fields__}
    )
    lifecycle = {
        "state": PROVISIONAL,
        "created": FIXTURE_TIME,
        "origin": {
            "implementation": SOFTWARE["name"],
            "independence": SAME_IMPLEMENTATION,
            "note": "fixture: the reference is the generator's own output",
        },
        "scientific_validation": {"status": PENDING, "note": "synthetic case: no published result exists"},
    }
    readme = (
        "# Reference bundle (synthetic fixture)\n\nSeeded two-stage risk on 240 grid cells; no real place. "
        "Rebuilt byte for byte by `fdo_verify.demo.build_reference`; the run identifier and timestamps are fixed "
        "for that reason.\n"
    )
    from fdo_verify.runs.reference import pin_profiles, sibling_profiles

    digest = write_bundle(
        out_dir,
        record,
        {"public_cells": staging / "cells.csv"},
        lifecycle,
        profile,
        readme,
        sibling_profiles(case_root),
    )
    shutil.rmtree(staging)
    if pin:
        pin_profiles(case_root, digest)
    return out_dir
