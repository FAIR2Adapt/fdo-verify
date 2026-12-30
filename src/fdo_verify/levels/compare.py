"""Orchestration of one comparison: read the records, run the verification tests, bind the evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

from fdo_verify.core.cells import align, find_cells_file, privacy_gate, read_cells
from fdo_verify.core.rules import RULES_FILE, load_rules
from fdo_verify.core.status import (
    DECLARED_MATCH,
    DIFFERS,
    IMPLIED_MATCH,
    INCOMPATIBLE,
    MATCH,
    MISMATCH,
    NOT_APPLICABLE,
    NOT_ASSESSED,
    NOT_AVAILABLE,
    PARTIAL,
    PLATFORM_ATTESTED,
    RESOLVED,
    SELF_REPORTED,
    UNKNOWN,
)
from fdo_verify.levels.conformance import consistency_checks
from fdo_verify.levels.parity import compare_stages, precision_atol
from fdo_verify.levels.verdict import assemble, bind
from fdo_verify.runs.records import (
    RECORD_FILE,
    RunRecord,
    canonical_json,
    compare_environments,
    read_run_record,
    sha256_of_file,
)
from fdo_verify.runs.reference import (
    LIFECYCLE,
    MANIFEST,
    bind_artifact,
    check_output_contract,
    compared_role,
    independence,
    pin_status,
    read_acceptance,
    read_lifecycle,
    resolve_inside,
    verify_manifest,
)

SEMANTIC_KEYS = ("kind", "unit", "support", "smoothing")
MISSING = (None, "", {}, [])


def _row(rows: list, name: str, expected, found, required: bool) -> None:
    if found in MISSING or expected in MISSING:
        status = UNKNOWN
    else:
        status = MATCH if str(found) == str(expected) else DIFFERS
    rows.append({"item": name, "reference": expected, "candidate": found, "status": status, "required": required})


def _adjustment_rows(rows: list, candidate: RunRecord, reference: RunRecord, required: set) -> None:
    """Run-time replacements of software functions."""
    expected, found = ((side.software or {}).get("adjustments") for side in (reference, candidate))
    if expected is not None or found is not None or "software.adjustments" in required:
        texts = [canonical_json(side["settings"]) if side else None for side in (expected, found)]
        _row(rows, "software.adjustments", *texts, True)
    codes = [canonical_json(side["code"]) if side and side.get("code") else None for side in (expected, found)]
    if any(codes) or "software.adjustments_code" in required:
        _row(rows, "software.adjustments_code", *codes, "software.adjustments_code" in required)


def identity_items(candidate: RunRecord, reference: RunRecord, required: list[str]) -> list[dict]:
    rows: list[dict] = []
    required = set(required)
    for key in ("name", "version", "commit"):
        name = f"software.{key}"
        _row(rows, name, reference.software.get(key), candidate.software.get(key), name in required)
    _adjustment_rows(rows, candidate, reference, required)
    _row(
        rows,
        "effective_config_digest",
        reference.effective_config.get("sha256"),
        candidate.effective_config.get("sha256"),
        "effective_config_digest" in required,
    )
    _row(
        rows,
        "decimal_precision",
        reference.decimal_precision,
        candidate.decimal_precision,
        "decimal_precision" in required,
    )
    found = {i.get("role") or i.get("name"): i for i in candidate.inputs}
    found.update({i.get("name"): i for i in candidate.inputs if i.get("name")})
    for item in reference.inputs:
        label = item.get("role") or item.get("name")
        algo = "sha256" if item.get("sha256") else ("md5" if item.get("md5") else None)
        if algo is None:
            continue
        other = found.get(item.get("name")) or found.get(item.get("role")) or {}
        _row(rows, f"input.{label}.{algo}", item[algo], other.get(algo), f"input.{label}" in required)
        published = {
            source.get("name"): source for source in other.get("derived_from") or [] if isinstance(source, dict)
        }
        for source in item.get("derived_from") or []:
            if isinstance(source, dict) and source.get("sha256"):
                _row(
                    rows,
                    f"source.{label}.{source.get('name')}.sha256",
                    source["sha256"],
                    (published.get(source.get("name")) or {}).get("sha256"),
                    f"source.{label}" in required,
                )
    for role, step in (reference.postprocessing or {}).items():
        other = (candidate.postprocessing or {}).get(role) or {}
        _row(
            rows,
            f"postprocessing.{role}",
            (step or {}).get("sha256"),
            other.get("sha256"),
            f"postprocessing.{role}" in required,
        )
    for name in sorted(set(reference.adapters or {}) | set(candidate.adapters or {})):
        if f"adapter.{name}" in required:  # opt-in: the version of a named adapter as an identity item
            _row(
                rows,
                f"adapter.{name}.version",
                ((reference.adapters or {}).get(name) or {}).get("version"),
                ((candidate.adapters or {}).get(name) or {}).get("version"),
                True,
            )
    return rows


def identity_status(items: list[dict]) -> str:
    """DIFFERS if anything differs; MATCH when every required item matches; PARTIAL when some do; UNKNOWN."""
    statuses = {r["status"] for r in items}
    if DIFFERS in statuses:
        return DIFFERS
    required = [r for r in items if r["required"]]
    matched = [r for r in required if r["status"] == MATCH]
    if required and len(matched) == len(required):
        return MATCH
    return PARTIAL if matched else UNKNOWN


def trust_basis(record: RunRecord) -> dict:
    """Self-reported unless the record names attestation evidence; a claim without evidence is downgraded."""
    trust = dict(record.trust or {})
    basis, evidence = trust.get("basis"), trust.get("evidence")
    if basis == PLATFORM_ATTESTED and evidence:
        return {
            "basis": PLATFORM_ATTESTED,
            "evidence": evidence,
            "note": "attestation reference recorded; not checked by this tool",
        }
    note = "record written by the producing site; no platform attestation"
    if basis == PLATFORM_ATTESTED and not evidence:
        note = "record claims a platform attestation without evidence: read as self-reported"
    return {"basis": SELF_REPORTED, "evidence": None, "note": note}


def semantic_identity(candidate: RunRecord, profile, fields: list[str], software_status: str) -> dict:
    """DECLARED_MATCH when the candidate declares the profile's semantics for every compared variable."""
    rows = []
    declared = candidate.variables or {}
    for name in fields:
        expected = {k: v for k, v in profile.variables.get(name, {}).items() if k in SEMANTIC_KEYS}
        found = declared.get(name)
        if not isinstance(found, dict):
            rows.append({"variable": name, "status": UNKNOWN, "differences": []})
            continue
        differences = [k for k in expected if k in found and str(found[k]) != str(expected[k])]
        rows.append(
            {"variable": name, "status": MISMATCH if differences else DECLARED_MATCH, "differences": differences}
        )
    statuses = {r["status"] for r in rows}
    if MISMATCH in statuses:
        status, reason = MISMATCH, "a declared semantic differs from the profile"
    elif rows and statuses == {DECLARED_MATCH}:
        status, reason = DECLARED_MATCH, "every compared variable declares the profile's semantics"
    elif software_status == MATCH and statuses <= {UNKNOWN, DECLARED_MATCH}:
        status, reason = (
            IMPLIED_MATCH,
            (
                "implied by the software identity (same name, version and commit as the "
                "reference), no contrary declaration; the candidate declares no semantics"
            ),
        )
    else:
        status, reason = UNKNOWN, "candidate declares no variable semantics and its software identity is not MATCH"
    return {"status": status, "reason": reason, "items": rows}


@dataclass
class Binding:
    role: str
    status: str
    name: str | None = None
    checksum: str | None = None
    pid: str | None = None
    contract: str | None = None
    reason: str = ""


def _aggregate(bindings: list[Binding], roles: list[str]) -> str:
    statuses = {b.status for b in bindings}
    if INCOMPATIBLE in statuses:
        return INCOMPATIBLE
    if not roles:
        return UNKNOWN
    if statuses == {RESOLVED}:
        return RESOLVED
    if RESOLVED in statuses or PARTIAL in statuses:
        return PARTIAL
    return UNKNOWN


class LocalResolver:
    name = "local"

    def resolve(self, record: RunRecord, profile) -> dict:
        roles = profile.inputs.get("required_roles", [])
        contracts = profile.inputs.get("contracts", {})
        by_role = {}
        for recorded_input in record.inputs:
            by_role.setdefault(recorded_input.get("role"), recorded_input)
        bindings = []
        for role in roles:
            recorded_input = by_role.get(role)
            if recorded_input is None:
                bindings.append(Binding(role, UNKNOWN, reason="not declared in the record"))
                continue
            checksum = recorded_input.get("sha256") or recorded_input.get("md5")
            expected = contracts.get(role)
            declared = recorded_input.get("contract")
            if expected and declared and declared != expected:
                bindings.append(
                    Binding(
                        role,
                        INCOMPATIBLE,
                        recorded_input.get("name"),
                        checksum,
                        recorded_input.get("pid"),
                        declared,
                        f"declared contract {declared!r}, the profile expects {expected!r}",
                    )
                )
            elif checksum:
                bindings.append(
                    Binding(
                        role,
                        RESOLVED,
                        recorded_input.get("name"),
                        checksum,
                        recorded_input.get("pid"),
                        declared,
                        "declared with a checksum",
                    )
                )
            else:
                bindings.append(
                    Binding(
                        role,
                        PARTIAL,
                        recorded_input.get("name"),
                        None,
                        recorded_input.get("pid"),
                        declared,
                        "declared without a checksum",
                    )
                )
        if not roles:
            bindings = [Binding("(none)", UNKNOWN, reason="profile requires no input role")]
        return {"status": _aggregate(bindings, roles), "resolver": self.name, "bindings": [asdict(b) for b in bindings]}


@dataclass
class Context:
    run_dir: Path
    reference_dir: Path
    profile: object
    rules: object
    candidate: RunRecord
    reference: RunRecord
    cells: Path | None = None
    axes: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    binding: dict | None = None
    candidate_frame: pd.DataFrame | None = None
    reference_frame: pd.DataFrame | None = None
    candidate_file: Path | None = None
    reference_file: Path | None = None


class ReferenceIntegrity:
    name = "reference_integrity"

    def run(self, context: Context) -> None:
        manifest = verify_manifest(context.reference_dir)
        context.axes["reference_integrity"] = manifest
        context.axes["reference_pin"] = pin_status(manifest["manifest_sha256"], context.profile)
        lifecycle = read_lifecycle(context.reference_dir)
        context.axes["reference_lifecycle"] = {
            "state": lifecycle.get("state"),
            "created": lifecycle.get("created"),
            "note": lifecycle.get("note"),
        }
        context.axes["reference_independence"] = independence(
            lifecycle, context.reference.software, context.candidate.software
        )
        context.axes["acceptance"] = read_acceptance(context.reference_dir)


class Policy:
    name = "policy"

    def run(self, context: Context) -> None:
        requested = context.candidate.requested_profile or {}
        if requested:
            context.notes.append(
                "the candidate record requests a profile or tolerances; ignored, the case profile and "
                "the package rules apply"
            )
        if context.candidate.rules and context.candidate.rules.get("sha256") not in (None, context.rules.sha256):
            context.notes.append(
                "the candidate record was written under other acceptance rules; the package rules apply"
            )
        bundle_profile = dict(context.reference.profile or {})
        if bundle_profile.get("id") not in (None, context.profile.id):
            context.notes.append(
                f"the bundle was built for profile {bundle_profile.get('id')}; it is judged under "
                f"{context.profile.id}, which the bundle lists as an approved profile"
            )
        context.axes["policy"] = {
            "profile": context.profile.identity(),
            "bundle_profile": bundle_profile,
            "approved_profiles": list(context.reference.approved_profiles or []),
            "rules": {"version": context.rules.version, "sha256": context.rules.sha256},
            "candidate_requested": requested,
        }


class Identity:
    name = "identity"

    def run(self, context: Context) -> None:
        items = identity_items(context.candidate, context.reference, context.profile.identity_policy["required"])
        status = identity_status(items)
        software = [r["status"] for r in items if r["item"].startswith("software.")]
        software_status = MATCH if software and set(software) == {MATCH} else UNKNOWN
        context.axes["identity"] = {
            "status": status,
            "items": items,
            "candidate_level": context.candidate.identity_level,
            "reference_level": context.reference.identity_level,
            "candidate_source": context.candidate.source,
            "candidate_run_id": context.candidate.run_id,
            "candidate_finalized": context.candidate.finalized,
            "candidate_status": context.candidate.status,
            "candidate_executor": dict(context.candidate.executor or {}),
            "candidate_fresh_execution": context.candidate.fresh_execution,
            "required": list(context.profile.identity_policy["required"]),
            "self_comparison": bool(context.candidate.run_id and context.candidate.run_id == context.reference.run_id),
        }
        context.axes["trust"] = trust_basis(context.candidate)
        context.axes["semantic_identity"] = semantic_identity(
            context.candidate, context.profile, context.profile.all_fields, software_status
        )


class Compatibility:
    name = "compatibility"

    def run(self, context: Context) -> None:
        context.axes["compatibility"] = LocalResolver().resolve(context.candidate, context.profile)


class Environment:
    name = "environment_compatibility"

    def run(self, context: Context) -> None:
        policy = context.profile.environment
        result = compare_environments(
            context.candidate.environment, context.reference.environment, policy.get("items") or None
        )
        result["gating"] = bool(policy.get("gating", False))
        result["candidate_source"] = str(context.candidate.environment.get("captured_by") or "recorded by the producer")
        result["reference_source"] = str(context.reference.environment.get("captured_by") or "recorded by the producer")
        context.axes["environment_compatibility"] = result


class ArtifactBinding:
    """Which file of the run folder is compared: the declared artifact of the compared output role, or nothing."""

    name = "artifact_binding"

    def run(self, context: Context) -> None:
        patterns = context.profile.support["file_patterns"]
        context.binding = bind_artifact(
            context.run_dir,
            context.candidate,
            compared_role(context.profile),
            context.cells,
            finder=lambda folder: find_cells_file(folder, patterns),
        )
        context.candidate_file = context.binding["file"]


class SupportAlignment:
    name = "support"

    def run(self, context: Context) -> None:
        support = context.profile.support
        min_members = max(
            int(support.get("min_members_per_cell", 0)), int(context.rules["privacy"]["min_members_per_cell"])
        )
        privacy = {}
        declared = context.reference.outputs.get(compared_role(context.profile), {})
        reference_file = None
        if declared.get("path"):
            reference_file, reason = resolve_inside(context.reference_dir, declared["path"])
            if reference_file is None:
                context.axes["support"] = {"status": "INVALID", "reason": f"reference bundle: {reason}"}
                return
        if reference_file is None or not reference_file.exists():
            public = context.reference_dir / "public"
            reference_file = find_cells_file(public, support["file_patterns"]) if public.exists() else None
        if reference_file is None:
            context.axes["support"] = {"status": UNKNOWN, "reason": "reference bundle has no public cell file"}
            return
        candidate_file = context.candidate_file
        if candidate_file is None:
            reason = "; ".join(context.binding["reasons"]) if context.binding else "no candidate file"
            context.axes["support"] = {"status": UNKNOWN, "reason": f"no candidate cell table read: {reason}"}
            return
        kind = support.get("id_kind", "integer")
        try:
            candidate_cells = read_cells(
                candidate_file,
                support["cell_id"],
                support["count"],
                context.profile.aliases,
                support.get("id_range"),
                kind,
            )
        except ValueError as exc:
            context.axes["support"] = {"status": "INVALID", "reason": str(exc)}
            return
        reference_cells = read_cells(
            reference_file, support["cell_id"], support["count"], context.profile.aliases, support.get("id_range"), kind
        )
        candidate_cells, privacy["candidate"] = privacy_gate(candidate_cells, min_members, support["count"])
        reference_cells, privacy["reference"] = privacy_gate(reference_cells, min_members, support["count"])
        context.candidate_frame, context.reference_frame = candidate_cells, reference_cells
        context.reference_file = reference_file
        result = align(candidate_cells, reference_cells, support, context.profile.all_fields)
        result["privacy"] = privacy
        result["candidate_file"] = context.binding["compared_path"] if context.binding else candidate_file.name
        result["candidate_sha256"] = sha256_of_file(candidate_file)
        result["reference_file"] = reference_file.relative_to(context.reference_dir.resolve()).as_posix()
        context.axes["support"] = result


class OutputContract:
    name = "output_contract"

    def run(self, context: Context) -> None:
        columns = list(context.candidate_frame.columns) if context.candidate_frame is not None else None
        context.axes["output_contract"] = check_output_contract(
            context.run_dir, context.candidate, context.profile, columns, context.binding
        )


class Parity:
    name = "parity"

    def run(self, context: Context) -> None:
        if context.candidate_frame is None or context.axes["support"]["status"] == "INVALID":
            context.axes["parity"] = {"status": NOT_AVAILABLE, "reason": "no aligned cell tables"}
            return
        atol = precision_atol(context.candidate.decimal_precision, context.reference.decimal_precision)
        parity = compare_stages(
            context.candidate_frame,
            context.reference_frame,
            context.profile,
            context.rules["tolerance"],
            atol,
            context.rules.get("tolerance_basis"),
        )
        parity["status"] = (
            "WITHIN_NUMERICAL_TIER"
            if not parity["required_stages_not_within_numerical_tier"]
            else "OUTSIDE_NUMERICAL_TIER"
        )
        context.axes["parity"] = parity


class Consistency:
    """Consistency relations declared by the profile, evaluated on the candidate alone."""

    name = "consistency"

    def run(self, context: Context) -> None:
        gate = context.profile.consistency_gate
        if gate == "not_applicable":
            context.axes["consistency"] = {
                "status": NOT_APPLICABLE,
                "gate": gate,
                "reason": "the profile declares consistency checks not applicable",
            }
            return
        if context.candidate_frame is None:
            context.axes["consistency"] = {"status": NOT_ASSESSED, "gate": gate, "reason": "no candidate cell table"}
            return
        result = consistency_checks(context.candidate_frame, context.profile)
        result["gate"] = gate
        context.axes["consistency"] = result


DEFAULT_TESTS = (
    ReferenceIntegrity(),
    Policy(),
    Identity(),
    Compatibility(),
    Environment(),
    ArtifactBinding(),
    SupportAlignment(),
    OutputContract(),
    Parity(),
    Consistency(),
)


class PolicyMismatch(RuntimeError):
    pass


def check_policy(reference, profile, rules) -> None:
    recorded = reference.rules or {}
    if recorded.get("version") not in (None, rules.version):
        raise PolicyMismatch(
            f"reference bundle was made under rules {recorded.get('version')}; this package applies "
            f"{rules.version}: rebuild the bundle"
        )
    if recorded.get("sha256") not in (None, rules.sha256):
        raise PolicyMismatch(
            "reference bundle was made under rules with another file hash: the rules were edited without a version bump"
        )
    recorded_profile = reference.profile or {}
    approved = approved_policies(reference)
    if not approved:
        return  # bundle without a profile statement: only the rules are checked
    if profile.id not in approved:
        raise PolicyMismatch(
            f"profile {profile.id} is not approved by the reference bundle (approved: "
            f"{', '.join(sorted(approved))}); a sibling profile is approved only when the bundle "
            "was built with it present in the case folder"
        )
    if approved[profile.id] != profile.policy_sha256:
        raise PolicyMismatch(
            f"the policy of profile {profile.id} differs from the version the reference bundle "
            f"approves (bundle built under {recorded_profile.get('version')!s} of the base profile): "
            "rebuild the bundle after a policy change"
        )


def approved_policies(reference) -> dict:
    """``{profile id: policy sha256}`` of the profiles the bundle approves."""
    approved = {}
    for entry in reference.approved_profiles or []:
        if isinstance(entry, dict) and entry.get("id"):
            approved[str(entry["id"])] = entry.get("policy_sha256")
    recorded = reference.profile or {}
    if recorded.get("id"):
        rid = str(recorded["id"])
        if rid in approved and approved[rid] != recorded.get("policy_sha256"):
            approved[rid] = None  # the record contradicts itself: no profile of that id can match
        else:
            approved[rid] = recorded.get("policy_sha256")
    return approved


def compare_runs(run_dir: Path, reference_dir: Path, out_dir: Path, profile, cells: Path | None = None) -> dict:
    run_dir, reference_dir, out_dir = Path(run_dir), Path(reference_dir), Path(out_dir)
    if not run_dir.is_dir():
        raise FileNotFoundError(f"run folder not found: {run_dir}")
    rules = load_rules()
    reference = read_run_record(reference_dir)
    if reference.source == "none":
        raise FileNotFoundError(f"reference bundle {reference_dir} has no {RECORD_FILE}")
    check_policy(reference, profile, rules)
    candidate = read_run_record(run_dir)
    context = Context(
        run_dir=run_dir,
        reference_dir=reference_dir,
        profile=profile,
        rules=rules,
        candidate=candidate,
        reference=reference,
        cells=cells,
    )
    for test in DEFAULT_TESTS:
        test.run(context)
    role = compared_role(profile)
    files = [("reference", reference_dir, reference_dir / RECORD_FILE, "run_record")]
    for name in (MANIFEST, LIFECYCLE):
        if (reference_dir / name).exists():
            files.append(("reference", reference_dir, reference_dir / name, name))
    if context.reference_file is not None:
        files.append(("reference", reference_dir, context.reference_file, role))
    if context.candidate_file is not None:
        files.append(
            (
                "run",
                run_dir,
                context.candidate_file,
                role if (context.binding or {}).get("status") == "BOUND" else f"{role} (unbound)",
            )
        )
    if (run_dir / RECORD_FILE).exists():
        files.append(("run", run_dir, run_dir / RECORD_FILE, "run_record"))
    if profile.path is not None:
        files.append(("profile", profile.path.parent, profile.path, "verification_profile"))
    files.append(("rules", RULES_FILE.parent, RULES_FILE, "rules"))
    context.evidence = bind(files)
    return assemble(context, out_dir)
