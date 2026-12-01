# Plan: #91 Multi-objective targets, schema and config parsing

> Working plan for branch `feat/91-multi-objective-schema`. **Delete this file before the PR merges.**
> Parent issue: #60. Siblings: #92 (SCREEN on every objective), #93 (ranking across objectives),
> #94 (dataset columns and run summary).

## Decisions

- Separate PR: `Closes #91`, mentions #60 (which stays open).
- A two-objective config **parses**, but refuses to **run** until #92: `config.target` raises with a
  clear message when there is more than one objective, so a run cannot silently screen on the first.
- Each objective has its own optional `margin`; without one it falls back to `screening.margin`.
- `weight` and `margin` live on a new `Objective` class in `config.py`, not on `PropertyTarget` in
  `schemas.py`: they are agent settings, not tool inputs, so the tool contract does not change.
- A single-objective config dumps and saves exactly as before: a `target:` mapping, with the default
  weight and margin left out. The app server, web UI and trace evaluation read `config.yaml` as plain
  data and keep working unchanged.
- Hard vs soft objectives: left to #92.
- `screening.margin` defaults to 0: a margin depends on the property and PREDICT level, so no hidden
  default. Mention in the PR: a config without `screening.margin` now screens strictly inside the window.

## What `weight` means

Relative importance when candidates are **ranked** across objectives (#93: parent choice and the QM
batch). It never changes pass/fail: every objective's window must be met. #93 will need to scale each
objective's distance (e.g. by its margin or window width) before weighting, since the units differ.

## Steps

| # | Change (all in `src/molcurator/config.py` unless noted) | Status |
|---|---|---|
| 1 | `Objective(PropertyTarget)`: `weight` (> 0, default 1), `margin` (>= 0 or None), unknown keys refused | done |
| 2 | `RunConfig.objectives` + `_read_target`: `target:` is a mapping or a list | done |
| 3 | `target` property: the one objective, or a clear error for several | done |
| 4 | `_write_target`: dumps `objectives` back as `target:` (a mapping for one objective) | done |
| 4b | `Objective._skip_defaults`: leaves `weight: 1` and `margin: None` out of dumps | done |
| 5 | `_objectives_are_properties`: `check_target` per objective; a repeated property is refused | done |
| 6 | `_predict_level_works`: PREDICT level checked for every objective | done |
| 7 | `_correction_only_for_gaps`: correction allowed if any objective is `homo_lumo_gap` (names quoted, so the one-objective message is unchanged) | done |
| 8a | `screening.margin` defaults to 0 (was 0.2 eV); it is in the target's own units. Shipped configs set theirs | done |
| 8b | Several objectives: each uses its own `margin`, else 0; a non-zero `screening.margin` is refused (`_margins_per_objective`) | done |
| 9 | Tests in `tests/test_config.py` (below) | done (12 new tests; correction case in `tests/agent/test_xtb_correction.py`) |
| 10 | Full suite matches `main` (11 ORCA tests fail on the dev machine, before and after) | done: 11 failed (same ORCA tests as `main`), 423 passed, 2 skipped |
| 11 | Author reviews, commits, pushes, opens the PR; delete this file before merge | to do |

### Tests (step 9)

- One objective as a mapping, and as a one-element list.
- Two objectives, with weights and margins.
- Unknown property and unit mismatch refused at load, per objective (including the second one).
- Empty list and a non-mapping entry refused.
- The same property twice refused.
- `configs/homo_lumo.yaml` and `configs/tadf.yaml` load unedited.
- Dump -> YAML -> reload gives an equal `RunConfig`, and the dumped `target` has today's shape.
- `config.target` raises for two objectives.

## Open

- A config may also say `objectives:` directly (it is a real field). Default: leave it allowed.
- Load errors name the field `objectives` (e.g. `objectives.1`) though the YAML says `target:`; renaming
  it needs an error wrapper in `load_config`. Default: leave as is.

## Notes to hand to #63 / #92 / #94

- **#63:** tie each correction to the objective (property) it corrects; `_correction_only_for_gaps` then
  becomes "every correction matches an objective" instead of "`homo_lumo_gap` is among the objectives".

- **#92:** with `predict.method: null` each property takes its own default level (GFN2-xTB for the
  gap, B97-3c TD-DFT for `s1_t1_gap`), so mixed objectives predict at two levels in one run.
- **#92:** the xTB -> DFT correction (`agent/nodes.py:36`) is applied to a molecule's one `xtb` value;
  once a molecule carries a value per objective it must apply to the gap's value only.
- **#94:** `trace_v1_evaluation.py:45` and `app/server/run_files.py` (and `app/web/js/monitor.js`,
  `form.js`) expect one `target` mapping; a multi-objective config dumps a list.
