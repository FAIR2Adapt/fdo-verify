"""Verification levels of one run in one table, read from the files the commands wrote."""

from __future__ import annotations

import json
import os
from pathlib import Path

from fdo_verify.core.status import (
    EXIT_DIAGNOSTIC,
    EXIT_FAIL,
    EXIT_INCONCLUSIVE,
    EXIT_PASS,
    FAIL,
    INCONCLUSIVE,
    NOT_AVAILABLE,
    NOT_EVALUATED,
    PASS,
    TIERS,
)
from fdo_verify.runs.records import adjustments_text, fresh_execution_text, read_run_record, write_atomic

REPORT_SCHEMA = "fdo-verify-levels/2"
NOT_RUN = "NOT_RUN"
FILES = {"conformance": "conformance.json", "verdict": "verdict.json", "comparison": "diagnostic.json"}
LABELS = {"V1": "V1 repeatability", "V2": "V2 reproducibility"}


def _read(folder: Path | None, name: str) -> dict | None:
    if folder is None or not (Path(folder) / name).exists():
        return None
    return json.loads((Path(folder) / name).read_text(encoding="utf-8"))


def _tier_rank(tier: str) -> int:
    return TIERS.index(tier) if tier in TIERS else len(TIERS)


def _same_run(run_id: str | None, found: str | None, what: str) -> None:
    if run_id and found and found != run_id:
        raise ValueError(f"{what} belongs to run {found}, not to this run {run_id}")


def levels_report(
    run_dir: Path,
    conformance_dir: Path | None = None,
    verdict_dir: Path | None = None,
    comparison_dir: Path | None = None,
    out_dir: Path | None = None,
) -> dict:
    record = read_run_record(Path(run_dir))
    software = record.software or {}
    folders = {"conformance": conformance_dir, "verdict": verdict_dir, "comparison": comparison_dir}
    files = {key: _read(folder, FILES[key]) for key, folder in folders.items()}
    conformance, verdict, comparison = files["conformance"], files["verdict"], files["comparison"]
    _same_run(record.run_id, (conformance or {}).get("execution", {}).get("run_id"), FILES["conformance"])
    _same_run(record.run_id, ((verdict or {}).get("candidate") or {}).get("run_id"), FILES["verdict"])
    if comparison:
        digests = {entry.get("sha256") for entry in (record.outputs or {}).values()}
        candidate = (comparison.get("files") or {}).get("candidate") or {}
        if candidate.get("sha256") and candidate["sha256"] not in digests:
            raise ValueError(f"diagnostic.json compares {candidate.get('name')}, which is not an output of this run")
    levels = {"V0": {"status": NOT_RUN}, "V1_V2": {"status": NOT_RUN}, "V3": {"status": NOT_RUN}}
    if conformance:
        levels["V0"] = {
            "status": conformance["status"],
            "n_outputs": len(conformance.get("outputs", [])),
            "findings": list(conformance.get("scenarios", [])),
        }
    if verdict:
        overall, parity = verdict["overall"], verdict.get("parity") or {}
        level = overall.get("level") or {}
        stages = parity.get("stages") or []
        tiers = [s["tier"] for s in stages if s.get("required")] or [s["tier"] for s in stages]
        levels["V1_V2"] = {
            "status": overall["status"],
            "claimed": level.get("claimed"),
            "established": level.get("established"),
            "n_cells": parity.get("n_common_cells"),
            "worst_tier": max(tiers, key=_tier_rank) if tiers else None,
            "earliest_divergence": parity.get("earliest_detected_divergence"),
            "reasons": overall.get("fail_reasons", []) + overall.get("inconclusive_reasons", []),
        }
    if comparison:
        readings = {
            name: {k: v.get(k) for k in ("spearman", "concordance", "scale_ratio_candidate_over_reference")}
            for name, v in (comparison.get("agreement") or {}).get("variables", {}).items()
            if v.get("status") == "READ"
        }
        levels["V3"] = {
            "status": comparison.get("status"),
            "support": (comparison.get("support") or {}).get("status"),
            "n_common_cells": (comparison.get("parity") or {}).get("n_common_cells"),
            "readings": readings,
            "reason": comparison.get("reason"),
        }
    base = Path(out_dir) if out_dir else Path.cwd()
    sources = {
        key: os.path.relpath(Path(folder) / FILES[key], base) if files[key] else None for key, folder in folders.items()
    }
    return {
        "schema": REPORT_SCHEMA,
        "run": Path(run_dir).name,
        "run_id": record.run_id,
        "execution": {"recorded": record.source != "none", "status": record.status},
        "software": {k: software.get(k) or NOT_AVAILABLE for k in ("name", "version", "commit")},
        "software_adjustments": (software.get("adjustments") or {}).get("settings"),
        "fresh_execution": record.fresh_execution,
        "executor": (record.executor or {}).get("role") or NOT_AVAILABLE,
        "levels": levels,
        "sources": sources,
    }


def rows(report: dict) -> list[tuple[str, str, str]]:
    """One (level, status, measured) triple per level: the only rendering of the levels."""
    v0, v12, v3 = report["levels"]["V0"], report["levels"]["V1_V2"], report["levels"]["V3"]
    v0_measured = ""
    if v0["status"] != NOT_RUN:
        v0_measured = f"{v0['n_outputs']} outputs, {len(v0['findings'])} findings" + (
            ": " + ", ".join(v0["findings"]) if v0["findings"] else ""
        )
    v12_measured = ""
    if v12["status"] != NOT_RUN:
        cells = f"{v12['n_cells']} cells" if v12.get("n_cells") is not None else ""
        first = v12.get("earliest_divergence")
        if first:
            v12_measured = f"{cells}; divergence {first['stage']} / {first.get('variable')} ({first['tier']})"
        elif v12["status"] == PASS:
            v12_measured = f"{cells}, {v12.get('worst_tier') or 'no stage compared'}"
        else:
            v12_measured = (v12.get("reasons") or [cells])[0]
    v3_measured = ""
    if v3["status"] == NOT_EVALUATED:
        v3_measured = "no reference"
    elif v3["status"] != NOT_RUN:
        v3_measured = f"{v3.get('n_common_cells')} common cells, support {v3.get('support')}"
    return [
        ("V0 conformance", v0["status"], v0_measured),
        (LABELS.get(v12.get("established"), "V1/V2"), v12["status"], v12_measured),
        ("V3 comparison", v3["status"], v3_measured),
    ]


def exit_code(report: dict) -> int:
    """The worst judged level; readings only when nothing was judged; INCONCLUSIVE when no level ran."""
    judged = [report["levels"]["V0"]["status"], report["levels"]["V1_V2"]["status"]]
    if FAIL in judged:
        return EXIT_FAIL
    if INCONCLUSIVE in judged:
        return EXIT_INCONCLUSIVE
    if PASS in judged:
        return EXIT_PASS
    return EXIT_DIAGNOSTIC if report["levels"]["V3"]["status"] != NOT_RUN else EXIT_INCONCLUSIVE


def summary_text(report: dict) -> str:
    software = report["software"]
    commit = software["commit"][:7] if software["commit"] != NOT_AVAILABLE else NOT_AVAILABLE
    adjusted = adjustments_text({"adjustments": {"settings": report.get("software_adjustments")}})
    lines = [
        f"# fdo-verify levels: {report['run']}",
        f"{software['name']} {software['version']} ({commit}){', ' + adjusted if adjusted else ''}; "
        f"{fresh_execution_text(report['fresh_execution'])}; "
        f"executor {report['executor']}; execution {report['execution']['status']}",
        "",
        "| level | status | measured |",
        "|---|---|---|",
    ]
    lines += [f"| {level} | {status} | {measured} |" for level, status, measured in rows(report)]
    return "\n".join(lines) + "\n"


def write(report: dict, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_atomic(out_dir / "verification_report.json", json.dumps(report, indent=1, default=str))
    write_atomic(out_dir / "verification_report.md", summary_text(report))
