"""The verification profile of a case: the authoritative statement of what a candidate must show."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from fdo_verify.core.status import CLAIM_LEVELS

PROFILE_FILE = "verification_profile.toml"
POLICY_EXCLUDED = ("reference",)  # outside the policy hash: the anchor pin is set after the bundle is built
REQUIRED_TABLES = ("support", "stages", "variables", "output_contract", "identity", "numerics")


EXPECT_KEYS = ("file", "format", "rows", "min_members", "cell_area_m2", "inputs", "parameters")

EXPECT_FORMATS = ("FlatGeobuf", "GeoPackage", "Parquet", "Shapefile", "GeoJSON", "JSON", "CSV")


class ProfileError(ValueError):
    pass


def keyed_variables(profile_table: dict) -> dict:
    """The table with a ``[[variables]]`` list (name, stage, kind, optional rtol and atol) in its keyed form."""
    entries = profile_table.get("variables")
    if not isinstance(entries, list):
        return profile_table
    stages = dict(profile_table.get("stages", {}))
    explicit_order = "order" in stages
    order = list(stages.get("order", []))
    variables = {}
    for entry in entries:
        semantics = dict(entry)
        name, stage = semantics.pop("name", None), semantics.pop("stage", None)
        if not name or not stage:
            raise ProfileError("every [[variables]] entry needs 'name' and 'stage'")
        if name in variables:
            raise ProfileError(f"[[variables]] declares '{name}' twice")
        if stage not in order:
            if explicit_order:
                raise ProfileError(f"stage '{stage}' of variable '{name}' is not in [stages] order")
            order.append(stage)
        variables[name] = semantics
        if name not in stages.get(stage, []):
            stages[stage] = [*stages.get(stage, []), name]
    stages["order"] = order
    return {**profile_table, "stages": stages, "variables": variables}


@dataclass
class VerificationProfile:
    id: str
    version: str
    scope: str
    data: dict
    sha256: str
    policy_sha256: str
    path: Path | None = None
    source: str = "case"  # case | explicit | bundle

    def identity(self) -> dict:
        return {
            "id": self.id,
            "version": self.version,
            "sha256": self.sha256,
            "policy_sha256": self.policy_sha256,
            "file": self.path.name if self.path else None,
            "source": self.source,
        }

    @property
    def support(self) -> dict:
        return self.data["support"]

    @property
    def stages(self) -> dict:
        return self.data["stages"]

    @property
    def required_stages(self) -> list[str]:
        return list(self.stages.get("required", self.stages["order"]))

    def stage_fields(self, stage: str) -> list[str]:
        return list(self.stages.get(stage, []))

    @property
    def all_fields(self) -> list[str]:
        return [f for stage in self.stages["order"] for f in self.stage_fields(stage)]

    @property
    def variables(self) -> dict:
        return self.data["variables"]

    @property
    def aliases(self) -> dict:
        return dict(self.data.get("aliases", {}))

    @property
    def output_contract(self) -> dict:
        return self.data["output_contract"]

    @property
    def identity_policy(self) -> dict:
        return self.data["identity"]

    @property
    def inputs(self) -> dict:
        return self.data.get("inputs", {})

    @property
    def environment(self) -> dict:
        return self.data.get("environment", {"items": [], "gating": False})

    @property
    def numerics(self) -> dict:
        return self.data["numerics"]

    @property
    def reference(self) -> dict:
        return self.data.get("reference", {})

    @property
    def bundle_profile_id(self) -> str | None:
        """The profile a bundle may have been built for when this profile judges it (declared, never inferred)."""
        value = self.reference.get("bundle_profile_id")
        return str(value) if value else None

    @property
    def claim_level(self) -> str:
        """V1 (default) or V2: the level a PASS under this profile claims."""
        return str(self.data.get("claim", {}).get("level", "V1"))

    @property
    def consistency_gate(self) -> str:
        """mandatory | informative | not_applicable (informative when the profile says nothing)."""
        return str(self.data.get("oracle", {}).get("consistency", "informative"))


def policy_hash(profile_table: dict) -> str:
    policy = {k: v for k, v in profile_table.items() if k not in POLICY_EXCLUDED}
    return hashlib.sha256(json.dumps(policy, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def validate_expect(expect) -> list[str]:
    if not isinstance(expect, dict):
        return ["[expect] must be a table"]
    problems = [f"[expect] unknown key '{key}'" for key in expect if key not in EXPECT_KEYS]
    if "file" in expect and not isinstance(expect["file"], str):
        problems.append("[expect] file must be a file name")
    if "format" in expect and str(expect["format"]).lower() not in [f.lower() for f in EXPECT_FORMATS]:
        problems.append(f"[expect] format must be one of {', '.join(EXPECT_FORMATS)}")
    for key in ("rows", "min_members"):
        value = expect.get(key)
        if key in expect and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            problems.append(f"[expect] {key} must be an integer >= 0")
    area = expect.get("cell_area_m2")
    if "cell_area_m2" in expect and (isinstance(area, bool) or not isinstance(area, (int, float)) or area <= 0):
        problems.append("[expect] cell_area_m2 must be a positive number")
    inputs = expect.get("inputs")
    if "inputs" in expect and not (
        isinstance(inputs, dict)
        and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in inputs.values())
    ):
        problems.append("[expect] inputs must map each input role to its number of source files")
    if "parameters" in expect and not isinstance(expect["parameters"], dict):
        problems.append("[expect] parameters must map parameter names to values")
    return problems


def criteria_problems(field: str, semantics: dict) -> list[str]:
    """Checks of the acceptance criteria a variable may declare (read at level V3)."""
    problems = []
    for key, low in (("min_spearman", -1.0), ("within_one_class", 0.0)):
        value = semantics.get(key)
        if key in semantics and (
            isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= 1.0
        ):
            problems.append(f"[variables.{field}] {key} must be a number in [{low:g}, 1]")
    if "positive_only" in semantics and not isinstance(semantics["positive_only"], bool):
        problems.append(f"[variables.{field}] positive_only must be true or false")
    breaks = semantics.get("classes")
    if "within_one_class" in semantics and breaks is None:
        problems.append(f"[variables.{field}] within_one_class needs 'classes' (the class breaks)")
    if breaks is not None and not (
        isinstance(breaks, list)
        and breaks
        and all(isinstance(b, (int, float)) and not isinstance(b, bool) for b in breaks)
        and breaks == sorted(breaks)
    ):
        problems.append(f"[variables.{field}] classes must be an ascending list of class breaks")
    return problems


def validate(profile_table: dict) -> list[str]:
    problems = [f"missing table [{t}]" for t in REQUIRED_TABLES if t not in profile_table]
    for key in ("id", "version", "scope"):
        if not profile_table.get(key):
            problems.append(f"missing top-level key '{key}'")
    if problems:
        return problems
    stages = profile_table["stages"]
    if "order" not in stages:
        return ["[stages] needs 'order'"]
    for stage in stages["order"]:
        if not isinstance(stages.get(stage), list):
            problems.append(f"[stages] has no field list for stage '{stage}'")
    for stage in stages.get("required", []):
        if stage not in stages["order"]:
            problems.append(f"[stages] required stage '{stage}' is not in 'order'")
    fields = [f for s in stages["order"] for f in stages.get(s, [])]
    for field in fields:
        semantics = profile_table["variables"].get(field)
        if not isinstance(semantics, dict) or "kind" not in semantics:
            problems.append(f"[variables.{field}] must declare at least 'kind'")
            continue
        for key in ("rtol", "atol"):
            bound = semantics.get(key, 0.0)
            if isinstance(bound, bool) or not isinstance(bound, (int, float)) or bound < 0:
                problems.append(f"[variables.{field}] {key} must be a non-negative number")
        problems += criteria_problems(field, semantics)
    for key in ("cell_id", "count", "policy", "file_patterns"):
        if key not in profile_table["support"]:
            problems.append(f"[support] needs '{key}'")
    if profile_table["support"].get("policy") not in (None, "exact", "coverage"):
        problems.append("[support] policy must be 'exact' or 'coverage'")
    if profile_table["support"].get("id_kind") not in (None, "integer", "string"):
        problems.append("[support] id_kind must be 'integer' or 'string'")
    id_range = profile_table["support"].get("id_range")
    if id_range is not None and profile_table["support"].get("id_kind") == "string":
        problems.append("[support] id_range needs integer identifiers (id_kind = 'integer')")
    if id_range is not None and not (
        isinstance(id_range, list)
        and len(id_range) == 2
        and all(isinstance(v, int) for v in id_range)
        and id_range[0] <= id_range[1]
    ):
        problems.append("[support] id_range must be two integers [low, high]")
    if "required_outputs" not in profile_table["output_contract"]:
        problems.append("[output_contract] needs 'required_outputs'")
    elif profile_table["output_contract"].get("compared_output") not in (
        None,
        *profile_table["output_contract"]["required_outputs"],
    ):
        problems.append("[output_contract] compared_output must be one of required_outputs")
    if "required" not in profile_table["identity"]:
        problems.append("[identity] needs 'required'")
    for key in ("min_observations", "max_nonfinite_fraction"):
        if key not in profile_table["numerics"]:
            problems.append(f"[numerics] needs '{key}'")
    level = profile_table.get("claim", {}).get("level")
    if level not in (None, *CLAIM_LEVELS):
        problems.append(f"[claim] level must be one of {', '.join(CLAIM_LEVELS)}")
    patterns = profile_table["output_contract"].get("patterns")
    if patterns is not None and not (
        isinstance(patterns, dict) and all(isinstance(v, list) for v in patterns.values())
    ):
        problems.append("[output_contract] patterns must map an output role to a list of file patterns")
    contract = profile_table["output_contract"]
    if contract.get("source") is not None and not isinstance(contract["source"], str):
        problems.append("[output_contract] source must be a string naming where the output list comes from")
    software_outputs, declared = contract.get("software_outputs"), contract.get("declared")
    if software_outputs is not None and not (
        isinstance(software_outputs, list) and all(isinstance(v, str) for v in software_outputs)
    ):
        problems.append("[output_contract] software_outputs must be a list of output names")
    elif declared is not None and software_outputs is None:
        problems.append("[output_contract] declared needs software_outputs")
    elif software_outputs is not None:
        if not isinstance(declared, dict):
            problems.append("[output_contract] declared must map each required output role to a software output name")
        else:
            for role in contract.get("required_outputs", []):
                names = declared.get(role)
                names = [names] if isinstance(names, str) else names
                if not names:
                    problems.append(f"[output_contract] required output '{role}' is not declared as a software output")
                elif not isinstance(names, list) or any(n not in software_outputs for n in names):
                    problems.append(f"[output_contract] '{role}' is declared as {names}, not among software_outputs")
    if "expect" in profile_table:
        problems += validate_expect(profile_table["expect"])
    gate = profile_table.get("oracle", {}).get("consistency")
    if gate not in (None, "mandatory", "informative", "not_applicable"):
        problems.append("[oracle] consistency must be 'mandatory', 'informative' or 'not_applicable'")
    return problems


def load_profile(path: Path, source: str = "case") -> VerificationProfile:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"verification profile not found: {path}")
    raw = path.read_bytes()
    try:
        parsed = keyed_variables(tomllib.loads(raw.decode("utf-8")))
    except ProfileError as exc:
        raise ProfileError(f"{path.name}: {exc}") from exc
    problems = validate(parsed)
    if problems:
        raise ProfileError(f"{path.name}: " + "; ".join(problems))
    return VerificationProfile(
        id=str(parsed["id"]),
        version=str(parsed["version"]),
        scope=str(parsed["scope"]),
        data=parsed,
        sha256=hashlib.sha256(raw).hexdigest(),
        policy_sha256=policy_hash(parsed),
        path=path,
        source=source,
    )


def profile_for(case_root: Path | None, explicit: Path | None, bundle_dir: Path | None) -> VerificationProfile:
    """The authoritative profile: an explicit file, else the case folder's."""
    if explicit is not None:
        return load_profile(explicit, "explicit")
    if case_root is not None and (Path(case_root) / PROFILE_FILE).exists():
        return load_profile(Path(case_root) / PROFILE_FILE, "case")
    if bundle_dir is not None and (Path(bundle_dir) / PROFILE_FILE).exists():
        return load_profile(Path(bundle_dir) / PROFILE_FILE, "bundle")
    raise FileNotFoundError("no verification profile: give --root <case> (with verification_profile.toml) or --profile")


def pin_anchor(profile_path: Path, digest: str) -> None:
    """Writes the SHA-256 of the bundle's checksum file into [reference] anchor_sha256 (text edit, comments kept)."""
    path = Path(profile_path)
    text = path.read_text(encoding="utf-8")
    line = f'anchor_sha256 = "{digest}"'
    if re.search(r"^anchor_sha256\s*=", text, flags=re.M):
        text = re.sub(r"^anchor_sha256\s*=.*$", line, text, flags=re.M)
    elif re.search(r"^\[reference\]", text, flags=re.M):
        text = re.sub(r"^\[reference\]\s*$", "[reference]\n" + line, text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n\n[reference]\n" + line + "\n"
    path.write_text(text, encoding="utf-8")
