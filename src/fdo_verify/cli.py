"""Command line of fdo-verify."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def root_of(path: str | None) -> Path:
    if path:
        return Path(path).resolve()
    here = Path.cwd().resolve()
    for candidate in (here, *here.parents):
        if (candidate / "case.toml").exists():
            return candidate
    raise SystemExit("case folder not found (a folder with case.toml); use --root")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="fdo-verify",
        description="Verification of case-study executions against an accepted reference (levels V0-V3).",
        epilog="exit status: 0 PASS, 3 FAIL, 5 INCONCLUSIVE, 2 bad input, 4 policy mismatch, 6 readings only, 1 error",
    )
    parser.add_argument("--root", help="case folder (default: found from the working directory)")
    sub = parser.add_subparsers(dest="command", required=True)
    reference_parser = sub.add_parser(
        "reference", help="build a reference bundle from a finalized run, with an acceptance act"
    )
    reference_parser.add_argument("--out")
    reference_parser.add_argument(
        "--pin", action="store_true", help="pin the bundle's checksum digest as anchor in the profile"
    )
    reference_parser.add_argument(
        "--from-run", help="finalized run folder to bundle (generic builder; needs --out and --accepted-by)"
    )
    reference_parser.add_argument(
        "--profile", help="verification profile file (default: <case>/verification_profile.toml)"
    )
    reference_parser.add_argument(
        "--role", action="append", default=[], help="output role(s) copied into public/ (default: the compared output)"
    )
    reference_parser.add_argument("--accepted-by", help="party that accepts this execution as the reference")
    reference_parser.add_argument(
        "--reference-executed-by", help="party that executed it (default: the executor role of the record)"
    )
    reference_parser.add_argument(
        "--basis", action="append", default=[], help="basis of the acceptance, one item per flag"
    )
    reference_parser.add_argument(
        "--self-accepted", action="store_true", help="the accepting party is the executing party"
    )
    import_parser = sub.add_parser("import-run", help="write a run record from run_info.json or from an output listing")
    import_parser.add_argument("--run", required=True, help="folder with the outputs (and run_info.json, if any)")
    import_parser.add_argument(
        "--run-info",
        help="run_info.json of the producer (default: <run>/run_info.json when present; without one the "
        "folder is imported as a bare listing with completion state unknown)",
    )
    import_parser.add_argument(
        "--output", action="append", default=[], help="role=relative path of an output (repeatable)"
    )
    import_parser.add_argument("--executor-role", help="party that executed the run (level V2 needs it on both sides)")
    import_parser.add_argument(
        "--fresh-execution", choices=["yes", "no"], help="whether the outputs come from a fresh execution"
    )
    import_parser.add_argument("--decimal-precision")
    import_parser.add_argument(
        "--adjustment-code",
        action="append",
        default=[],
        help="file with the functions that replaced functions of the "
        "software at run time (repeatable); its digest becomes part of the software identity",
    )
    import_parser.add_argument(
        "--input-sources", help="input_sources.json: the published files (identifier, checksum) behind each input"
    )
    import_parser.add_argument(
        "--new-run", action="store_true", help="import the folder again under a new run identifier"
    )
    conform_parser = sub.add_parser(
        "conform", help="level V0: check the outputs of a run against the output contract (no reference)"
    )
    conform_parser.add_argument("--run", required=True)
    conform_parser.add_argument(
        "--profile", help="verification profile file (default: <case>/verification_profile.toml)"
    )
    conform_parser.add_argument(
        "--output", action="append", default=[], help="role=relative path for a folder without a record"
    )
    conform_parser.add_argument("--out", help="output folder (default: <run>/conformance)")
    report_parser = sub.add_parser(
        "report",
        help="one table of the verification levels of a run; exit = the worst level "
        "(3 FAIL, 5 INCONCLUSIVE, 0 PASS, 6 readings only)",
    )
    report_parser.add_argument("--run", required=True)
    report_parser.add_argument("--conformance", help="folder with conformance.json")
    report_parser.add_argument("--verdict", help="folder with verdict.json")
    report_parser.add_argument("--comparison", help="folder with diagnostic.json")
    report_parser.add_argument("--out", required=True)
    compare_parser = sub.add_parser("compare", help="judge another execution against the reference bundle of the case")
    compare_parser.add_argument(
        "--run", required=True, help="folder with the outputs (public-tier cells) and the run record"
    )
    compare_parser.add_argument("--reference", help="reference bundle (default: <case>/reference)")
    compare_parser.add_argument("--out", help="output folder (default: <run>/verdict)")
    compare_parser.add_argument(
        "--cells",
        help="the declared output artifact to compare (inside the run folder); with a finalized "
        "record it may only name the artifact the record declares, never another file",
    )
    compare_parser.add_argument(
        "--profile", help="verification profile file (default: <case>/verification_profile.toml)"
    )
    diagnose_parser = sub.add_parser(
        "diagnose", help="descriptive comparison of two arbitrary cell files (not a verdict; exit 6)"
    )
    diagnose_parser.add_argument("--candidate", required=True, help="cell file to describe")
    diagnose_parser.add_argument(
        "--reference", help="cell file to compare it with (absent: NOT_EVALUATED, the candidate is read only)"
    )
    diagnose_parser.add_argument("--out", required=True, help="output folder for diagnostic.json and summary.md")
    diagnose_parser.add_argument(
        "--profile", help="verification profile file (default: <case>/verification_profile.toml)"
    )
    diagnose_parser.add_argument(
        "--decimal-precision",
        help="declared output precision (digits) of both files: applies the one-unit "
        "rule of the rules to the diagnostic tiers (without it the absolute floor applies)",
    )
    demo_parser = sub.add_parser(
        "demo", help="end-to-end demonstration of compare on the synthetic case (no data needed)"
    )
    demo_parser.add_argument("--out", required=True)
    profile_parser = sub.add_parser("profile", help="show and validate the verification profile of the case")
    profile_parser.add_argument("--file", help="profile file (default: <case>/verification_profile.toml)")
    finalize_parser = sub.add_parser("finalize-run", help="write a finalized run record into a run folder")
    finalize_parser.add_argument("--run", required=True)
    finalize_parser.add_argument(
        "--output", action="append", default=[], help="role=relative path of an output (repeatable)"
    )
    finalize_parser.add_argument(
        "--software", action="append", default=[], help="key=value of the software (name, version, commit)"
    )
    finalize_parser.add_argument("--case")
    finalize_parser.add_argument("--decimal-precision")
    finalize_parser.add_argument(
        "--effective-config",
        help="JSON file with the resolved configuration the model was called with; "
        "its canonical digest becomes effective_config.sha256",
    )
    finalize_parser.add_argument(
        "--input", action="append", default=[], help="role=sha256[:name] of an input the model read (repeatable)"
    )
    finalize_parser.add_argument(
        "--new-run", action="store_true", help="the folder holds another execution: new run identifier"
    )
    finalize_parser.add_argument(
        "--amend", action="store_true", help="correct the metadata of the same execution (outputs unchanged)"
    )
    evidence_parser = sub.add_parser(
        "evidence-check", help="re-check evidence digests: OK, EVIDENCE_CHANGED, EVIDENCE_MISSING"
    )
    evidence_parser.add_argument("--verdict", help="verdict folder (with --run and --reference)")
    evidence_parser.add_argument("--run")
    evidence_parser.add_argument("--reference")
    evidence_parser.add_argument(
        "--base", help="case folder the profile digest is checked against (default: found from the working directory)"
    )
    args = parser.parse_args(argv)
    if args.command == "demo":
        from fdo_verify.demo import build_demo, print_results

        try:
            results = build_demo(Path(args.out).resolve())
        except FileExistsError as exc:
            print(f"demo: {exc}")
            return 2
        print_results(results)
        return 0 if all(r["overall"] == r["expected"] for r in results.values()) else 1
    if args.command == "finalize-run":
        return finalize_run_command(args)
    if args.command == "evidence-check":
        return evidence_check_command(args)
    if args.command == "import-run":
        return import_run_command(args)
    if args.command == "report":
        return report_command(args)
    standalone = args.command == "compare" and args.reference and args.profile
    standalone = standalone or (args.command == "profile" and args.file)
    standalone = standalone or (args.command == "diagnose" and args.profile)
    standalone = standalone or (args.command == "conform" and args.profile)
    standalone = standalone or (args.command == "reference" and args.from_run and args.profile)
    root = None if standalone else root_of(args.root)
    if args.command == "diagnose":
        return diagnose_command(root, args)
    if args.command == "conform":
        return conform_command(root, args)
    if args.command == "reference":
        return reference_from_run_command(root, args)
    if args.command == "profile":
        return profile_command(Path(args.file).resolve() if args.file else root / "verification_profile.toml")
    if args.command == "compare":
        return compare_command(root, args)
    return 2


def compare_command(root: Path | None, args) -> int:
    from fdo_verify.core.profile import ProfileError, profile_for
    from fdo_verify.core.status import EXIT_BAD_INPUT, EXIT_POLICY
    from fdo_verify.levels.compare import PolicyMismatch, compare_runs
    from fdo_verify.levels.verdict import exit_code, summary_text

    run = Path(args.run).resolve()
    reference = Path(args.reference).resolve() if args.reference else root / "reference"
    out = Path(args.out).resolve() if args.out else run / "verdict"
    try:
        profile = profile_for(root, Path(args.profile).resolve() if args.profile else None, reference)
        verdict = compare_runs(run, reference, out, profile, Path(args.cells).resolve() if args.cells else None)
    except PolicyMismatch as exc:
        print(f"refused: {exc}")
        return EXIT_POLICY
    except (FileNotFoundError, ImportError, ValueError, ProfileError) as exc:
        print(f"cannot compare: {exc}")
        return EXIT_BAD_INPUT
    print(summary_text(verdict))
    print(f"verdict written to {out}")
    return exit_code(verdict)


def diagnose_command(root: Path | None, args) -> int:
    from fdo_verify.core.profile import ProfileError, load_profile
    from fdo_verify.core.status import EXIT_BAD_INPUT, EXIT_DIAGNOSTIC
    from fdo_verify.levels.diagnose import diagnose, summary_text

    try:
        profile = load_profile(Path(args.profile).resolve() if args.profile else root / "verification_profile.toml")
        report = diagnose(
            Path(args.candidate).resolve(),
            Path(args.reference).resolve() if args.reference else None,
            profile,
            Path(args.out).resolve(),
            decimal_precision=args.decimal_precision,
        )
    except (FileNotFoundError, ImportError, ValueError, ProfileError) as exc:
        print(f"cannot diagnose: {exc}")
        return EXIT_BAD_INPUT
    print(summary_text(report))
    print(f"diagnostic report written to {Path(args.out).resolve()} (exit status {EXIT_DIAGNOSTIC}: not a verdict)")
    return EXIT_DIAGNOSTIC


def import_run_command(args) -> int:
    from fdo_verify.runs.records import RECORD_FILE, RunIdentityError
    from fdo_verify.runs.run_import import RUN_INFO_FILE, ImportConflict, import_run, read_input_sources

    run = Path(args.run).resolve()
    outputs = dict(item.split("=", 1) for item in args.output)
    if not outputs:
        print("import-run: at least one --output role=path is required")
        return 2
    info_path = Path(args.run_info).resolve() if args.run_info else run / RUN_INFO_FILE
    run_info = None
    if args.run_info or info_path.exists():
        try:
            run_info = json.loads(info_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"import-run: cannot read {info_path.name}: {exc}")
            return 2
    fresh = {"yes": True, "no": False, None: None}[args.fresh_execution]
    try:
        sources = read_input_sources(Path(args.input_sources)) if args.input_sources else None
        record = import_run(
            run,
            outputs,
            run_info,
            executor_role=args.executor_role,
            fresh_execution=fresh,
            decimal_precision=args.decimal_precision,
            new_run=args.new_run,
            adjustment_code=[Path(file) for file in args.adjustment_code],
            input_sources=sources,
        )
    except (FileNotFoundError, ImportConflict, ValueError) as exc:
        print(f"import-run: {exc}")
        return 2
    except RunIdentityError as exc:
        print(f"import-run refused: {exc}")
        return 2
    shape = RUN_INFO_FILE if run_info is not None else "an output listing (completion state unknown)"
    print(f"run {record.run_id} imported from {shape}: {len(outputs)} output(s) bound in {run / RECORD_FILE}")
    return 0


def conform_command(root: Path | None, args) -> int:
    from fdo_verify.core.profile import ProfileError, load_profile
    from fdo_verify.core.rules import load_rules
    from fdo_verify.core.status import EXIT_BAD_INPUT
    from fdo_verify.levels.conformance import check_conformance, summary_text, write
    from fdo_verify.runs.records import read_run_record

    run = Path(args.run).resolve()
    out = Path(args.out).resolve() if args.out else run / "conformance"
    try:
        profile = load_profile(Path(args.profile).resolve() if args.profile else root / "verification_profile.toml")
        if not run.is_dir():
            raise FileNotFoundError(f"run folder not found: {run}")
        result = check_conformance(
            run, read_run_record(run), profile, load_rules(), dict(item.split("=", 1) for item in args.output)
        )
    except (FileNotFoundError, ImportError, ProfileError, ValueError) as exc:
        print(f"cannot check conformance: {exc}")
        return EXIT_BAD_INPUT
    write(result, out)
    print(summary_text(result))
    print(f"conformance written to {out}")
    return int(result["exit_code"])


def report_command(args) -> int:
    from fdo_verify.report import exit_code, levels_report, summary_text, write

    run = Path(args.run).resolve()
    if not run.is_dir():
        print(f"report: run folder not found: {run}")
        return 2
    folders = [Path(f).resolve() if f else None for f in (args.conformance, args.verdict, args.comparison)]
    out = Path(args.out).resolve()
    try:
        report = levels_report(run, *folders, out_dir=out)
    except ValueError as exc:
        print(f"cannot report: {exc}")
        return 2
    write(report, out)
    print(summary_text(report))
    return exit_code(report)


def reference_from_run_command(root: Path | None, args) -> int:
    from fdo_verify.core.profile import ProfileError, load_profile, pin_anchor
    from fdo_verify.runs.reference import build_from_run

    if not (args.from_run and args.out and args.accepted_by):
        print("reference needs --from-run, --out and --accepted-by")
        return 2
    acceptance = {"accepted_by": args.accepted_by, "basis": list(args.basis), "self_accepted": bool(args.self_accepted)}
    if args.reference_executed_by:
        acceptance["reference_executed_by"] = args.reference_executed_by
    try:
        profile = load_profile(Path(args.profile).resolve() if args.profile else root / "verification_profile.toml")
        digest = build_from_run(
            Path(args.from_run).resolve(), Path(args.out).resolve(), profile, acceptance, args.role or None
        )
    except (FileNotFoundError, ImportError, ProfileError, ValueError) as exc:
        print(f"reference: {exc}")
        return 2
    if args.pin:
        pin_anchor(profile.path, digest)
        print(f"anchor pinned in {profile.path.name}")
    print(f"reference bundle written to {Path(args.out).resolve()}")
    return 0


def profile_command(path: Path) -> int:
    from fdo_verify.core.profile import ProfileError, load_profile

    try:
        profile = load_profile(path)
    except (FileNotFoundError, ProfileError) as exc:
        print(f"profile invalid: {exc}")
        return 2
    for key, value in profile.identity().items():
        print(f"{key}: {value}")
    print(f"stages: {', '.join(profile.stages['order'])} (required: {', '.join(profile.required_stages)})")
    print(
        f"variables: {len(profile.all_fields)}; support policy: {profile.support['policy']}; "
        f"anchor pinned: {'yes' if profile.reference.get('anchor_sha256') else 'no'}"
    )
    print("profile valid")
    return 0


def finalize_run_command(args) -> int:
    from fdo_verify.runs.records import RECORD_FILE, RunIdentityError, RunRecord, capture, finalize_run, read_run_record

    run = Path(args.run).resolve()
    record = read_run_record(run) if (run / RECORD_FILE).exists() else RunRecord()
    for item in args.software:
        key, _, value = item.partition("=")
        record.software[key] = value
    record.case = args.case or record.case
    record.decimal_precision = args.decimal_precision or record.decimal_precision
    if not record.environment:
        record.environment = {
            **capture(),
            "captured_by": "finalize-run on the finalizing machine, after the run (not read from the execution)",
        }
    if args.effective_config:
        from fdo_verify.runs.records import effective_config

        resolved = json.loads(Path(args.effective_config).read_text(encoding="utf-8"))
        record.effective_config = {**effective_config(resolved, resolved=resolved), "parameters": resolved}
        record.effective_config["method"] += f"; read from {Path(args.effective_config).name} given to finalize-run"
    for item in args.input:
        role, _, rest = item.partition("=")
        digest, _, name = rest.partition(":")
        if not (role and digest):
            print(f"finalize-run: --input needs role=sha256[:name], got {item!r}")
            return 2
        record.inputs = [i for i in record.inputs if i.get("role") != role]
        record.inputs.append(
            {
                "name": name or role,
                "role": role,
                "kind": "declared to finalize-run",
                "access": "unknown",
                "sha256": digest,
            }
        )
    outputs = dict(item.split("=", 1) for item in args.output)
    if not outputs:
        print("finalize-run: at least one --output role=path is required")
        return 2
    try:
        finalize_run(run, record, outputs, new_run=args.new_run, amend=args.amend)
    except FileNotFoundError as exc:
        print(f"finalize-run: {exc}")
        return 2
    except RunIdentityError as exc:
        print(f"finalize-run refused: {exc}")
        return 2
    print(f"run {record.run_id} finalized: {len(outputs)} output(s) bound in {run / RECORD_FILE}")
    return 0


def evidence_check_command(args) -> int:
    from fdo_verify.core.rules import RULES_FILE
    from fdo_verify.levels.verdict import OK, check_verdict

    if not (args.verdict and args.run and args.reference):
        print("evidence-check: give --verdict with --run and --reference")
        return 2
    bases = {"run": Path(args.run).resolve(), "reference": Path(args.reference).resolve(), "rules": RULES_FILE.parent}
    if args.base:
        bases["profile"] = Path(args.base).resolve()
    else:
        try:
            bases["profile"] = root_of(None)
        except SystemExit:
            pass
    result = check_verdict(Path(args.verdict).resolve(), bases)
    print(json.dumps(result, indent=1, default=str))
    return 0 if result["status"] == OK else 3


if __name__ == "__main__":
    sys.exit(main())
