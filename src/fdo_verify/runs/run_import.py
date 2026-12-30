"""Import of an execution description into a run record (schema 2)."""

from __future__ import annotations

import json
from pathlib import Path

from fdo_verify.runs.records import (
    METHOD,
    RECORD_FILE,
    RunIdentityError,
    RunRecord,
    digest,
    finalize_run,
    output_manifest,
    sha256_of_file,
    start_run,
    write_run_record,
)

RUN_INFO_FILE = "run_info.json"


class ImportConflict(ValueError):
    """The files in the run folder are not the ones the producer described."""


def adjustments_of(run_info: dict, code: list[Path] | None = None) -> dict | None:
    """The run-time replacements the producer declares: the active ones when recorded, else the requested ones."""
    settings = run_info.get("adjustments_active", run_info.get("adjustments"))
    if settings is None:
        if code:
            raise ImportConflict("adjustment code given, but the run description declares no adjustments")
        return None
    if not isinstance(settings, dict):
        raise ImportConflict("adjustments in the run description must be a table of settings")
    entry = {
        "settings": settings,
        "basis": "active during the run"
        if "adjustments_active" in run_info
        else "requested; whether they were active is not recorded",
    }
    if code:
        entry["code"] = {Path(file).name: sha256_of_file(Path(file)) for file in code}
    return entry


def record_from_run_info(run_info: dict, adjustment_code: list[Path] | None = None) -> RunRecord:
    record = RunRecord()
    software = {"name": run_info.get("package"), "version": run_info.get("version"), "commit": run_info.get("commit")}
    if "working_tree_clean" in run_info:
        software["dirty"] = not bool(run_info["working_tree_clean"])
    record.software = {key: value for key, value in software.items() if value is not None}
    adjustments = adjustments_of(run_info, adjustment_code)
    if adjustments is not None:
        record.software["adjustments"] = adjustments
        if adjustments["settings"] and not adjustments.get("code"):
            record.notes.append("software adjusted at run time; the code of the adjustments is not identified")
    parameters = run_info.get("params")
    if isinstance(parameters, dict):
        record.effective_config = {
            "sha256": digest(parameters),
            "declared_sha256": None,
            "overrides": {},
            "method": METHOD + " (parameters as the producer recorded them)",
            "parameters": parameters,
        }
    for name, value in (run_info.get("inputs_sha256") or {}).items():
        record.inputs.append(
            {
                "name": name,
                "role": Path(name).stem,
                "kind": "input as the producer recorded it",
                "access": "unknown",
                "sha256": value,
            }
        )
    record.environment = dict(run_info.get("environment") or {})
    record.started = run_info.get("started")
    if "reused" in run_info:
        record.fresh_execution = not bool(run_info["reused"])
    record.notes.append(
        f"imported from {RUN_INFO_FILE}: software, configuration, inputs and environment as the "
        "producer declared them; the completion time is the import time"
    )
    return record


def import_run(
    run_dir: Path,
    outputs: dict[str, str],
    run_info: dict | None = None,
    *,
    executor_role: str | None = None,
    fresh_execution: bool | None = None,
    decimal_precision: str | int | None = None,
    new_run: bool = False,
    adjustment_code: list[Path] | None = None,
    input_sources: dict | None = None,
) -> RunRecord:
    run_dir = Path(run_dir)
    if (run_dir / RECORD_FILE).exists() and not new_run:
        raise RunIdentityError(f"{run_dir / RECORD_FILE} exists: say new_run to import the folder again")
    if run_info is not None:
        record = record_from_run_info(run_info, adjustment_code)
    else:
        record = RunRecord(
            notes=[
                "imported from an output listing: no execution description; software, "
                "configuration and inputs are not available; completion state unknown"
            ]
        )
        if adjustment_code:
            raise ImportConflict("adjustment code given without a run description")
    if input_sources is not None:
        attach(record, input_sources)
    if executor_role:
        record.executor = {"role": executor_role}
    if fresh_execution is not None:
        declared_fresh = record.fresh_execution
        if declared_fresh is not None and declared_fresh != fresh_execution:
            raise ImportConflict(
                f"fresh_execution: the producer declares reused={not declared_fresh}, the importer "
                f"says {'fresh' if fresh_execution else 'reused'}; not imported"
            )
        record.fresh_execution = fresh_execution
        if declared_fresh is None:
            record.notes.append(
                "fresh_execution declared by the importer; the producer's description carries no reused key"
            )
    if decimal_precision is not None:
        record.decimal_precision = decimal_precision
    declared = (run_info or {}).get("outputs_sha256") or {}
    conflicts = [
        Path(relative).name
        for relative in outputs.values()
        if Path(relative).name in declared
        and (run_dir / relative).exists()
        and sha256_of_file(run_dir / relative) != declared[Path(relative).name]
    ]
    if conflicts:
        raise ImportConflict(
            "output file(s) differ from the digests the producer declared: " + ", ".join(conflicts) + "; not imported"
        )
    failed = str((run_info or {}).get("status") or "").lower() in ("failed", "error")
    if run_info is not None:
        undeclared = [role for role, relative in outputs.items() if Path(relative).name not in declared]
        if undeclared:
            record.notes.append("no declared digest for output(s) " + ", ".join(undeclared) + "; measured at import")
        if not failed:
            return finalize_run(run_dir, record, outputs, new_run=True)
        record.notes.append("the producer reports the execution as failed; the outputs found are listed")
    present = {role: relative for role, relative in outputs.items() if (run_dir / relative).exists()}
    record.outputs = output_manifest(run_dir, present)
    start_run(record)
    record.status = "failed" if failed else "unknown"
    write_run_record(run_dir / RECORD_FILE, record)
    return record


SOURCES_SCHEMA = "fdo-verify-input-sources/1"
SOURCE_KEYS = ("name", "pid", "sha256", "md5", "access")


class InputSourcesError(ValueError):
    """The sources file is malformed or describes other inputs than the run."""


def read_input_sources(path: Path) -> dict:
    name = Path(path).name
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema") != SOURCES_SCHEMA:
        raise InputSourcesError(f"{name}: not a {SOURCES_SCHEMA} document")
    inputs = document.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise InputSourcesError(f"{name}: 'inputs' must be a non-empty list")
    for entry in inputs:
        if not (entry.get("name") and entry.get("sha256") and entry.get("sources")):
            raise InputSourcesError(f"{name}: every input needs name, sha256 and sources")
        for source in entry["sources"]:
            if not source.get("name") or not (source.get("sha256") or source.get("md5")):
                raise InputSourcesError(f"{name}: every source of {entry['name']} needs a name and a checksum")
    return document


def attach(record: RunRecord, document: dict) -> None:
    """Writes the sources of *document* as ``derived_from`` into the inputs of *record*."""
    recorded = {item.get("name"): item for item in record.inputs}
    adapter = dict(document.get("adapter") or {})
    for entry in document["inputs"]:
        item = recorded.get(entry["name"])
        if item is None:
            raise InputSourcesError(f"sources given for {entry['name']}, which the run does not record as an input")
        if item.get("sha256") != entry["sha256"]:
            raise InputSourcesError(f"{entry['name']}: the sources describe another file than the run read")
        item["derived_from"] = [
            {key: source[key] for key in SOURCE_KEYS if source.get(key)} for source in entry["sources"]
        ]
        item["kind"] = "converted"
        if adapter.get("name"):
            item["adapter"] = adapter["name"]
    if adapter.get("name"):
        record.adapters = {
            **(record.adapters or {}),
            adapter["name"]: {
                "version": adapter.get("version") or adapter.get("sha256"),
                "configuration": adapter.get("configuration"),
                "transformations": list(adapter.get("transformations") or []),
            },
        }
    without = sorted(name for name, item in recorded.items() if not item.get("derived_from"))
    if without:
        record.notes.append("no published source named for input(s) " + ", ".join(without))
    record.notes.append(
        "published input files: identifiers and checksums as declared"
        + (f" ({document['checksum_basis']})" if document.get("checksum_basis") else "")
        + "; not resolved and not downloaded by this tool"
    )
