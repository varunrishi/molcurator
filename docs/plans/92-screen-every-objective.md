# Plan: #92 Multi-objective targets, SCREEN on every objective

> Working plan for branch `feat/92-screen-every-objective`. **Delete this file before the PR merges.**
> Parent issue: #60. Siblings: #91 (schema, merged in #99), #93 (ranking across objectives),
> #94 (dataset columns and run summary).

## Decisions

- SCREEN, per objective, uses the most accurate value the molecule has **for that objective**
  (QM, else xTB, else ML). A molecule is screened in only if every objective passes, each within its
  own margin (`objective.margin`, else `screening.margin`). No value for an objective fails it.
- Every objective is hard. Soft objectives are left for later.
- Multi-objective runs are still refused until #93 (ranking): a clear check at run start, instead of
  the run reaching PREDICT and then crashing in `write_summary`. The per-objective pipeline is
  exercised by tests.
- Records gain `values: {objective: {"ml" | "xtb" | "qm": value}}` for every objective. The flat
  `xtb`, `ml` and `qm` fields stay as the first objective's values, so CURATE, the decisions, trace
  evaluation, the app and the dataset (#94) are unchanged, and single-objective runs stay identical.
- One trained model per objective (`AgentState.models`).
- The xTB -> DFT correction applies to `homo_lumo_gap` values only.
- A molecule is marked failed if any objective's tool fails.

## Steps

| # | Change | File | Status |
|---|---|---|---|
| 1 | Branch and this plan file | `docs/plans/` | done |
| 2 | `MoleculeRecord.values`, `RoundStats.screened_out_by`, `AgentState.models` | `agent/state.py` | done |
| 3 | `objective_value(m, name)`: best level available for one objective | `agent/summaries.py` | done |
| 4 | `failing_objectives(m, config)`: objectives failed (no value, or outside window + margin) | `agent/summaries.py` | done |
| 5 | `xtb_fields(value, config, name)`: correction for `homo_lumo_gap` only (callers pass the first objective for now) | `agent/nodes.py` | done |
| 6 | PREDICT loops over `config.objectives`, filling `values` | `agent/nodes.py` | done |
| 7 | TRAIN: one model per objective | `agent/nodes.py` | done |
| 8 | ML PREDICT loops over objectives | `agent/nodes.py` | done |
| 9a | Helpers `per_objective` (one tool call per objective, R2.4 check) and `merge_values` | `agent/nodes.py` | done |
| 9b | VALIDATE loops over objectives, using the helpers | `agent/nodes.py` | done |
| 10 | `screen_node`: screened in only if no objective fails (after 6-9, so `values` is filled first) | `agent/nodes.py` | done |
| 11 | `close_round`: count which objective rejected what | `agent/nodes.py` | done |
| 12 | Run-start refusal for several objectives (#93) | `agent/runner.py` | done |
| 13a | Test: SCREEN rule on hand-built molecules (best level per objective, all must pass) | `tests/agent/test_objectives.py` | done |
| 13b | Test: PREDICT, TRAIN, ML PREDICT, SCREEN, close_round fill per-objective values, models, stats | `tests/agent/test_objectives.py` | done |
| 13c | Test: VALIDATE gives ML-only molecules xTB, then QM, for every objective | `tests/agent/test_objectives.py` | done |
| 13d | Test: run_agent refuses several objectives, leaves no run folder | `tests/agent/test_objectives.py` | done |
| 13e | Test: single-objective run, `values` mirrors the flat fields; full suite | `tests/agent/test_objectives.py` | done |
| 14a | README, `config.target` error text (only #93 left), this plan | `README.md`, `config.py` | done |
| 14b | Author reviews, commits, pushes, opens the PR; delete this file before merge | | to do |

## Out of scope (notes for later)

- **#94:** CURATE checking every objective, and dataset columns per objective. The flat `xtb_raw` and
  `xtb_extrapolated` mirror the first objective, so with `homo_lumo_gap` second the dataset loses its
  extrapolation flag.
- **#61:** cost tiers, free-tier objectives first with short-circuit. Also: `RoundStats.xtb_runs` and `qm_calls`
  count molecules, not tool calls; with several objectives each molecule gets one call per objective.
- **Tool contract:** PREDICT is called once per objective, so xTB repeats the geometry work; one
  call for several properties needs a contract change.
