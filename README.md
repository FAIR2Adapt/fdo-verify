# fdo-verify

Status: under development.

fdo-verify checks whether an execution of a case-study model agrees with an accepted reference execution, at which
level, and at which stage the two first differ. It reads outputs and run descriptions; it runs no model and makes no
scientific judgement. Developed in the FAIR2Adapt project.

| Level | Question | Outcome |
|---|---|---|
| V0 conformance | Do the outputs and their run description match the profile? | PASS, FAIL or INCONCLUSIVE |
| V1 repeatability | Does the same team obtain the reference result again? | PASS, FAIL or INCONCLUSIVE |
| V2 reproducibility | Does another team obtain the reference result? | PASS, FAIL or INCONCLUSIVE |
| V3 comparison | How close is another implementation? | readings, no verdict |

## Install

Python 3.12 is required.

```bash
pip install -e ".[dev]"
python -m pytest tests/public
fdo-verify demo --out build/demo
```

The demo compares eight synthetic executions with the reference of the synthetic case; it needs no data.

## Usage

| Input | Content |
|---|---|
| Run folder | output files and the producer's `run_info.json` (or `run_record.json`, or a Workflow Run RO-Crate) |
| Profile | compared variables, stages, required outputs and identity items (template: `cases/_template`) |
| Reference bundle | an accepted execution, built once with `reference` |

The commands, in order: describe the execution, check it at V0, accept it as reference, compare another execution
(V1/V2), compare the cells of another implementation (V3).

```bash
fdo-verify import-run --run RUN --output public_cells=CELLS_FILE --executor-role NAME
fdo-verify conform --run RUN --profile PROFILE --out OUT/v0
fdo-verify reference --from-run RUN --profile PROFILE --out BUNDLE --accepted-by NAME --pin
fdo-verify compare --run RUN2 --reference BUNDLE --profile PROFILE --out OUT/v1
fdo-verify diagnose --candidate OTHER_CELLS --reference CELLS_FILE --profile PROFILE --out OUT/v3
```

`fdo-verify <command> --help` lists options. Without `run_info.json` (example: `cases/_template`) use `finalize-run`;
`import-run --input-sources FILE` records the published files behind the inputs.

| Command | Writes |
|---|---|
| `conform` | `conformance.json`, `summary.md` |
| `compare` | `verdict.json`, `evidence_record.json`, `summary.md`, CSV tables |
| `diagnose` | `diagnostic.json`, `summary.md` |
| `report` | `verification_report.json`, `verification_report.md` for one run |

| Exit code | Meaning |
|---|---|
| 0 | PASS |
| 3 | FAIL |
| 5 | INCONCLUSIVE |
| 6 | readings only (V3) |
| 2 | bad input |
| 4 | reference built under another profile or rule set |

## Profile

- `[[variables]]`: one entry per compared variable (name, stage, kind), with an optional tolerance (`rtol`, `atol`).
- `[expect]`: optional facts checked at V0 (file name, format, number of cells, cell area, inputs, parameter values).
- `min_spearman`, `within_one_class`: optional acceptance criteria per variable, read at V3.

Default tolerances are versioned in `src/fdo_verify/core/rules.toml`.

## Development

```bash
make check
docker build -f integrations/lifewatch/Dockerfile -t fdo-verify .
```

`make check` runs the linter and the public tests; the image is a container step for workflow systems.

Licence: MIT.
