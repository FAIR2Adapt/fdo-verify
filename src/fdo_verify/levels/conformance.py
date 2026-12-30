"""Level V0: conformance of one execution to the output contract of a profile, without any reference."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from fdo_verify.core.cells import find_cells_file, privacy_gate, read_cells
from fdo_verify.core.status import (
    CONSISTENT,
    EXIT_FAIL,
    EXIT_INCONCLUSIVE,
    EXIT_PASS,
    FAIL,
    INCONCLUSIVE,
    INCONSISTENT,
    MANDATORY,
    NOT_ASSESSED,
    NOT_AVAILABLE,
    PASS,
)
from fdo_verify.levels.expectations import check_expectations
from fdo_verify.runs.records import RunRecord, adjustments_text, fresh_execution_text, sha256_of_file, write_atomic
from fdo_verify.runs.reference import compared_role, resolve_inside

CONFORMANCE_SCHEMA = "fdo-verify-conformance/1"
LEVEL = "V0"
SCENARIOS = {
    "execution_not_recorded": "no execution description: the run folder carries no completed run record",
    "execution_failed": "the producer reports the execution as failed",
    "missing_output": "a required output is not declared or its file is absent",
    "digest_mismatch": "an output file differs from the digest the run record declares for it",
    "empty_output": "an output file has no bytes or no rows",
    "unreadable_output": "an output file cannot be read in its format",
    "schema_mismatch": "required variables are missing from the compared table",
    "support_invalid": "cell identifiers missing, duplicated or outside the declared range",
    "privacy_unverifiable": "no member count in the table; the floor cannot be applied (cells below the floor "
    "and cells without a count are gated out of every reading, never a failure)",
    "crs_mismatch": "the coordinate reference system of the table differs from the declared one",
    "relation_violation": "declared ranges or relations do not hold",
    "expectation_mismatch": "a fact declared in [expect] differs from the execution",
    "check_inconclusive": "a check could not be decided (floor leaves no cell, CRS not readable, mandatory gate "
    "without a decidable relation)",
}
FAILING = (
    "execution_failed",
    "missing_output",
    "digest_mismatch",
    "empty_output",
    "unreadable_output",
    "schema_mismatch",
    "support_invalid",
    "privacy_unverifiable",
    "crs_mismatch",
    "relation_violation",
    "expectation_mismatch",
)
GEO_SUFFIXES = (".fgb", ".gpkg", ".geojson", ".json", ".shp", ".parquet")


def _locate(run_dir: Path, record: RunRecord, role: str, profile, explicit: dict[str, str]) -> tuple[Path | None, str]:
    declared = record.outputs.get(role) if isinstance(record.outputs, dict) else None
    if declared and declared.get("path"):
        file, reason = resolve_inside(run_dir, declared["path"])
        return file, ("declared by the run record" if file is not None else reason)
    if role in explicit:
        return run_dir / explicit[role], "named on the command line"
    patterns = (profile.output_contract.get("patterns") or {}).get(role)
    if not patterns and role == compared_role(profile):
        patterns = profile.support["file_patterns"]
    if patterns:
        try:
            return find_cells_file(run_dir, list(patterns)), "found by pattern"
        except (FileNotFoundError, ValueError) as exc:
            return None, str(exc)
    return None, "neither declared, named nor matched by a pattern"


def _rows(file: Path) -> int | None:
    suffix = file.suffix.lower()
    if suffix == ".csv":
        return int(len(pd.read_csv(file, usecols=[0])))
    if suffix == ".json" or (suffix == ".geojson" and file.stat().st_size < 4096):
        parsed = json.loads(file.read_text(encoding="utf-8"))
        return len(parsed["features"]) if isinstance(parsed, dict) and "features" in parsed else None
    if suffix in GEO_SUFFIXES:
        import pyogrio

        return int(pyogrio.read_info(file)["features"])
    return None


def _crs(file: Path) -> str | None:
    if file.suffix.lower() in (".csv", ".json"):
        return None
    import pyogrio

    crs = pyogrio.read_info(file).get("crs")
    return str(crs) if crs else None


def check_conformance(run_dir: Path, record: RunRecord, profile, rules, explicit_outputs: dict | None = None) -> dict:
    run_dir, explicit = Path(run_dir), dict(explicit_outputs or {})
    findings, outputs = [], []

    def finding(scenario: str, detail: str) -> None:
        findings.append({"scenario": scenario, "meaning": SCENARIOS[scenario], "detail": detail})

    execution = {
        "recorded": record.source != "none",
        "status": record.status,
        "finalized": record.finalized,
        "run_id": record.run_id,
        "fresh_execution": record.fresh_execution,
        "software": record.software or NOT_AVAILABLE,
        "executor": record.executor or NOT_AVAILABLE,
    }
    if record.source == "none":
        finding("execution_not_recorded", "no run record: no execution description")
    elif record.status == "unknown":
        finding("execution_not_recorded", "listing import: no execution description, completion state unknown")
    if record.status == "failed":
        finding("execution_failed", "status failed in the run record; nothing downstream is a divergence")
    table = None
    role_compared = compared_role(profile)
    software_names = profile.output_contract.get("declared") or {}
    for role in profile.output_contract.get("required_outputs", []):
        file, how = _locate(run_dir, record, role, profile, explicit)
        row = {
            "role": role,
            "software_output": software_names.get(role),
            "file": None,
            "how": how,
            "bytes": None,
            "rows": None,
            "sha256": None,
            "status": PASS,
        }
        outputs.append(row)
        if file is None or not file.exists():
            row["status"] = FAIL
            finding("missing_output", f"{role}: {how}" if file is None else f"{role}: {file.name} absent")
            continue
        row["file"], row["bytes"] = (
            file.relative_to(run_dir.resolve()).as_posix() if file.is_relative_to(run_dir.resolve()) else file.name,
            file.stat().st_size,
        )
        if row["bytes"] == 0:
            row["status"] = FAIL
            finding("empty_output", f"{role}: {file.name} has no bytes")
            continue
        row["sha256"] = sha256_of_file(file)
        declared = record.outputs.get(role) if isinstance(record.outputs, dict) else None
        row["declared_sha256"] = (declared or {}).get("sha256")
        if row["declared_sha256"] and row["declared_sha256"] != row["sha256"]:
            row["status"] = FAIL
            finding("digest_mismatch", f"{role}: {file.name} differs from the digest the run record declares")
        try:
            row["rows"] = _rows(file)
        except ImportError:
            raise
        except Exception as exc:  # pyogrio, pandas and json raise library-specific errors for a damaged file
            row["status"] = FAIL
            finding("unreadable_output", f"{role}: {file.name}: {type(exc).__name__}: {exc}")
            continue
        if row["rows"] == 0:
            row["status"] = FAIL
            finding("empty_output", f"{role}: {file.name} has no rows")
            continue
        if role == role_compared:
            table = file
    checks = {
        "table": None,
        "variables": None,
        "support": None,
        "privacy": None,
        "crs": None,
        "consistency": None,
        "expected": None,
    }
    if table is not None:
        support = profile.support
        contract = profile.output_contract
        wanted = contract.get("required_variables", profile.all_fields)
        required_variables = [f for f in profile.all_fields if f in wanted]
        try:
            frame = read_cells(
                table,
                support["cell_id"],
                support["count"],
                profile.aliases,
                support.get("id_range"),
                support.get("id_kind", "integer"),
            )
            checks["support"] = {"status": PASS, "n_cells": int(len(frame))}
        except ValueError as exc:
            frame = None
            checks["support"] = {"status": FAIL, "reason": str(exc)}
            finding("support_invalid", str(exc))
        checks["table"] = table.name
        if frame is not None:
            missing = [f for f in required_variables if f not in frame.columns]
            checks["variables"] = {
                "status": FAIL if missing else PASS,
                "required": required_variables,
                "missing": missing,
            }
            if missing:
                finding("schema_mismatch", "missing " + ", ".join(missing))
            floor = max(int(support.get("min_members_per_cell", 0)), int(rules["privacy"]["min_members_per_cell"]))
            counts = pd.to_numeric(frame[support["count"]], errors="coerce")
            below, unknown = int((counts < floor).sum()), int(counts.isna().sum())
            applicable = unknown < len(frame)
            checks["privacy"] = {
                "status": PASS if applicable else FAIL,
                "floor": floor,
                "cells_below_floor": below,
                "cells_without_count": unknown,
                "cells_after_gate": int(len(frame)) - below - unknown,
            }
            if not applicable:
                finding("privacy_unverifiable", "no cell carries a member count; the floor cannot be applied")
            elif checks["privacy"]["cells_after_gate"] == 0:
                checks["privacy"]["status"] = INCONCLUSIVE
                finding(
                    "check_inconclusive",
                    "every cell is below the member floor or without a count; nothing remains to read",
                )
            declared_crs = contract.get("crs")
            if declared_crs:
                found = _crs(table)
                if found is None:
                    checks["crs"] = {"status": INCONCLUSIVE, "declared": declared_crs, "found": None}
                    finding("check_inconclusive", "coordinate reference system not readable from the table")
                else:
                    equal = found.replace(" ", "").upper() == str(declared_crs).replace(" ", "").upper()
                    checks["crs"] = {"status": PASS if equal else FAIL, "declared": declared_crs, "found": found}
                    if not equal:
                        finding("crs_mismatch", f"declared {declared_crs}, found {found}")
            gated, _ = privacy_gate(frame, floor, support["count"])
            consistency = consistency_checks(gated, profile)
            consistency["gate"], consistency["cells_read"] = profile.consistency_gate, int(len(gated))
            checks["consistency"] = consistency
            if consistency["status"] == INCONSISTENT and profile.consistency_gate == MANDATORY:
                finding("relation_violation", f"{consistency['violations']} violation(s) of the declared relations")
            elif profile.consistency_gate == MANDATORY and consistency["status"] != CONSISTENT:
                finding("check_inconclusive", f"consistency {consistency['status']}: mandatory gate not decidable")
        elif contract.get("crs"):
            checks["crs"] = {
                "status": NOT_AVAILABLE,
                "declared": contract.get("crs"),
                "found": None,
                "reason": "table not readable",
            }
        checks["expected"] = check_expectations(table, frame, record, profile)
        for item in (checks["expected"] or {}).get("items", []):
            if item["status"] == FAIL:
                finding("expectation_mismatch", f"{item['check']}: expected {item['expected']}, found {item['found']}")
            elif item["status"] == INCONCLUSIVE:
                finding("check_inconclusive", f"{item['check']}: {item.get('detail', 'not decidable')}")
    scenarios = sorted({f["scenario"] for f in findings})
    if any(s in FAILING for s in scenarios):
        status = FAIL
    elif any(isinstance(c, dict) and c.get("status") == INCONCLUSIVE for c in checks.values()) or (
        checks["consistency"] is not None
        and profile.consistency_gate == MANDATORY
        and checks["consistency"]["status"] not in (CONSISTENT, INCONSISTENT)
    ):
        status = INCONCLUSIVE
    else:
        status = PASS
    exit_codes = {PASS: EXIT_PASS, FAIL: EXIT_FAIL, INCONCLUSIVE: EXIT_INCONCLUSIVE}
    return {
        "schema": CONFORMANCE_SCHEMA,
        "level": LEVEL,
        "status": status,
        "exit_code": exit_codes[status],
        "profile": profile.identity(),
        "rules": {"version": rules.version, "sha256": rules.sha256},
        "contract_source": profile.output_contract.get("source"),
        "execution": execution,
        "outputs": outputs,
        "checks": checks,
        "findings": findings,
        "scenarios": scenarios,
        "scope": "conformance of the outputs to the contract of the profile; no reference, no statement about "
        "agreement with a reference or correctness",
    }


def write(result: dict, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_atomic(out_dir / "conformance.json", json.dumps(result, indent=1, default=str))
    write_atomic(out_dir / "summary.md", summary_text(result))


def summary_text(result: dict) -> str:
    execution = result["execution"]
    software = execution["software"]
    software_text = (
        software
        if isinstance(software, str)
        else " ".join(str(software.get(k)) for k in ("name", "version", "commit") if software.get(k))
    )
    adjusted = "" if isinstance(software, str) else adjustments_text(software)
    software_text += f" ({adjusted})" if adjusted else ""
    lines = [
        f"# Conformance {result['status']} (level {result['level']}; {result['schema']}; profile "
        f"{result['profile']['id']} {result['profile']['version']})",
        "",
        f"Execution: status {execution['status']}, software {software_text}, "
        f"{fresh_execution_text(execution['fresh_execution'])}",
        "",
    ]
    if result.get("contract_source"):
        lines.append(f"Output contract from: {result['contract_source']}")
    for row in result["outputs"]:
        names = row.get("software_output")
        declared_as = f" = {', '.join(names) if isinstance(names, list) else names}" if names else ""
        rows_text = f"{row['rows']} rows" if row["rows"] is not None else "rows not counted"
        lines.append(
            f"- output {row['role']}{declared_as}: {row['status']} ({row['file'] or '-'}; {row['how']}; "
            f"{row['bytes']} bytes, {rows_text})"
        )
    for finding in result["findings"]:
        lines.append(f"- {finding['scenario']}: {finding['detail']}")
    checks = result["checks"]
    if checks.get("support"):
        lines.append(
            f"Compared table {checks['table']}: support {checks['support']['status']}, variables "
            f"{(checks['variables'] or {}).get('status')}, privacy {(checks['privacy'] or {}).get('status')}, "
            f"crs {(checks['crs'] or {}).get('status', 'not declared')}, consistency "
            f"{(checks['consistency'] or {}).get('status')} ({(checks['consistency'] or {}).get('gate')})"
        )
    for item in (checks.get("expected") or {}).get("items", []):
        lines.append(f"- expected {item['check']}: {item['expected']}; found {item['found']}: {item['status']}")
    lines.append(f"Scope: {result['scope']}")
    return "\n".join(lines) + "\n"


def consistency_checks(frame: pd.DataFrame, profile) -> dict:
    checks = []
    for name, semantics in profile.variables.items():
        if name not in frame.columns:
            continue
        values = pd.to_numeric(frame[name], errors="coerce").to_numpy(float)
        finite = values[np.isfinite(values)]
        if "range" in semantics and len(finite):
            low, high = semantics["range"]
            outside = int(((finite < float(low)) | (finite > float(high))).sum())
            checks.append({"check": f"{name} within [{low}, {high}]", "violations": outside, "n": int(len(finite))})
        if str(semantics.get("kind")) == "integer" and len(finite):
            checks.append(
                {
                    "check": f"{name} is integer",
                    "violations": int((finite != np.round(finite)).sum()),
                    "n": int(len(finite)),
                }
            )
    for relation in profile.data.get("oracle", {}).get("relations", []):
        target = relation.get("variable")
        if target not in frame.columns:
            continue
        y = pd.to_numeric(frame[target], errors="coerce").to_numpy(float)
        if relation.get("product_of"):
            factors = relation["product_of"]
            if all(f in frame.columns for f in factors):
                product = np.prod([pd.to_numeric(frame[f], errors="coerce").to_numpy(float) for f in factors], axis=0)
                ok = np.isclose(y, product, rtol=float(relation.get("rtol", 1e-6)), atol=float(relation.get("atol", 0)))
                finite = np.isfinite(y) & np.isfinite(product)
                checks.append(
                    {
                        "check": f"{target} = product of {', '.join(factors)}",
                        "violations": int((~ok & finite).sum()),
                        "n": int(finite.sum()),
                    }
                )
        if relation.get("not_less_than"):
            other = relation["not_less_than"]
            if other in frame.columns:
                x = pd.to_numeric(frame[other], errors="coerce").to_numpy(float)
                finite = np.isfinite(y) & np.isfinite(x)
                checks.append(
                    {
                        "check": f"{target} >= {other}",
                        "violations": int((y[finite] < x[finite]).sum()),
                        "n": int(finite.sum()),
                    }
                )
    if not checks:
        return {"status": NOT_ASSESSED, "reason": "the profile declares no consistency relation", "checks": []}
    violations = sum(c["violations"] for c in checks)
    return {
        "status": INCONSISTENT if violations else CONSISTENT,
        "checks": checks,
        "n_checks": len(checks),
        "violations": int(violations),
        "reason": "consistency of the candidate with the declared relations; no statement about correctness",
    }
