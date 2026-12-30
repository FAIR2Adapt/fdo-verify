"""Reference bundles (schema 2): ``run_record.json``, ``reference.json``, ``public/`` (public-tier artifacts only)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path, PurePosixPath

from fdo_verify.core.rules import rules_identity
from fdo_verify.core.status import (
    BINDING_BROKEN,
    COMPLETE,
    INCOMPLETE,
    INDEPENDENT_IMPLEMENTATION,
    INVALID,
    NOT_AVAILABLE,
    PENDING,
    PIN_MISMATCH,
    PROFILE_PINNED,
    SAME_IMPLEMENTATION,
    SELF_REFERENTIAL,
    UNKNOWN,
    UNPINNED,
    VALID,
)
from fdo_verify.runs.records import (
    RECORD_FILE,
    RunRecord,
    now,
    output_manifest,
    read_run_record,
    sha256_of_file,
    write_run_record,
)


def write_bundle(
    out_dir: Path,
    record: RunRecord,
    public_files: dict[str, Path],
    lifecycle: dict,
    profile,
    readme: str,
    approved: list | None = None,
) -> str:
    """Writes the bundle and returns the SHA-256 of its checksum file (the value a profile pins)."""
    out_dir = Path(out_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "public").mkdir(parents=True)
    outputs = {}
    for role, source in public_files.items():
        target = out_dir / "public" / Path(source).name
        shutil.copy2(source, target)
        outputs[role] = target.relative_to(out_dir).as_posix()
    record.outputs = output_manifest(out_dir, outputs)
    record.profile = {"id": profile.id, "version": profile.version, "policy_sha256": profile.policy_sha256}
    builder = {**record.profile, "file": profile.path.name if profile.path else None}
    record.approved_profiles = [builder] + [a for a in (approved or []) if a.get("id") != profile.id]
    record.rules = rules_identity()
    if not record.finalized:
        raise ValueError("the reference record must be finalized (run_id, completed, outputs) before bundling")
    write_run_record(out_dir / RECORD_FILE, record)
    lifecycle = {**lifecycle, "profile": record.profile, "approved_profiles": record.approved_profiles}
    (out_dir / LIFECYCLE).write_text(json.dumps(lifecycle, indent=1), encoding="utf-8")
    (out_dir / "README.md").write_text(readme, encoding="utf-8")
    return write_manifest(out_dir)


def build_from_run(
    run_dir: Path,
    out_dir: Path,
    profile,
    acceptance: dict,
    roles: list[str] | None = None,
    state: str = "provisional",
    origin: str = "same_implementation",
) -> str:
    """Bundle of a finalized run folder; returns the digest a profile pins."""
    run_dir = Path(run_dir)
    record = read_run_record(run_dir)
    if not record.finalized:
        raise ValueError(f"{run_dir}: the run record is not finalized (import-run or finalize-run first)")
    roles = list(roles or [compared_role(profile)])
    missing = [r for r in roles if r not in record.outputs]
    if missing:
        raise ValueError(f"{run_dir}: output role(s) not in the record: {', '.join(missing)}")
    public_files = {role: run_dir / record.outputs[role]["path"] for role in roles}
    record.origin = {"implementation": record.software.get("name"), "independence": origin}
    lifecycle = {
        "state": state,
        "created": now(),
        "origin": record.origin,
        "note": "reference built from a finalized run folder; scientific validation not assessed",
    }
    readme = (
        f"Reference bundle of profile {profile.id} {profile.version}, built from run {record.run_id}.\n"
        f"Public-tier files under public/; acceptance act in {ACCEPTANCE}; integrity in checksums.sha256.\n"
    )
    write_bundle(out_dir, record, public_files, lifecycle, profile, readme)
    act = {**acceptance, "reference_run_id": record.run_id, "accepted_on": acceptance.get("accepted_on") or now()}
    act.setdefault("reference_executed_by", (record.executor or {}).get("role"))
    act["self_accepted"] = bool(act.get("self_accepted")) or act.get("accepted_by") == act.get("reference_executed_by")
    (Path(out_dir) / ACCEPTANCE).write_text(json.dumps(act, indent=1), encoding="utf-8")
    return write_manifest(Path(out_dir))


def sibling_profiles(case_root: Path) -> list[dict]:
    """The profiles of the case folder that judge the case bundle."""
    from fdo_verify.core.profile import PROFILE_FILE, load_profile

    case_root = Path(case_root)
    base = load_profile(case_root / PROFILE_FILE)
    approved = []
    for path in sorted(case_root.glob("verification_profile*.toml")):
        sibling = load_profile(path)
        if sibling.id == base.id or sibling.bundle_profile_id == base.id:
            approved.append(
                {
                    "id": sibling.id,
                    "version": sibling.version,
                    "policy_sha256": sibling.policy_sha256,
                    "file": path.name,
                }
            )
    return approved


def pin_profiles(case_root: Path, digest: str) -> list[str]:
    """Pins the digest in the case profile and in every sibling profile of the case."""
    from fdo_verify.core.profile import PROFILE_FILE, load_profile, pin_anchor

    case_root = Path(case_root)
    base = load_profile(case_root / PROFILE_FILE)
    pinned = []
    for path in sorted(case_root.glob("verification_profile*.toml")):
        sibling = load_profile(path)
        if sibling.id == base.id or sibling.bundle_profile_id == base.id:
            pin_anchor(path, digest)
            pinned.append(path.name)
    return pinned


MANIFEST = "checksums.sha256"
LIFECYCLE = "reference.json"
ACCEPTANCE = "acceptance.json"
LIFECYCLE_STATES = ("provisional", "reviewed", "frozen")


def write_manifest(bundle: Path) -> str:
    bundle = Path(bundle)
    lines = [
        f"{sha256_of_file(p)}  {p.relative_to(bundle).as_posix()}"
        for p in sorted(bundle.rglob("*"))
        if p.is_file() and p.name != MANIFEST
    ]
    (bundle / MANIFEST).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sha256_of_file(bundle / MANIFEST)


def verify_manifest(bundle: Path) -> dict:
    bundle = Path(bundle)
    manifest = bundle / MANIFEST
    if not manifest.exists():
        return {
            "status": NOT_AVAILABLE,
            "reason": f"{MANIFEST} not found in the bundle",
            "manifest_sha256": None,
            "files_listed": 0,
            "files_verified": 0,
            "mismatched": [],
            "missing": [],
            "unlisted": [],
        }
    listed = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if line.strip():
            digest, _, name = line.strip().partition("  ")
            listed[name.strip()] = digest.strip()
    mismatched, missing = [], []
    for name, digest in listed.items():
        file = bundle / name
        if not file.exists():
            missing.append(name)
        elif sha256_of_file(file) != digest:
            mismatched.append(name)
    present = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file() and p.name != MANIFEST}
    unlisted = sorted(present - set(listed))
    status = VALID if not (mismatched or missing or unlisted) else INVALID
    reasons = []
    if mismatched:
        reasons.append(f"{len(mismatched)} file(s) differ from the listed digest")
    if missing:
        reasons.append(f"{len(missing)} listed file(s) missing")
    if unlisted:
        reasons.append(f"{len(unlisted)} file(s) in the bundle are not listed")
    return {
        "status": status,
        "reason": "; ".join(reasons) or "every listed file has its digest, nothing unlisted",
        "manifest_sha256": sha256_of_file(manifest),
        "files_listed": len(listed),
        "files_verified": len(listed) - len(mismatched) - len(missing),
        "mismatched": mismatched,
        "missing": missing,
        "unlisted": unlisted,
    }


def pin_status(manifest_sha256: str | None, profile) -> dict:
    """PROFILE_PINNED only when the profile is independent of the bundle and pins exactly this checksum file."""
    pinned = str(profile.reference.get("anchor_sha256") or "").strip()
    local = "a local pin in the case profile, not an external authentication"
    if profile.source == "bundle":
        return {
            "status": SELF_REFERENTIAL,
            "reason": "profile read from the bundle itself: a pin there says nothing",
            "pinned_sha256": pinned or None,
            "kind": local,
        }
    if not pinned:
        return {
            "status": UNPINNED,
            "reason": "profile pins no digest ([reference] anchor_sha256 empty)",
            "pinned_sha256": None,
            "kind": local,
        }
    if manifest_sha256 is None:
        return {
            "status": UNPINNED,
            "reason": "bundle has no checksum file to pin",
            "pinned_sha256": pinned,
            "kind": local,
        }
    if pinned == manifest_sha256:
        return {
            "status": PROFILE_PINNED,
            "reason": "checksum file digest equals the pin in the authoritative profile",
            "pinned_sha256": pinned,
            "kind": local,
        }
    return {
        "status": PIN_MISMATCH,
        "reason": "checksum file digest differs from the pin in the authoritative "
        "profile: the bundle is not the one the profile pins",
        "pinned_sha256": pinned,
        "kind": local,
    }


def read_lifecycle(bundle: Path) -> dict:
    file = Path(bundle) / LIFECYCLE
    if not file.exists():
        return {
            "state": UNKNOWN,
            "origin": {},
            "scientific_validation": {"status": UNKNOWN},
            "note": f"{LIFECYCLE} not found: lifecycle state unknown",
        }
    lifecycle = json.loads(file.read_text(encoding="utf-8"))
    state = lifecycle.get("state")
    if state not in LIFECYCLE_STATES:
        lifecycle["note"] = f"unknown lifecycle state {state!r}"
        lifecycle["state"] = UNKNOWN
    lifecycle.setdefault("origin", {})
    lifecycle.setdefault("scientific_validation", {"status": PENDING})
    return lifecycle


def read_acceptance(bundle: Path) -> dict:
    """The acceptance act of the reference (who accepted it, on what basis, who executed it)."""
    file = Path(bundle) / ACCEPTANCE
    if not file.exists():
        return {"present": False, "self_accepted": True, "note": f"{ACCEPTANCE} not found: no recorded acceptance"}
    acceptance = json.loads(file.read_text(encoding="utf-8"))
    acceptance["present"] = True
    acceptance["self_accepted"] = bool(acceptance.get("self_accepted")) or (
        acceptance.get("accepted_by") == acceptance.get("reference_executed_by")
    )
    return acceptance


def independence(lifecycle: dict, reference_software: dict, candidate_software: dict) -> dict:
    """Whether the reference comes from the same implementation as the candidate."""
    declared = str(lifecycle.get("origin", {}).get("independence") or "")
    same_name = (
        reference_software.get("name")
        and candidate_software.get("name")
        and reference_software.get("name") == candidate_software.get("name")
    )
    if declared in (SAME_IMPLEMENTATION, INDEPENDENT_IMPLEMENTATION):
        status, reason = declared, "declared by the reference lifecycle record"
        if declared == INDEPENDENT_IMPLEMENTATION and same_name:
            reason += "; note: candidate and reference software carry the same name"
    elif same_name:
        status, reason = SAME_IMPLEMENTATION, "inferred: candidate and reference software carry the same name"
    else:
        status, reason = UNKNOWN, "no declaration and software names do not allow an inference"
    return {
        "status": status,
        "reason": reason,
        "reference_implementation": reference_software.get("name"),
        "candidate_implementation": candidate_software.get("name"),
    }


BOUND, UNBOUND, MISSING = "BOUND", "UNBOUND", "MISSING"


def resolve_inside(base: Path, relative: str) -> tuple[Path | None, str | None]:
    """The file *relative* names inside *base*, or None with the reason it is refused."""
    declared = PurePosixPath(str(relative).replace("\\", "/"))
    if declared.is_absolute() or ".." in declared.parts:
        return None, f"declared path {relative!r} is absolute or climbs upward"
    base_root = Path(base).resolve()
    resolved = (base_root / Path(*declared.parts)).resolve()
    if not resolved.is_relative_to(base_root):
        return None, f"declared path {relative!r} resolves outside the folder (link?)"
    return resolved, None


def inspect_output(run_dir: Path, role: str, entry: dict | None) -> dict:
    """One declared output of a record: declared path and digest, the resolved file, presence and digest equality."""
    row = {
        "role": role,
        "declared_path": (entry or {}).get("path"),
        "declared_sha256": (entry or {}).get("sha256"),
        "file": None,
        "present": False,
        "digest_equal": None,
        "problem": None,
        "reason": None,
    }
    if not row["declared_path"]:
        row["problem"], row["reason"] = "no_path", "no path declared"
        return row
    file, reason = resolve_inside(run_dir, row["declared_path"])
    if file is None:
        row["problem"], row["reason"] = "path_violation", reason
    elif not file.exists():
        row["problem"], row["reason"] = "missing_file", "declared file not found"
    else:
        row["file"], row["present"] = file, True
        if row["declared_sha256"]:
            row["digest_equal"] = sha256_of_file(file) == row["declared_sha256"]
            if not row["digest_equal"]:
                row["problem"], row["reason"] = "digest_mismatch", "file differs from the declared digest"
        else:
            row["problem"], row["reason"] = "no_digest", "listed without a digest"
    return row


def bind_artifact(run_dir: Path, record: RunRecord, role: str, explicit: Path | None = None, finder=None) -> dict:
    """Which file is compared for *role*, and whether the record binds it."""
    run_dir = Path(run_dir)
    result = {
        "status": UNBOUND,
        "role": role,
        "declared_path": None,
        "declared_sha256": None,
        "actual_sha256": None,
        "compared_path": None,
        "file": None,
        "explicit": None,
        "reasons": [],
    }
    entry = record.outputs.get(role) if (record.finalized and isinstance(record.outputs, dict)) else None
    if explicit is not None:
        explicit = Path(explicit)
        result["explicit"] = explicit.name
    if entry and entry.get("path"):
        result["declared_path"] = str(entry["path"])
        result["declared_sha256"] = entry.get("sha256")
        resolved, reason = resolve_inside(run_dir, entry["path"])
        if resolved is None:
            result["status"] = BINDING_BROKEN
            result["reasons"].append(f"output '{role}': {reason}")
            return result
        if not resolved.exists():
            result["status"] = MISSING
            result["reasons"].append(f"output '{role}': declared file {entry['path']} not found in the run folder")
            return result
        if explicit is not None and explicit.resolve() != resolved:
            where = "inside" if explicit.resolve().is_relative_to(run_dir.resolve()) else "outside"
            result["status"] = BINDING_BROKEN
            result["reasons"].append(
                f"output '{role}': --cells names another file ({explicit.name}, {where} the run "
                f"folder) than the declared artifact {entry['path']}; a substituted file is "
                "not compared"
            )
            return result
        result["actual_sha256"] = sha256_of_file(resolved)
        result["compared_path"] = resolved.relative_to(run_dir.resolve()).as_posix()
        result["file"] = resolved
        if entry.get("sha256") and result["actual_sha256"] != entry["sha256"]:
            result["status"] = BINDING_BROKEN
            result["reasons"].append(
                f"output '{role}': the file differs from the digest in the record: stale or altered run"
            )
            return result
        if not entry.get("sha256"):
            result["reasons"].append(f"output '{role}' is listed without a digest")
            return result
        result["status"] = BOUND
        return result
    result["reasons"].append(f"output '{role}' has no finalized declaration in the run record")
    if explicit is not None:
        target = explicit.resolve()
        if not target.is_relative_to(run_dir.resolve()):
            result["reasons"].append(f"--cells {explicit.name} is outside the run folder: not read")
            return result
        if not target.exists():
            result["reasons"].append(f"--cells {explicit.name} not found: not read")
            return result
        result["file"] = target
    else:
        try:
            result["file"] = Path(finder(run_dir)).resolve() if finder else None
        except (FileNotFoundError, ValueError) as exc:
            result["reasons"].append(str(exc))
            return result
    if result["file"] is not None:
        result["compared_path"] = result["file"].relative_to(run_dir.resolve()).as_posix()
        result["actual_sha256"] = sha256_of_file(result["file"])
    return result


SIDECARS = ("provenance.json", "run_fingerprint.json")


def compared_role(profile) -> str:
    """The output role a comparison judges: ``compared_output`` or the first required output."""
    contract = profile.output_contract
    outputs = list(contract.get("required_outputs", []))
    role = contract.get("compared_output") or (outputs[0] if outputs else None)
    if not role:
        raise ValueError("the profile's [output_contract] declares no compared_output and no required_outputs")
    return str(role)


def sidecar_run_ids(run_dir: Path) -> dict:
    """Run identifiers found in sidecar files of the run folder (written by the producing step), if any."""
    found = {}
    for name in SIDECARS:
        file = Path(run_dir) / name
        if file.exists():
            try:
                parsed = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(parsed, dict) and parsed.get("run_id"):
                found[name] = str(parsed["run_id"])
    return found


def check_output_contract(
    run_dir: Path, record: RunRecord, profile, columns: list[str] | None, binding: dict | None
) -> dict:
    contract = profile.output_contract
    required_outputs = list(contract.get("required_outputs", []))
    required_variables = [f for f in profile.all_fields if f in contract.get("required_variables", profile.all_fields)]
    result = {
        "status": COMPLETE,
        "compared_output": compared_role(profile),
        "missing_outputs": [],
        "missing_files": [],
        "digest_mismatch": [],
        "path_violations": [],
        "missing_variables": [],
        "finalized": record.finalized,
        "binding": None,
        "reasons": [],
    }
    if not record.finalized:
        result["reasons"].append(
            "record is not finalized (run identifier, completed state and output manifest are required)"
        )
    if record.status == "failed":
        result["reasons"].append(
            "the producer reports the execution as failed: nothing is judged; an execution error "
            "is not a divergence and not DISAGREES"
        )
    for role in required_outputs:
        entry = record.outputs.get(role) if isinstance(record.outputs, dict) else None
        if not entry or not entry.get("path"):
            result["missing_outputs"].append(role)
            continue
        row = inspect_output(run_dir, role, entry)
        if row["problem"] == "path_violation":
            result["path_violations"].append(f"output '{role}': {row['reason']}")
        elif row["problem"] == "missing_file":
            result["missing_files"].append(entry["path"])
        elif row["problem"] == "digest_mismatch":
            result["digest_mismatch"].append(entry["path"])
        elif row["problem"] == "no_digest" and contract.get("require_output_digest", True):
            result["reasons"].append(f"output '{role}' is listed without a digest")
    if binding is not None:
        result["binding"] = {k: v for k, v in binding.items() if k != "file"}
        result["reasons"] += [r for r in binding["reasons"] if r not in result["reasons"]]
    for name, run_id in sidecar_run_ids(run_dir).items():
        if record.run_id and run_id != record.run_id:
            result["reasons"].append(
                f"completion record belongs to another run: {name} carries run identifier "
                f"{run_id}, the record {record.run_id}"
            )
    if columns is not None:
        result["missing_variables"] = [f for f in required_variables if f not in columns]
    broken = result["digest_mismatch"] or result["path_violations"] or (binding or {}).get("status") == BINDING_BROKEN
    if broken:
        result["status"] = BINDING_BROKEN
        if result["digest_mismatch"]:
            result["reasons"].append("an output file differs from the digest in the record: stale or altered run")
        result["reasons"] += result["path_violations"]
    elif (
        result["missing_outputs"]
        or result["missing_files"]
        or result["missing_variables"]
        or not record.finalized
        or result["reasons"]
        or (binding or {}).get("status") != BOUND
    ):
        result["status"] = INCOMPLETE
        if binding is not None and binding.get("status") != BOUND and not result["reasons"]:
            result["reasons"].append(f"compared artifact not bound by the record ({binding.get('status')})")
    return result
