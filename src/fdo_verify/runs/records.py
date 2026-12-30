"""The run record, schema 2: outputs, inputs, software, configuration, environment and completion state of a run."""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import os
import platform
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from fdo_verify.core.status import DIFFERENT, MATCH, SELF_REPORTED, UNKNOWN

SCHEMA = "fdo-verify-run-record/2"
RECORD_FILE = "run_record.json"


STATES = ("started", "completed", "failed", "unknown")


@dataclass
class RunRecord:
    schema: str = SCHEMA
    run_id: str | None = None
    status: str = "unknown"
    started: str | None = None
    completed: str | None = None
    case: str | None = None
    software: dict = field(default_factory=dict)  # name, version, commit, dirty, driver, site, adjustments
    declared_config: dict = field(default_factory=dict)  # file, sha256
    effective_config: dict = field(default_factory=dict)  # sha256, declared_sha256, overrides, method
    decimal_precision: str | int | None = None
    inputs: list = field(default_factory=list)  # {name, role, kind, access, sha256 | md5, pid, adapter, ...}
    adapters: dict = field(default_factory=dict)  # name -> {version, configuration, transformations}
    postprocessing: dict = field(default_factory=dict)  # output role -> {step, parameters, sha256, tool, version}
    outputs: dict = field(default_factory=dict)  # role -> {path, sha256, bytes}
    approved_profiles: list = field(default_factory=list)  # [{id, version, policy_sha256, file}] (a reference bundle)
    environment: dict = field(default_factory=dict)
    executor: dict = field(default_factory=dict)  # role of the party that executed (level V2)
    fresh_execution: bool | None = None  # False: outputs of an earlier execution were reused
    trust: dict = field(default_factory=lambda: {"basis": SELF_REPORTED, "evidence": None})
    origin: dict = field(default_factory=dict)  # implementation, independence (meaningful for a reference)
    variables: dict = field(default_factory=dict)  # name -> semantics declared by the producer
    requested_profile: dict = field(default_factory=dict)  # what the producer asked for; never applied
    rules: dict = field(default_factory=dict)  # version, sha256 of the rules the producer used
    profile: dict = field(default_factory=dict)  # id, version, policy_sha256 (a reference bundle)
    source: str = "none"  # run_record.json | ro-crate | none
    notes: list = field(default_factory=list)

    @property
    def identity_level(self) -> str:
        if not self.inputs:
            return "unknown"
        with_hash = [i for i in self.inputs if i.get("sha256") or i.get("md5")]
        if not with_hash:
            return "unknown"
        if all(i.get("pid") for i in with_hash) and len(with_hash) == len(self.inputs):
            return "pid+checksum"
        return "checksum-only"

    @property
    def finalized(self) -> bool:
        return bool(self.run_id and self.status == "completed" and self.completed and self.outputs)

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["identity_level"] = self.identity_level
        payload["finalized"] = self.finalized
        return payload


def new_run_id() -> str:
    return str(uuid.uuid4())


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def sha256_of_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fresh_execution_text(value: bool | None) -> str:
    """Words for the declared freshness of an execution: a declaration, never a measurement."""
    if value is None:
        return "fresh execution not declared"
    return "fresh execution declared" if value else "reuse declared"


def adjustments_text(software: dict | None) -> str:
    """Words for functions of the software replaced at run time; empty when none is declared."""
    settings = ((software or {}).get("adjustments") or {}).get("settings") or {}
    return "adjusted at run time: " + ", ".join(f"{k}={v}" for k, v in sorted(settings.items())) if settings else ""


def write_atomic(path: Path, text: str) -> None:
    path = Path(path)
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)


def write_run_record(path: Path, record: RunRecord) -> None:
    write_atomic(Path(path), json.dumps(record.to_dict(), indent=1))


def output_manifest(folder: Path, outputs: dict[str, str]) -> dict:
    """``{role: relative path}`` -> ``{role: {path, sha256, bytes}}`` measured on the files under *folder*."""
    manifest = {}
    for role, relative in outputs.items():
        file = Path(folder) / relative
        if not file.exists():
            raise FileNotFoundError(f"output '{role}' not found: {relative}")
        manifest[role] = {"path": str(relative), "sha256": sha256_of_file(file), "bytes": file.stat().st_size}
    return manifest


def start_run(record: RunRecord) -> RunRecord:
    record.run_id = record.run_id or new_run_id()
    record.started = record.started or now()
    record.status = "started"
    return record


class RunIdentityError(RuntimeError):
    """A finalized record would be overwritten without saying whether this is a new execution or an amendment."""


def finalize_run(
    folder: Path, record: RunRecord, outputs: dict[str, str], *, new_run: bool = False, amend: bool = False
) -> RunRecord:
    """Measure the outputs, mark the run completed and write the record into *folder*."""
    folder = Path(folder)
    manifest = output_manifest(folder, outputs)
    if record.finalized:
        same_outputs = {k: (v.get("path"), v.get("sha256")) for k, v in record.outputs.items()} == {
            k: (v["path"], v["sha256"]) for k, v in manifest.items()
        }
        if new_run:
            record.run_id, record.started, record.completed = new_run_id(), None, None
            record.notes = [n for n in record.notes if not n.startswith("amended ")]
        elif amend and same_outputs:
            record.notes.append(f"amended {now()}: metadata corrected, outputs unchanged, same run identifier")
        elif amend:
            raise RunIdentityError(
                "amend refused: the output digests differ from the finalized record; this is "
                "another execution and needs a new run identifier (new_run)"
            )
        else:
            raise RunIdentityError(
                f"record {record.run_id} is already finalized: say new_run (another execution, "
                "new identifier) or amend (same execution, outputs unchanged)"
            )
    start_run(record)
    record.outputs = manifest
    record.completed = now()
    record.status = "completed"
    write_run_record(folder / RECORD_FILE, record)
    return record


def read_run_record(folder: Path) -> RunRecord:
    """The record stored in *folder*: run_record.json, else a Workflow Run RO-Crate, else none."""
    folder = Path(folder)
    for candidate in (folder / RECORD_FILE, folder / "reference" / RECORD_FILE):
        if candidate.exists():
            return from_dict(json.loads(candidate.read_text(encoding="utf-8")))
    crate = find_crate(folder)
    if crate is not None:
        return record_from_crate(json.loads(crate.read_text(encoding="utf-8")))
    return RunRecord(source="none", notes=["no run record and no RO-Crate found"])


def from_dict(record_dict: dict) -> RunRecord:
    keys = set(RunRecord.__dataclass_fields__)
    record = RunRecord(**{k: v for k, v in record_dict.items() if k in keys})
    record.source = "run_record.json"
    if record.status not in STATES:
        record.notes.append(f"unknown run status {record.status!r} read as 'unknown'")
        record.status = "unknown"
    return record


METHOD = "sha256 of the canonical JSON (sorted keys, compact separators) of the resolved configuration"


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def digest(value) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def resolve(declared: dict, overrides: dict) -> dict:
    """A copy of *declared* with the dotted *overrides* applied; a key that does not exist is refused."""
    resolved = copy.deepcopy(declared)
    for key, value in overrides.items():
        parts = key.split(".")
        node = resolved
        for part in parts[:-1]:
            if not isinstance(node.get(part), dict):
                raise KeyError(f"override {key!r}: section {part!r} does not exist")
            node = node[part]
        if parts[-1] not in node:
            raise KeyError(f"override {key!r}: key {parts[-1]!r} does not exist")
        node[parts[-1]] = value
    return resolved


def effective_config(declared: dict, overrides: dict | None = None, resolved: dict | None = None) -> dict:
    """Record entry: digests of the declared and the effective configuration and the overrides applied."""
    overrides = dict(overrides or {})
    effective = resolved if resolved is not None else resolve(declared, overrides)
    return {
        "sha256": digest(effective),
        "declared_sha256": digest(declared),
        "overrides": overrides,
        "method": METHOD,
        "n_keys": len(effective) if isinstance(effective, dict) else None,
    }


ITEMS = ("python", "platform", "numpy", "scipy", "pandas", "geopandas", "shapely", "pyogrio", "gdal", "geos", "proj")


def _version(module: str, attribute: str = "__version__"):
    try:
        return str(getattr(importlib.import_module(module), attribute))
    except Exception:
        return None


def capture() -> dict:
    env = {"python": sys.version.split()[0], "platform": platform.platform()}
    for name in ("numpy", "scipy", "pandas", "geopandas", "shapely", "pyogrio"):
        env[name] = _version(name)
    env["gdal"] = _version("pyogrio", "__gdal_version_string__") or _tuple_version("pyogrio", "__gdal_version__")
    env["geos"] = _version("shapely", "geos_version_string")
    env["proj"] = _version("pyproj", "proj_version_str")
    return env


def _tuple_version(module: str, attribute: str):
    try:
        value = getattr(importlib.import_module(module), attribute)
    except Exception:
        return None
    return ".".join(str(v) for v in value) if isinstance(value, (tuple, list)) else str(value)


def fingerprint(env: dict | None, items: list[str] | None = None) -> str | None:
    """SHA-256 of the named items of a recorded environment, or None when none is recorded."""
    env, items = env or {}, list(items or ITEMS)
    subset = {i: env.get(i) for i in items}
    if all(v in (None, "") for v in subset.values()):
        return None
    return hashlib.sha256(json.dumps(subset, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def compare_environments(candidate: dict | None, reference: dict | None, items: list[str] | None = None) -> dict:
    items = list(items or ITEMS)
    candidate, reference = candidate or {}, reference or {}
    rows = []
    for item in items:
        a, b = reference.get(item), candidate.get(item)
        status = UNKNOWN if a in (None, "") or b in (None, "") else (MATCH if str(a) == str(b) else DIFFERENT)
        rows.append({"item": item, "reference": a, "candidate": b, "status": status})
    statuses = {r["status"] for r in rows}
    if DIFFERENT in statuses:
        status = DIFFERENT
    elif rows and statuses == {MATCH}:
        status = MATCH
    else:
        status = UNKNOWN
    cf, rf = fingerprint(candidate, items), fingerprint(reference, items)
    return {
        "status": status,
        "items": rows,
        "n_different": sum(r["status"] == DIFFERENT for r in rows),
        "n_unknown": sum(r["status"] == UNKNOWN for r in rows),
        "candidate_fingerprint": cf,
        "reference_fingerprint": rf,
        "fingerprint_identity": (cf == rf) if cf and rf else None,
        "fingerprint_note": "fingerprint equality is identity of the recorded items; MATCH item by item is the "
        "compatibility the profile asks for; neither is attested unless the record says so",
    }


SOFTWARE_TYPES = {"SoftwareApplication", "SoftwareSourceCode", "ComputationalWorkflow"}
COMPLETED = "http://schema.org/CompletedActionStatus"


def find_crate(folder: Path) -> Path | None:
    direct = Path(folder) / "ro-crate-metadata.json"
    if direct.exists():
        return direct
    found = sorted(Path(folder).glob("*/ro-crate-metadata.json"))
    return found[0] if len(found) == 1 else None


def _types(entity: dict) -> set:
    types = entity.get("@type", [])
    return set(types if isinstance(types, list) else [types])


def _ref(value):
    if isinstance(value, dict):
        return value.get("@id") or value.get("@value")
    return value


def _refs(value) -> list:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    return [r for r in (_ref(v) for v in values) if r]


def _file_item(entity: dict, role: str) -> dict:
    entry = {"name": entity.get("name") or entity.get("@id"), "role": role, "path": entity.get("@id")}
    for key in ("sha256", "md5"):
        if entity.get(key):
            entry[key] = entity[key]
    checksum = entity.get("contentChecksum") or entity.get("checksum")
    if isinstance(checksum, str) and ":" in checksum:
        algo, value = checksum.split(":", 1)
        entry[algo.lower()] = value
    identifier = _ref(entity.get("identifier"))
    if isinstance(identifier, str) and identifier.startswith("http"):
        entry["pid"] = identifier
    return entry


def _software(entity: dict) -> dict:
    return {
        "name": entity.get("name"),
        "version": entity.get("softwareVersion") or entity.get("version"),
        "commit": entity.get("commit")
        or (None if str(_ref(entity.get("identifier")) or "").startswith("http") else _ref(entity.get("identifier"))),
        "url": entity.get("url") or entity.get("codeRepository"),
    }


def record_from_crate(crate: dict) -> RunRecord:
    graph = [e for e in crate.get("@graph", []) if isinstance(e, dict)]
    by_id = {e.get("@id"): e for e in graph}
    record = RunRecord(source="ro-crate")
    actions = [e for e in graph if "CreateAction" in _types(e)]
    if not actions:
        return _from_has_part(crate, by_id, record)
    if len(actions) > 1:
        record.notes.append(f"{len(actions)} CreateAction entities: the first one is read")
    action = actions[0]
    record.run_id = action.get("@id")
    record.started, record.completed = action.get("startTime"), action.get("endTime")
    status = _ref(action.get("actionStatus"))
    record.status = "completed" if status == COMPLETED or (record.completed and status is None) else "unknown"
    if status not in (None, COMPLETED):
        record.status = "failed" if "Failed" in str(status) else "unknown"
    for ref in _refs(action.get("instrument")):
        entity = by_id.get(ref, {})
        if _types(entity) & SOFTWARE_TYPES:
            record.software = _software(entity)
            break
    for ref in _refs(action.get("object")):
        entity = by_id.get(ref)
        if entity and "File" in _types(entity):
            record.inputs.append(_file_item(entity, "input"))
    nameless = 0
    for ref in _refs(action.get("result")):
        entity = by_id.get(ref)
        if entity and "File" in _types(entity):
            result_file = _file_item(entity, "result")
            role = entity.get("name")
            if not role:  # a file name is not a role: the role stays unknown
                nameless += 1
                role = f"UNKNOWN:{entity.get('@id')}"
            record.outputs[str(role)] = {"path": entity.get("@id"), "sha256": result_file.get("sha256")}
    if nameless:
        record.notes.append(
            f"{nameless} result entit{'y' if nameless == 1 else 'ies'} without a name: role UNKNOWN, "
            "binding PARTIAL (a role is never inferred from a file name)"
        )
    if any(v.get("sha256") is None for v in record.outputs.values()):
        record.notes.append("a result entity carries no sha256: the output manifest is incomplete")
    record.notes.append("read from a Workflow Run RO-Crate (CreateAction instrument/object/result)")
    return record


def _from_has_part(crate: dict, by_id: dict, record: RunRecord) -> RunRecord:
    root = by_id.get("./", {})
    for entity in by_id.values():
        if _types(entity) & SOFTWARE_TYPES:
            record.software = _software(entity)
            break
    for part in root.get("hasPart", []):
        entity = by_id.get(_ref(part), {})
        if not entity or _types(entity) & SOFTWARE_TYPES:
            continue
        record.inputs.append(_file_item(entity, "UNKNOWN"))
    record.completed = root.get("datePublished") or root.get("dateCreated")
    record.notes.append(
        "RO-Crate without CreateAction: parts read with role UNKNOWN (binding PARTIAL), no output "
        "manifest, no run state"
    )
    return record
