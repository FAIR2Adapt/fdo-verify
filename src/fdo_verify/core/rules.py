"""Versioned acceptance rules (rules.toml) with their hash."""

from __future__ import annotations

import hashlib
import tomllib
from functools import lru_cache
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent / "rules.toml"


class Rules(dict):
    """The parsed rules with the version and the SHA-256 of the file they came from."""

    version: str
    sha256: str


@lru_cache(maxsize=1)
def load_rules(path: Path | None = None) -> Rules:
    file = Path(path) if path else RULES_FILE
    raw_bytes = file.read_bytes()
    rules = Rules(tomllib.loads(raw_bytes.decode("utf-8")))
    rules.version = str(rules["version"])
    rules.sha256 = hashlib.sha256(raw_bytes).hexdigest()
    return rules


def rules_identity() -> dict:
    rules = load_rules()
    return {"version": rules.version, "sha256": rules.sha256, "file": RULES_FILE.name}
