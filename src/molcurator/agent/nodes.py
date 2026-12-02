"""Tool-step nodes: each calls one tool through the Toolset and updates the molecule records (R1).

Every node is (state, config, tools) -> dict of changed fields; graph.py binds config and tools.
"""
import random
from pathlib import Path

from molcurator.agent.decisions import RoundPlan
from molcurator.agent.state import AgentState, MoleculeRecord, RoundStats
from molcurator.agent.summaries import best_estimate, failing_objectives, parent_options, target_distance
from molcurator.agent.toolset import Toolset
from molcurator.config import RunConfig
from molcurator.schemas import Candidate, CuratedEntry, Prediction, Status, TrainingExample, TrainResult


def generate_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """GENERATE: candidates from this round's chosen parents; repeats are kept as "duplicate" (R1.3, R1.5)."""
    plan = RoundPlan(**state["round_plan"])
    options = parent_options(state, config)  # the same table the plan-round decision chose from
    parents = [options[pid] for pid in plan.parents]  # an unknown id raises: a whole-step error (R1.7)
    seen = {m["smiles"] for m in state["molecules"].values()} | set(config.seeds)
    molecules = dict(state["molecules"])
    for c in tools.generate(parents, plan.settings(), state["round"], config.rng_seed):
        molecules[c.id] = MoleculeRecord(id=c.id, smiles=c.smiles, round=c.round, parent=c.parent_smiles,
                                         status="duplicate" if c.smiles in seen else "generated",
                                         xtb=None, xtb_raw=None, xtb_extrapolated=None, ml=None, qm=None,
                                         qm_method=None, values={}, xyz_path=None, error=None)
        seen.add(c.smiles)
    return {"molecules": molecules}


def per_objective(candidates: list, config: RunConfig, call) -> dict[str, dict]:
    """Run one tool call per objective (#92) and regroup: candidate id -> objective -> result."""
    ids = sorted(c.id if hasattr(c, "id") else c for c in candidates)
    got = {}
    for o in config.objectives:
        results = call(o)
        if sorted(r.candidate_id for r in results) != ids:
            raise ValueError("tool must return exactly one result per candidate (R2.4)")
        for r in results:
            got.setdefault(r.candidate_id, {})[o.name] = r
    return got


def merge_values(m: MoleculeRecord, level: str, by_objective: dict[str, float | None]) -> dict:
    """A molecule's `values` with `level` set for every objective that got a value (#92)."""
    values = {n: dict(levels) for n, levels in m.get("values", {}).items()}
    for name, value in by_objective.items():
        if value is not None:
            values.setdefault(name, {})[level] = value
    return values


def xtb_fields(value: float | None, config: RunConfig, name: str) -> dict:
    """A molecule's xTB fields from one calculated xTB value of objective `name`. With predict.correction
    and a homo_lumo_gap value, `xtb` is the DFT-like value slope * xTB + intercept, so everything after
    PREDICT (TRAIN, ML, SCREEN, the decisions, CURATE) works in the units of the user's target window;
    `xtb_raw` keeps what xTB gave. The correction is fitted on gaps, so other properties pass through."""
    c = config.predict.correction if name == "homo_lumo_gap" else None
    if value is None or c is None:
        return {"xtb": value, "xtb_raw": value, "xtb_extrapolated": None if value is None else False}
    return {"xtb": c.slope * value + c.intercept, "xtb_raw": value,
            "xtb_extrapolated": not c.xtb_range[0] <= value <= c.xtb_range[1]}


def predict_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """PREDICT: xTB value for each newly generated molecule; failures are recorded, not dropped (R1.6)."""
    molecules = dict(state["molecules"])
    generator = state["round_plan"]["generator"]  # records don't store it; the round's plan does
    todo = [Candidate(id=m["id"], smiles=m["smiles"], parent_smiles=m["parent"], round=m["round"], generator=generator)
            for m in molecules.values() if m["status"] == "generated"]  # duplicates are skipped (R1.5)
    # xTB is slow, so only a seeded random sample of this round's new candidates gets it (R10.1);
    # the rest stay "generated" for ML PREDICT. Sorting by id keeps the call order stable.
    rng = random.Random(f"xtb-sample-{config.rng_seed}-{state['round']}")
    todo = sorted(rng.sample(todo, min(config.predict.n_xtb, len(todo))), key=lambda c: c.id)
    first = config.objectives[0].name
    results = {}  # objective -> candidate id -> Prediction
    for o in config.objectives:
        got = tools.predict(todo, o, Path(state["run_dir"]) / "xyz")
        if sorted(p.candidate_id for p in got) != sorted(c.id for c in todo):
            raise ValueError("predict must return exactly one result per candidate (R2.4)")
        results[o.name] = {p.candidate_id: p for p in got}
    for c in todo:
        ps = {name: by_id[c.id] for name, by_id in results.items()}
        failed = next((p for p in ps.values() if p.status is not Status.ok), None)
        p = ps[first]  # flat fields and geometry: the first objective's (#92)
        molecules[c.id] = {**molecules[c.id], "status": "failed" if failed else "predicted",
                           **xtb_fields(p.value, config, first), "error": failed.error if failed else None,
                           "values": {n: {"xtb": xtb_fields(q.value, config, n)["xtb"]} for n, q in ps.items() if q.value is not None},
                           "xyz_path": str(p.xyz_path) if p.xyz_path else None}
    return {"molecules": molecules}


def train_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """TRAIN: for each objective, once enough molecules have its xTB value, fit an ML model on them
    (R10.2, R10.3, #92). An objective below train.min_examples gets no model this round, so ML PREDICT
    leaves candidates unscored (R10.5). `model` stays the first objective's, for progress and traces."""
    models = {}
    for o in config.objectives:
        examples = [TrainingExample(smiles=m["smiles"], value=m["values"][o.name]["xtb"])
                    for m in state["molecules"].values() if m.get("values", {}).get(o.name, {}).get("xtb") is not None]
        if len(examples) < config.train.min_examples:
            continue
        folder = Path(state["run_dir"]) / "models" / f"round-{state['round']}"
        result = tools.train(examples, o, folder if len(config.objectives) == 1 else folder / o.name)
        models[o.name] = result.model_dump(mode="json")  # plain data, so checkpoints stay simple
    if not models:
        return {}
    return {"models": {**state.get("models", {}), **models}, "model": models.get(config.objectives[0].name, state["model"])}


def ml_predict_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """ML PREDICT: score this round's candidates that xTB did not run on, with each objective's model
    (R10.4, #92). Until every objective has a trained model they become "unscored", a final status (R10.5).
    """
    molecules = dict(state["molecules"])
    ids = [i for i, m in molecules.items() if m["status"] == "generated"]  # outside the xTB sample
    if not ids:
        return {}
    # checkpoints from before #92 have `model` but no `models`
    models = state.get("models") or ({config.objectives[0].name: state["model"]} if state["model"] else {})
    if any(o.name not in models for o in config.objectives):
        return {"molecules": {**molecules, **{i: {**molecules[i], "status": "unscored"} for i in ids}}}
    generator = state["round_plan"]["generator"]
    todo = [Candidate(id=i, smiles=molecules[i]["smiles"], parent_smiles=molecules[i]["parent"],
                      round=molecules[i]["round"], generator=generator) for i in ids]
    results = {}  # objective -> candidate id -> Prediction
    for o in config.objectives:
        got = tools.ml_predict(todo, o, TrainResult(**models[o.name]))
        if sorted(p.candidate_id for p in got) != sorted(ids):
            raise ValueError("ml_predict must return exactly one result per candidate (R2.4)")
        results[o.name] = {p.candidate_id: p for p in got}
    for i in ids:
        ps = {name: by_id[i] for name, by_id in results.items()}
        failed = next((p for p in ps.values() if p.status is not Status.ok), None)
        values = {n: {**molecules[i].get("values", {}).get(n, {}), "ml": p.value} for n, p in ps.items() if p.value is not None}
        molecules[i] = {**molecules[i], "status": "failed" if failed else "ml_predicted",
                        "ml": ps[config.objectives[0].name].value, "error": failed.error if failed else None, "values": values}
    return {"molecules": molecules}


def screen_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """SCREEN (a rule, not an LLM call): a molecule passes if, for every objective, its most accurate
    value for that objective (QM, else xTB, else ML) lies in the objective's window widened by its
    margin (R1.4, #92). Only this round's predicted molecules change."""
    molecules = dict(state["molecules"])
    for mol_id, m in molecules.items():
        if m["status"] in ("predicted", "ml_predicted"):  # xTB-sampled and ML-scored molecules (R1.4)
            molecules[mol_id] = {**m, "status": "screened_out" if failing_objectives(m, config) else "screened_in"}
    return {"molecules": molecules}


def validate_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """VALIDATE: QM value for each molecule in this round's QM batch, which is already trimmed to the
    QM budget (R4.2) and possibly edited at approval (R5.2). An empty batch runs no QM.
    qm_batch is left as selected; close_round counts the QM and extra xTB calls from the records."""
    if not state["qm_batch"]:
        return {}
    molecules = dict(state["molecules"])
    # An ML-only molecule has no geometry, and QM needs one to start from: xTB first gives it a
    # geometry and an xTB value; if xTB fails, it is marked failed and skips QM ("option A", plan.md).
    no_geometry = [Candidate(id=i, smiles=molecules[i]["smiles"], parent_smiles=molecules[i]["parent"],
                             round=molecules[i]["round"], generator=state["round_plan"]["generator"])
                   for i in state["qm_batch"] if molecules[i]["xyz_path"] is None]
    first = config.objectives[0].name  # flat fields and geometry: the first objective's (#92)
    if no_geometry:
        got = per_objective(no_geometry, config, lambda o: tools.predict(no_geometry, o, Path(state["run_dir"]) / "xyz"))
        for c in no_geometry:
            ps, failed = got[c.id], next((p for p in got[c.id].values() if p.status is not Status.ok), None)
            p = ps[first]
            molecules[c.id] = {**molecules[c.id], **xtb_fields(p.value, config, first), "error": failed.error if failed else None,
                               "values": merge_values(molecules[c.id], "xtb", {n: xtb_fields(q.value, config, n)["xtb"] for n, q in ps.items()}),
                               "xyz_path": str(p.xyz_path) if p.xyz_path else None, **({"status": "failed"} if failed else {})}
    batch = [i for i in state["qm_batch"] if molecules[i]["xyz_path"] is not None]
    if not batch:
        return {"molecules": molecules}
    def qm(o):  # QM starts from each molecule's xTB geometry
        items = [Prediction(candidate_id=i, status=Status.ok, value=molecules[i].get("values", {}).get(o.name, {}).get("xtb"),
                            xyz_path=molecules[i]["xyz_path"]) for i in batch]
        return tools.validate(items, o, config.qm)
    got = per_objective(batch, config, qm)
    for i in batch:
        qs, failed = got[i], next((q for q in got[i].values() if q.status is not Status.ok), None)
        molecules[i] = {**molecules[i], "status": "failed" if failed else "validated", "qm": qs[first].value,
                        "qm_method": qs[first].method, "error": failed.error if failed else None,
                        "values": merge_values(molecules[i], "qm", {n: q.value for n, q in qs.items()})}
    return {"molecules": molecules}


def curate_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """CURATE: molecules join the dataset, with a value at every level they have (R11.2, R11.3), when
    their xTB value lies inside the target (no screening margin), or else their best estimate does.
    The xTB value is the corrected one when predict.correction is set, extrapolated or not (the
    dataset flags it), and it qualifies whatever QM says and whether or not ML scored the molecule.
    Best estimate: with QM on, this round's QM-validated molecules; with QM off, screened-in ones."""
    molecules = dict(state["molecules"])
    inside = lambda v: v is not None and target_distance(v, config.target) <= 1e-9  # noqa: E731
    # pool = ([molecules[i] for i in state["qm_batch"] if molecules[i]["status"] == "validated"] if config.qm.enabled
    #         else [m for m in molecules.values() if m["status"] == "screened_in"])
    pool = [m for m in molecules.values()
            if m["status"] in ("screened_in", "selected", "validated")]
    by_xtb = [m for m in molecules.values() if m["status"] != "curated" and inside(m["xtb"])]
    hits = list({m["id"]: m for m in by_xtb + [m for m in pool if inside(best_estimate(m))]}.values())
    if not hits:
        return {}
    levels = lambda m: {"ml": m["ml"], "xtb": m["xtb"], "xtb_raw": m.get("xtb_raw"), m["qm_method"]: m["qm"]}  # noqa: E731
    entries = [CuratedEntry(id=m["id"], smiles=m["smiles"], xyz_path=m["xyz_path"], validated=m["qm"] is not None,
                            properties={k: v for k, v in levels(m).items() if k and v is not None},
                            provenance={"parent": m["parent"], "round": str(m["round"]), "seeds": ";".join(config.seeds),
                                        "generator": state["round_plan"]["generator"],  # v1 has one generator
                                        # how the xtb value was made: outside the correction's fitted range?
                                        **({} if m.get("xtb_extrapolated") is None else {"xtb_extrapolated": str(m["xtb_extrapolated"])})})
               for m in hits]
    size = tools.curate(entries, Path(state["run_dir"]))  # idempotent, so a resumed re-run adds nothing (R7.2)
    for m in hits:
        molecules[m["id"]] = {**m, "status": "curated"}
    return {"molecules": molecules, "dataset_size": size}


def close_round_node(state: AgentState, config: RunConfig, tools: Toolset) -> dict:
    """End of round: count what happened and append a RoundStats entry (R3.3, R4.1, R8.3)."""
    r, molecules, batch = state["round"], state["molecules"], state["qm_batch"]
    this_round = [m for m in molecules.values() if m["round"] == r]
    batch_records = [molecules[i] for i in batch]
    failed = {m["id"] for m in this_round + batch_records if m["status"] == "failed"}
    passed = {"screened_in", "selected", "validated", "curated"}
    # A QM failure has an xTB value (it passed the screen first); a PREDICT failure has none. Every
    # QM-batch molecule passed the screen, including an ML-only one whose xTB then failed in VALIDATE.
    screened_in = [m for m in this_round if m["status"] in passed or m["id"] in batch
                   or (m["status"] == "failed" and m["xtb"] is not None)]
    # In VALIDATE, ML-only batch molecules (the only ones with an ML value) got xTB first, and QM ran
    # on those with a geometry; molecules whose extra xTB failed made no QM call.
    extra_xtb = sum(m["ml"] is not None for m in batch_records)
    qm_calls = sum(m["xyz_path"] is not None for m in batch_records)
    new = [m for m in this_round if m["status"] != "duplicate"]
    screened_out_by = {o.name: 0 for o in config.objectives}  # one molecule may count under several (#92)
    for m in this_round:
        if m["status"] == "screened_out":
            for name in failing_objectives(m, config):
                screened_out_by[name] += 1
    stats = RoundStats(round=r, generated=len(this_round),
                       duplicates=len(this_round) - len(new),
                       xtb_runs=min(config.predict.n_xtb, len(new)) + extra_xtb,  # PREDICT's sample (R10.1) + VALIDATE's
                       ml_predicted=sum(m["ml"] is not None for m in this_round),
                       unscored=sum(m["status"] == "unscored" for m in this_round),
                       failed=len(failed), screened_in=len(screened_in), screened_out_by=screened_out_by,
                       selected=len(batch), qm_calls=qm_calls,
                       # dataset growth this round: right with QM on or off, and on resume (curate is idempotent)
                       hits=state["dataset_size"] - sum(s["hits"] for s in state["round_stats"]))
    return {"round_stats": [*state["round_stats"], stats]}
