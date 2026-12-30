"""Profile declarations: variables as a list, expected facts (V0) and acceptance criteria (V3)."""

import json
import tomllib
from pathlib import Path

import numpy as np
import pytest

from fdo_verify.cli import main
from fdo_verify.core.profile import ProfileError, load_profile
from fdo_verify.demo import DECLARED, base_record, fixture_cells, write_candidate
from fdo_verify.levels.diagnose import criteria_readings

KEYED = Path(__file__).resolve().parents[2] / "cases" / "synthetic" / "transfer_demo" / "verification_profile.toml"


def write_profile(folder, text):
    path = folder / "profile.toml"
    path.write_text(text)
    return path


def test_variable_list_is_the_same_policy(tmp_path):
    table = tomllib.loads(KEYED.read_text())
    entries = [
        {"name": n, "stage": s, **table["variables"][n]} for s in table["stages"]["order"] for n in table["stages"][s]
    ]
    text = KEYED.read_text()
    start, end = text.index("[variables]"), text.index("[output_contract]")
    text = (
        text[:start]
        + text[end:]
        + "".join("\n[[variables]]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in e.items()) for e in entries)
    )
    assert load_profile(write_profile(tmp_path, text)).policy_sha256 == load_profile(KEYED).policy_sha256


def test_expected_facts(tmp_path):
    units, cells = fixture_cells()
    run = write_candidate(tmp_path / "run", cells, base_record(units, DECLARED))

    def conform(expect):
        profile = write_profile(tmp_path, KEYED.read_text() + "\n[expect]\n" + expect)
        return main(["conform", "--run", str(run), "--profile", str(profile), "--out", str(tmp_path / "v0")])

    assert conform(f'format = "CSV"\nrows = {len(cells)}\ninputs = {{ units = 1 }}\n') == 0
    assert conform(f'format = "FlatGeobuf"\nrows = {len(cells) + 1}\n') == 3
    with pytest.raises(ProfileError, match="unknown key"):
        load_profile(write_profile(tmp_path, KEYED.read_text() + "\n[expect]\ndepth = 15\n"))


def test_criteria_on_positive_values():
    reference = np.r_[np.zeros(60), np.linspace(1, 10, 40)]
    candidate = reference + np.r_[np.zeros(60), np.tile([0.3, -0.3], 20)]
    declared = {"min_spearman": 0.9, "positive_only": True, "classes": [2.0, 5.0, 8.0], "within_one_class": 0.95}
    readings = {r["criterion"]: r for r in criteria_readings(candidate, reference, declared)}
    assert readings["spearman"]["n"] == 40 and readings["spearman"]["met"]
    assert readings["within_one_class"]["measured"] == 1.0
