"""Outcome of each verification level on the synthetic case."""

from pathlib import Path

from fdo_verify.cli import main
from fdo_verify.demo import DECLARED, base_record, fixture_cells, write_candidate

CASE = Path(__file__).resolve().parents[2] / "cases" / "synthetic" / "transfer_demo"
PROFILE = str(CASE / "verification_profile.toml")


def execution(folder, commit=None, described=True):
    units, cells = fixture_cells()
    record = base_record(units, DECLARED) if described else None
    if commit:
        record.software["commit"] = commit
    return write_candidate(folder, cells, record)


def test_v0_conformance(tmp_path):
    run = execution(tmp_path / "run")
    assert main(["conform", "--run", str(run), "--profile", PROFILE, "--out", str(tmp_path / "v0")]) == 0


def test_v1_pass_fail_inconclusive(tmp_path):
    def compare(run):
        return main(["--root", str(CASE), "compare", "--run", str(run), "--out", str(tmp_path / "v1")])

    assert compare(execution(tmp_path / "same")) == 0
    assert compare(execution(tmp_path / "other", commit="other")) == 3
    assert compare(execution(tmp_path / "bare", described=False)) == 5


def test_v3_gives_readings_only(tmp_path):
    cells = execution(tmp_path / "run") / "cells.csv"
    reference = CASE / "reference" / "public" / "cells.csv"
    args = ["diagnose", "--candidate", str(cells), "--reference", str(reference), "--profile", PROFILE]
    assert main(args + ["--out", str(tmp_path / "v3")]) == 6
