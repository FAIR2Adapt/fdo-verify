"""From axes to one verdict: PASS, FAIL or INCONCLUSIVE, with reasons, scope and exit status."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

import pandas as pd

from fdo_verify.core.status import (
    ALIGNED,
    BINDING_BROKEN,
    CONSISTENT,
    DIFFERENT,
    DIFFERS,
    EXIT_FAIL,
    EXIT_INCONCLUSIVE,
    EXIT_PASS,
    FAIL,
    IMPLIED_MATCH,
    INCOMPATIBLE,
    INCOMPLETE,
    INCONCLUSIVE,
    INCONSISTENT,
    INFORMATIVE,
    INVALID,
    MANDATORY,
    MATCH,
    MISALIGNED,
    MISMATCH,
    NOT_APPLICABLE,
    NOT_AVAILABLE,
    NOT_COMPARABLE,
    PARTIAL,
    PASS,
    PROFILE_PINNED,
    RESOLVED,
    UNKNOWN,
    VALID,
)
from fdo_verify.levels.parity import CALIBRATION_NOTE, NOT_ESTABLISHED
from fdo_verify.runs.records import sha256_of_file, write_atomic

VERDICT_SCHEMA = "fdo-verify-verdict/4"


def established_level(identity: dict, acceptance: dict) -> tuple[str, str]:
    """V2 only when reference and candidate come from different parties; V1 otherwise."""
    executor = (identity.get("candidate_executor") or {}).get("role")
    if not acceptance.get("present"):
        return "V1", "no acceptance act in the reference bundle"
    if acceptance.get("self_accepted"):
        return "V1", "the reference is accepted by the party that executed it"
    reference_executor = acceptance.get("reference_executed_by")
    if not executor or not reference_executor:
        return "V1", "executor role not declared on both sides"
    if executor == reference_executor:
        return "V1", "candidate and reference executed by the same party"
    return (
        "V2",
        f"reference accepted by {acceptance.get('accepted_by')}; candidate executed by {executor}, "
        f"the reference by {reference_executor}",
    )


def decide(axes: dict, profile) -> dict:
    fail, inconclusive, notes = [], [], []
    outcomes = {}  # typed outcome per axis (PASS, FAIL, INCONCLUSIVE, NOT_APPLICABLE, NOT_AVAILABLE)

    def status(axis):
        return (axes.get(axis) or {}).get("status")

    ri = status("reference_integrity")
    if ri == INVALID:
        fail.append("reference bundle fails its own checksums: " + axes["reference_integrity"]["reason"])
        outcomes["reference_integrity"] = FAIL
    elif ri != VALID:
        inconclusive.append("reference integrity not available: " + str(axes["reference_integrity"].get("reason")))
        outcomes["reference_integrity"] = INCONCLUSIVE
    else:
        outcomes["reference_integrity"] = PASS
    pin = status("reference_pin")
    if pin != PROFILE_PINNED:
        inconclusive.append(f"reference pin {pin}: " + axes["reference_pin"]["reason"])
    outcomes["reference_pin"] = PASS if pin == PROFILE_PINNED else INCONCLUSIVE
    notes.append("authenticity of the reference: local pin only; no signature or registry entry is verified")
    outcomes["reference_lifecycle"] = outcomes["reference_independence"] = outcomes["policy"] = NOT_APPLICABLE
    oc = status("output_contract")
    if oc == BINDING_BROKEN:
        fail.append("output contract: " + "; ".join(axes["output_contract"]["reasons"]))
        outcomes["output_contract"] = FAIL
    elif oc == INCOMPLETE:
        details = axes["output_contract"]
        parts = details["reasons"] + [
            f"missing outputs {details['missing_outputs']}" if details["missing_outputs"] else "",
            f"missing variables {details['missing_variables']}" if details["missing_variables"] else "",
        ]
        inconclusive.append("output contract incomplete: " + "; ".join(p for p in parts if p))
        outcomes["output_contract"] = INCONCLUSIVE
    else:
        outcomes["output_contract"] = PASS
    identity_axis = axes.get("identity") or {}
    claimed = profile.claim_level
    established, why = established_level(identity_axis, axes.get("acceptance") or {})
    if claimed == "V2" and established != "V2":
        inconclusive.append(f"level V2 claimed; the evidence supports V1: {why}")
    fresh = identity_axis.get("candidate_fresh_execution")
    if fresh is False:
        inconclusive.append(
            "the candidate reused the outputs of an earlier execution (fresh_execution false): not a repeated execution"
        )
    elif fresh is None:
        notes.append("fresh execution not declared by the candidate record")
    if identity_axis.get("candidate_status") == "failed":
        notes.append(
            "the producer reports the candidate execution as failed: an execution error is judged INCONCLUSIVE, "
            "never DISAGREES"
        )
    idt = status("identity")
    pass_on = str(profile.identity_policy.get("pass_on", "match")).upper()
    if idt == DIFFERS:
        differing = [r["item"] for r in axes["identity"]["items"] if r["status"] == DIFFERS]
        fail.append("identity differs: " + ", ".join(differing))
        outcomes["identity"] = FAIL
    elif idt == MATCH or (idt == PARTIAL and pass_on == PARTIAL):
        outcomes["identity"] = PASS
    else:
        inconclusive.append(f"identity {idt}: required items not all established")
        outcomes["identity"] = INCONCLUSIVE
    self_comparison = bool((axes.get("identity") or {}).get("self_comparison"))
    if self_comparison:
        notes.append(
            "self-comparison: candidate and reference carry the same run identifier; a sanity check of the "
            "tool and the bundle, not another execution (the evidence record says INCONCLUSIVE)"
        )
    if status("semantic_identity") == MISMATCH:
        inconclusive.append("variable semantics declared by the candidate differ from the profile")
        outcomes["semantic_identity"] = INCONCLUSIVE
    elif status("semantic_identity") == UNKNOWN:
        inconclusive.append("variable semantics not establishable")
        outcomes["semantic_identity"] = INCONCLUSIVE
    elif status("semantic_identity") == IMPLIED_MATCH:
        notes.append("semantic identity implied by the software identity; the candidate declares no variable semantics")
        outcomes["semantic_identity"] = PASS
    else:
        outcomes["semantic_identity"] = PASS
    cp = status("compatibility")
    if cp == INCOMPATIBLE:
        fail.append("input incompatible with the case contract")
        outcomes["compatibility"] = FAIL
    elif cp != RESOLVED:
        inconclusive.append(f"input compatibility {cp}: required input roles not all resolved")
        outcomes["compatibility"] = NOT_AVAILABLE if cp == NOT_AVAILABLE else INCONCLUSIVE
    else:
        outcomes["compatibility"] = PASS
    outcomes["trust"] = NOT_APPLICABLE
    # on an unbound file support and parity are descriptive only: INCONCLUSIVE at most
    bound = ((axes.get("output_contract") or {}).get("binding") or {}).get("status") == "BOUND"
    wrong = fail if bound else inconclusive
    wrong_outcome = FAIL if bound else INCONCLUSIVE
    unbound_note = "" if bound else " [descriptive: the compared file is not bound by a finalized record]"
    sp = status("support")
    support = axes.get("support") or {}
    if sp == MISALIGNED:
        wrong.append("support: " + support["reason"] + unbound_note)
        outcomes["support"] = wrong_outcome
    elif sp == PARTIAL:
        notes.append("support PARTIAL: " + support["reason"] + "; " + support.get("claim", ""))
        outcomes["support"] = PASS if bound else INCONCLUSIVE
    elif sp != ALIGNED:
        inconclusive.append(f"support {sp}: " + str(support.get("reason")))
        outcomes["support"] = INCONCLUSIVE
    else:
        outcomes["support"] = PASS if bound else INCONCLUSIVE
    parity = axes.get("parity") or {}
    parity_outcome = PASS if parity.get("stages") else NOT_AVAILABLE
    for stage in parity.get("stages", []):
        if not stage["required"]:
            continue
        if stage["tier"] in ("statistical", "differs"):
            wrong.append(
                f"parity: stage {stage['stage']} is {stage['tier']} (worst variable {stage['worst_variable']})"
                + unbound_note
            )
            parity_outcome = wrong_outcome if parity_outcome != FAIL else FAIL
        elif stage["tier"] == NOT_COMPARABLE:
            inconclusive.append(f"parity: stage {stage['stage']} not comparable ({stage['worst_variable']})")
            parity_outcome = INCONCLUSIVE if parity_outcome == PASS else parity_outcome
        elif stage["tier"] == "not compared":
            inconclusive.append(f"parity: required stage {stage['stage']} has no variable in both tables")
            parity_outcome = INCONCLUSIVE if parity_outcome == PASS else parity_outcome
    if parity.get("status") == NOT_AVAILABLE and sp not in (MISALIGNED,):
        inconclusive.append("parity not computed")
    if parity.get("n_variables_numerical_tier"):
        notes.append(
            f"parity: {parity['n_variables_numerical_tier']} variable(s) at the numerical tier, not bitwise; "
            + CALIBRATION_NOTE
        )
    tolerance = parity.get("tolerance") or {}
    if tolerance and tolerance.get("basis_complete") is False:
        inconclusive.append(
            "tolerance without a declared basis for "
            + ", ".join(tolerance.get("missing_basis", []))
            + ": a tolerance decides nothing until its basis is declared in the rules"
        )
        parity_outcome = INCONCLUSIVE if parity_outcome == PASS else parity_outcome
    if parity.get("stages") and parity_outcome == PASS and not bound:
        parity_outcome = INCONCLUSIVE
    outcomes["parity"] = parity_outcome
    env = axes.get("environment_compatibility") or {}
    outcomes["environment_compatibility"] = NOT_APPLICABLE
    if env.get("status") == DIFFERENT:
        differing = ", ".join(r["item"] for r in env["items"] if r["status"] == DIFFERENT)
        (fail if env.get("gating") else notes).append("environment differs: " + differing)
        if env.get("gating"):
            outcomes["environment_compatibility"] = FAIL
    elif env.get("status") == UNKNOWN:
        notes.append("environment of at least one side not recorded")
        if env.get("gating"):
            outcomes["environment_compatibility"] = INCONCLUSIVE
    elif env.get("gating"):
        outcomes["environment_compatibility"] = PASS
    if "finalize-run" in str(env.get("candidate_source", "")):
        notes.append(
            "environment of the candidate was captured by finalize-run on the finalizing machine after the run; "
            "its comparison says nothing about the machine that executed the model"
        )
    consistency = axes.get("consistency") or {}
    gate, cs = consistency.get("gate"), consistency.get("status")
    outcomes["consistency"] = NOT_APPLICABLE
    if gate == MANDATORY:
        if cs == INCONSISTENT:
            wrong.append(
                f"consistency (mandatory): {consistency.get('violations')} violation(s) of the declared "
                "relations" + unbound_note
            )
            outcomes["consistency"] = wrong_outcome
        elif cs != CONSISTENT:
            inconclusive.append(f"consistency (mandatory) not assessable: {cs}: {consistency.get('reason')}")
            outcomes["consistency"] = INCONCLUSIVE
        else:
            outcomes["consistency"] = PASS if bound else INCONCLUSIVE
    elif gate == INFORMATIVE and cs == INCONSISTENT:
        notes.append(
            f"consistency (informative): {consistency.get('violations')} violation(s) of the declared "
            "relations; not gating under this profile"
        )
    trust = axes.get("trust") or {}
    notes.append(f"trust basis {trust.get('basis')}: {trust.get('note')}")
    lifecycle = axes.get("reference_lifecycle") or {}
    notes.append(f"reference lifecycle state: {lifecycle.get('state')}")
    outcomes["acceptance"] = NOT_APPLICABLE if (axes.get("acceptance") or {}).get("present") else NOT_AVAILABLE
    if fail:
        overall = FAIL
    elif inconclusive:
        overall = INCONCLUSIVE
    else:
        overall = PASS
    exit_codes = {PASS: EXIT_PASS, FAIL: EXIT_FAIL, INCONCLUSIVE: EXIT_INCONCLUSIVE}
    return {
        "status": overall,
        "exit_code": exit_codes[overall],
        "scope": profile.scope,
        "level": {"claimed": claimed, "established": established, "reason": why},
        "support_mode": support.get("mode"),
        "support_claim": support.get("claim"),
        "comparison_kind": SELF_COMPARISON if self_comparison else CROSS_RUN,
        "fail_reasons": fail,
        "inconclusive_reasons": inconclusive,
        "notes": notes,
        "axis_outcomes": outcomes,
    }


def assemble(context, out_dir: Path) -> dict:
    overall = decide(context.axes, context.profile)
    verdict = {
        "schema": VERDICT_SCHEMA,
        "verdict_id": str(uuid.uuid4()),
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "overall": overall,
        "profile": context.profile.identity(),
        "rules": {"version": context.rules.version, "sha256": context.rules.sha256},
        "reference": {
            "case": context.reference.case,
            "software": context.reference.software,
            "run_id": context.reference.run_id,
            "record_source": context.reference.source,
            "record_schema": context.reference.schema,
            "decimal_precision": context.reference.decimal_precision,
        },
        "candidate": {
            "software": context.candidate.software,
            "run_id": context.candidate.run_id,
            "record_source": context.candidate.source,
            "record_schema": context.candidate.schema,
            "finalized": context.candidate.finalized,
            "identity_level": context.candidate.identity_level,
            "decimal_precision": context.candidate.decimal_precision,
            "record_notes": context.candidate.notes,
        },
        **{axis: context.axes.get(axis) for axis in AXES},
        "evidence": context.evidence,
        "notes": context.notes,
    }
    write(verdict, out_dir)
    return verdict


AXES = (
    "reference_integrity",
    "reference_pin",
    "reference_lifecycle",
    "reference_independence",
    "acceptance",
    "policy",
    "compatibility",
    "output_contract",
    "identity",
    "semantic_identity",
    "trust",
    "environment_compatibility",
    "support",
    "parity",
    "consistency",
)


def write(verdict: dict, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_atomic(out_dir / "verdict.json", json.dumps(verdict, indent=1, default=str))
    identity = verdict.get("identity") or {}
    if identity.get("items"):
        pd.DataFrame(identity["items"]).to_csv(out_dir / "identity.csv", index=False)
    parity = verdict.get("parity") or {}
    if parity.get("stages"):
        pd.DataFrame(parity["stages"]).to_csv(out_dir / "triage_verdict.csv", index=False)
        pd.DataFrame(parity["variables"]).to_csv(out_dir / "variables.csv", index=False)
    write_atomic(out_dir / "summary.md", summary_text(verdict))
    write_atomic(out_dir / "evidence_record.json", json.dumps(evidence_record(verdict), indent=1, default=str))


SUMMARY_AXES = (
    "reference_integrity",
    "reference_pin",
    "identity",
    "semantic_identity",
    "compatibility",
    "output_contract",
    "support",
    "environment_compatibility",
    "consistency",
)
TABLE_RESTATEMENTS = (
    "semantic identity implied",
    "environment of at least one side not recorded",
    "trust basis ",
    "reference lifecycle state:",
)
# notes that restate a status of the axis table; kept in verdict.json, not repeated in the summary


def summary_text(verdict: dict) -> str:
    overall = verdict["overall"]
    lines = [
        f"# Verdict: {overall['status']} ({verdict['schema']}; profile {verdict['profile']['id']} "
        f"{verdict['profile']['version']}; rules {verdict['rules']['version']})",
        "",
        f"Scope: {overall['scope']}",
        "",
    ]
    if overall.get("support_claim"):
        lines += [f"Support ({overall.get('support_mode')}): {overall['support_claim']}", ""]
    if overall.get("comparison_kind"):
        lines += [f"Comparison kind: {overall['comparison_kind']}", ""]
    level = overall.get("level") or {}
    if level:
        lines += [f"Level: claimed {level['claimed']}, established {level['established']} ({level['reason']})", ""]
    for reason in overall["fail_reasons"]:
        lines.append(f"- FAIL: {reason}")
    for reason in overall["inconclusive_reasons"]:
        lines.append(f"- INCONCLUSIVE: {reason}")
    axis_rows = [(axis, (verdict.get(axis) or {}).get("status")) for axis in SUMMARY_AXES] + [
        ("reference_lifecycle", (verdict.get("reference_lifecycle") or {}).get("state")),
        ("reference_independence", (verdict.get("reference_independence") or {}).get("status")),
        ("trust basis", (verdict.get("trust") or {}).get("basis")),
    ]
    silent = [axis for axis, status in axis_rows if status in (NOT_APPLICABLE, NOT_AVAILABLE)]
    lines += ["", "| axis | status |", "|---|---|"]
    lines += [f"| {axis} | {status} |" for axis, status in axis_rows if status not in (NOT_APPLICABLE, NOT_AVAILABLE)]
    if silent:
        lines += ["", "Not applicable or not available: " + ", ".join(silent)]
    contract = verdict.get("output_contract") or {}
    binding = contract.get("binding") or {}
    if binding:
        digest = (
            "equal"
            if binding.get("declared_sha256") and binding.get("declared_sha256") == binding.get("actual_sha256")
            else "not established"
        )
        lines += [
            "",
            f"Compared artifact: role {binding.get('role')}, {binding.get('status')}, "
            f"{binding.get('compared_path')} (declared {binding.get('declared_path')}, digest {digest})",
        ]
    parity = verdict.get("parity") or {}
    lines.append("")
    if parity.get("stages"):
        lines.append(
            f"Parity on {parity['n_common_cells']:,} common cells ({parity['n_variables_compared']} variables):"
        )
        for stage in parity["stages"]:
            worst = f" (worst: {stage['worst_variable']})" if stage["worst_variable"] else ""
            flag = "" if stage["required"] else " [not required]"
            lines.append(f"- {stage['stage']}: {stage['tier']}{worst}{flag}")
        first = parity.get("earliest_detected_divergence", parity.get("first_divergence"))
        missing = sum(int(stage.get("n_missing_variables") or 0) for stage in parity["stages"])
        where = "none: every compared stage within the numerical tier" + (
            f" ({missing} required variable(s) missing, not compared)" if missing else ""
        )
        if first:
            where = f"{first['stage']} / {first.get('variable')} ({first['tier']})"
        lines.append("Earliest detected divergence (along the profile's stage order): " + where)
        lines.append(f"Causal explanation: {parity.get('causal_explanation', NOT_ESTABLISHED)}")
        tolerance = parity.get("tolerance") or {}
        if tolerance:
            values = tolerance.get("values", {})
            lines.append(
                f"Tolerance applied: rtol {values.get('numerical_rtol')}, atol {values.get('numerical_atol')} "
                f"(floor {tolerance.get('numerical_atol_floor')}, from declared precision "
                f"{tolerance.get('numerical_atol_from_declared_precision')})"
            )
    else:
        lines.append(f"Parity: {parity.get('status')} ({parity.get('reason')})")
    notes = [n for n in overall["notes"] + verdict.get("notes", []) if not n.startswith(TABLE_RESTATEMENTS)]
    lines += [f"Note: {note}" for note in notes]
    return "\n".join(lines) + "\n"


def exit_code(verdict: dict) -> int:
    return int(verdict["overall"]["exit_code"])


OK, CHANGED, MISSING = "OK", "EVIDENCE_CHANGED", "EVIDENCE_MISSING"


def bind(files: list[tuple]) -> list[dict]:
    """``[(base label, base folder, file[, role])]`` -> ``[{base, path, sha256[, role]}]``."""
    bound = []
    for item in files:
        base, folder, file = item[0], Path(item[1]), Path(item[2])
        resolved, root = file.resolve(), folder.resolve()
        relative = resolved.relative_to(root) if resolved.is_relative_to(root) else Path(file.name)
        entry = {"base": base, "path": relative.as_posix(), "sha256": sha256_of_file(file)}
        if len(item) > 3 and item[3]:
            entry["role"] = str(item[3])
        bound.append(entry)
    return bound


def check(bound: list[dict], bases: dict[str, Path]) -> dict:
    changed, missing, checked = [], [], 0
    for item in bound:
        folder = bases.get(item["base"])
        if folder is None:
            missing.append({**item, "reason": f"no folder given for base '{item['base']}'"})
            continue
        file = Path(folder) / item["path"]
        if not file.exists():
            missing.append({**item, "reason": "file not found"})
            continue
        checked += 1
        if sha256_of_file(file) != item["sha256"]:
            changed.append(item)
    status = CHANGED if changed else (MISSING if missing else OK)
    return {"status": status, "checked": checked, "changed": changed, "missing": missing}


def check_verdict(verdict_dir: Path, bases: dict[str, Path]) -> dict:
    verdict = json.loads((Path(verdict_dir) / "verdict.json").read_text(encoding="utf-8"))
    return check(verdict.get("evidence", []), bases)


# Evidence record: the statement a downstream consumer reads about one comparison
EVIDENCE_RECORD_SCHEMA = "fdo-verify-evidence-record/2"
AGREES, DISAGREES = "AGREES", "DISAGREES"
SELF_COMPARISON, CROSS_RUN = "self-comparison", "cross-run"


def agreement_status(verdict: dict) -> tuple[str, str]:
    """AGREES, PARTIAL, DISAGREES or INCONCLUSIVE with its reason; the level is stated separately."""
    from fdo_verify.core.status import FAIL, INCONCLUSIVE, PARTIAL, PASS

    overall = verdict["overall"]
    support = verdict.get("support") or {}
    if overall["status"] == FAIL:  # FAIL takes precedence over INCONCLUSIVE
        return DISAGREES, "; ".join(overall.get("fail_reasons") or []) or "verdict FAIL"
    if overall.get("comparison_kind") == SELF_COMPARISON:
        return INCONCLUSIVE, (
            "self-comparison: candidate and reference carry the same run identifier; a sanity "
            "check of the tool and the bundle, not another execution"
        )
    if overall["status"] == PASS:
        if support.get("status") == PARTIAL:
            return PARTIAL, "PASS on the common cells only: " + str(support.get("claim"))
        return AGREES, f"PASS: {support.get('claim')}; every required stage within the numerical tier"
    return INCONCLUSIVE, "; ".join(overall.get("inconclusive_reasons") or []) or "verdict INCONCLUSIVE"


def _divergence(verdict: dict) -> dict | None:
    """The earliest detected divergence of the parity axis with its causal explanation."""
    parity = verdict.get("parity") or {}
    first = parity.get("earliest_detected_divergence")
    if not first:
        return None
    return {**first, "causal_explanation": parity.get("causal_explanation")}


def evidence_record(verdict: dict) -> dict:
    """``evidence_record.json``: claim slot (filled by the consumer), reference and run identifiers."""
    overall, parity = verdict["overall"], verdict.get("parity") or {}
    binding = (verdict.get("output_contract") or {}).get("binding") or {}
    support = verdict.get("support") or {}
    role = binding.get("role")
    reference_digest = next(
        (
            e.get("sha256")
            for e in verdict.get("evidence", [])
            if e.get("base") == "reference" and e.get("role") == role
        ),
        None,
    )
    status, reason = agreement_status(verdict)
    return {
        "schema": EVIDENCE_RECORD_SCHEMA,
        "claim_id": None,
        "claim_note": "set by the consumer that attaches this record to a claim; the verifier names no claim",
        "verdict_id": verdict.get("verdict_id"),
        "created": verdict.get("created"),
        "reference_id": (verdict.get("reference") or {}).get("run_id"),
        "run_id": (verdict.get("candidate") or {}).get("run_id"),
        "verification_profile_id": verdict["profile"]["id"],
        "verification_profile_version": verdict["profile"]["version"],
        "verification_profile_hash": verdict["profile"]["policy_sha256"],
        "comparison_rule": {
            "rules_version": verdict["rules"]["version"],
            "rules_sha256": verdict["rules"]["sha256"],
            "support_policy": support.get("policy"),
            "support_mode": overall.get("support_mode"),
            "tolerance": parity.get("tolerance"),
        },
        "comparison_result": {
            "status": overall["status"],
            "exit_code": overall["exit_code"],
            "support_claim": overall.get("support_claim"),
            "stages": [{"stage": s["stage"], "tier": s["tier"]} for s in parity.get("stages", [])],
            "earliest_detected_divergence": parity.get("earliest_detected_divergence"),
            "causal_explanation": parity.get("causal_explanation", "NOT_ESTABLISHED"),
        },
        "artifact_digests": {
            "compared_role": role,
            "candidate": {
                "path": binding.get("compared_path"),
                "sha256": binding.get("actual_sha256"),
                "binding": binding.get("status"),
            },
            "reference": {"path": support.get("reference_file"), "sha256": reference_digest},
        },
        "agreement_status": status,
        "level": (overall.get("level") or {}).get("established"),
        "agreement_status_reason": reason,
        "comparison_kind": overall.get("comparison_kind"),
        "axis_outcomes": overall.get("axis_outcomes"),
        "execution_status": (verdict.get("identity") or {}).get("candidate_status"),
        "earliest_detected_divergence": _divergence(verdict),
        "trust_basis": (verdict.get("trust") or {}).get("basis"),
        "reference_lifecycle": (verdict.get("reference_lifecycle") or {}).get("state"),
        "reference_independence": (verdict.get("reference_independence") or {}).get("status"),
        "scientific_validation": "NOT_ASSESSED: an agreement status says nothing about scientific correctness",
    }
