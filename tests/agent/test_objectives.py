"""SCREEN on every objective (#92): per-objective values, the all-must-pass rule, the refusal until #93."""
import pytest

from molcurator.agent.nodes import (
    close_round_node,
    ml_predict_node,
    predict_node,
    screen_node,
    train_node,
    validate_node,
)
from molcurator.agent.runner import run_agent
from molcurator.agent.summaries import failing_objectives
from molcurator.agent.toolset import Toolset
from molcurator.config import RunConfig
from tests.agent.fakes import FakeTools
from tests.agent.test_graph import FakeToolsRealCurate
from tests.agent.test_graph_qm import qm_config

GAP = {"name": "homo_lumo_gap", "min": 3.0, "max": 3.5, "margin": 0.2}
DIPOLE = {"name": "dipole_moment", "min": 3.0}  # debye, no margin


def two_objectives(**extra) -> RunConfig:
    return RunConfig.model_validate({"target": [GAP, DIPOLE], "seeds": ["CCO"], **extra})


class ObjectiveTools(FakeTools):
    """Fake chemistry with a value per objective: the dipole is 6.5 minus the fake gap, so some molecules
    fail only the gap, some only the dipole, some both."""
    def predict(self, candidates, target, xyz_dir):
        return self.per_objective(super().predict(candidates, target, xyz_dir), target)

    def ml_predict(self, candidates, target, model):
        return self.per_objective(super().ml_predict(candidates, target, model), target)

    @staticmethod
    def per_objective(results, target):
        if target.name != "dipole_moment":
            return results
        return [r.model_copy(update={"value": None if r.value is None else 6.5 - r.value}) for r in results]


def round_state(tmp_path, n: int) -> dict:
    """Round 1 with n freshly generated molecules, as GENERATE leaves it."""
    blank = dict.fromkeys(("xtb", "xtb_raw", "xtb_extrapolated", "ml", "qm", "qm_method", "xyz_path", "error"))
    molecules = {f"m{i:03d}": {"id": f"m{i:03d}", "smiles": f"fake-{i:03d}", "parent": "CCO", "round": 1,
                               "status": "generated", "values": {}, **blank} for i in range(n)}
    return {"molecules": molecules, "round": 1, "round_plan": {"generator": "stoned_selfies"}, "run_dir": str(tmp_path),
            "model": None, "models": {}, "qm_batch": [], "round_stats": [], "dataset_size": 0}


def test_screen_needs_every_objective_at_its_best_level():
    """Each objective's best value (QM, else xTB, else ML) must lie in its window plus its margin."""
    config, gap, dip = two_objectives(), "homo_lumo_gap", "dipole_moment"
    values = {"both": {gap: {"xtb": 3.6}, dip: {"ml": 3.0}},  # gap inside its margin; dipole on its boundary
              "low-dipole": {gap: {"xtb": 3.2}, dip: {"xtb": 2.9}},
              "no-dipole": {gap: {"xtb": 3.2}},  # no value fails the objective
              "qm-rescues": {gap: {"xtb": 3.2}, dip: {"ml": 2.0, "qm": 3.4}},
              "qm-sinks": {gap: {"xtb": 3.2, "qm": 4.0}, dip: {"xtb": 4.0}}}
    molecules = {i: {"id": i, "status": "predicted", "values": v} for i, v in values.items()}
    molecules["old"] = {"id": "old", "status": "curated", "values": {gap: {"xtb": 9.9}}}  # not this round's
    out = screen_node({"molecules": molecules}, config, tools=None)["molecules"]
    assert {i: m["status"] for i, m in out.items()} == {
        "both": "screened_in", "low-dipole": "screened_out", "no-dipole": "screened_out",
        "qm-rescues": "screened_in", "qm-sinks": "screened_out", "old": "curated"}
    assert [failing_objectives(out[i], config) for i in ("low-dipole", "no-dipole", "qm-sinks")] == [[dip], [dip], [gap]]


def test_every_tool_step_fills_values_for_every_objective(tmp_path):
    """PREDICT, TRAIN and ML PREDICT give each objective its own values and model; SCREEN and close_round
    use all of them; the flat fields stay the first objective's (#92)."""
    config, tools, state = two_objectives(), Toolset.from_object(ObjectiveTools()), round_state(tmp_path, 300)
    for node in (predict_node, train_node, ml_predict_node, screen_node):
        state |= node(state, config, tools)
    gap, dip = "homo_lumo_gap", "dipole_moment"
    assert set(state["models"]) == {gap, dip} and state["model"] == state["models"][gap]
    assert state["models"][gap]["model_path"] != state["models"][dip]["model_path"]
    for m in state["molecules"].values():
        level, v = ("xtb" if m["xyz_path"] else "ml"), m["values"]
        assert v[dip][level] == pytest.approx(6.5 - v[gap][level]) and m[level] == v[gap][level]
    stats = close_round_node(state, config, tools)["round_stats"][-1]
    out = [failing_objectives(m, config) for m in state["molecules"].values() if m["status"] == "screened_out"]
    assert stats["screened_out_by"] == {o: sum(o in f for f in out) for o in (gap, dip)}
    assert {tuple(f) for f in out} == {(gap,), (dip,), (gap, dip)}  # every failure pattern occurs
    assert 0 < stats["screened_in"] < 300


def test_validate_gives_every_objective_xtb_and_qm(tmp_path):
    """VALIDATE: an ML-only molecule gets xTB for every objective first, then each batch molecule gets QM
    for every objective; values from earlier levels stay (#92)."""
    config, tools, state = two_objectives(), Toolset.from_object(ObjectiveTools()), round_state(tmp_path, 300)
    for node in (predict_node, train_node, ml_predict_node, screen_node):
        state |= node(state, config, tools)
    inside = [m for m in state["molecules"].values() if m["status"] == "screened_in"]
    ml_only = [m["id"] for m in inside if m["xyz_path"] is None][:3]
    state["qm_batch"] = ml_only + [m["id"] for m in inside if m["xyz_path"]][:3]
    state |= validate_node(state, config, tools)
    gap, dip = "homo_lumo_gap", "dipole_moment"
    assert len(ml_only) == 3 and len(state["qm_batch"]) == 6
    for i in state["qm_batch"]:
        m, v = state["molecules"][i], state["molecules"][i]["values"]
        assert m["status"] == "validated" and m["qm"] == v[gap]["qm"]
        assert v[dip]["xtb"] == pytest.approx(6.5 - v[gap]["xtb"])
        assert v[dip]["qm"] - v[dip]["xtb"] == pytest.approx(v[gap]["qm"] - v[gap]["xtb"])  # same fake QM shift
        assert ("ml" in v[gap] and "ml" in v[dip]) == (i in ml_only)  # earlier levels kept


def test_run_agent_refuses_several_objectives_until_ranking_exists(tmp_path):
    """Ranking parents and the QM batch across objectives is #93: until then such a run stops before it starts."""
    with pytest.raises(ValueError, match="#93"):
        run_agent(two_objectives(), tools=Toolset.from_object(ObjectiveTools()), runs_root=tmp_path, run_id="r")
    assert not (tmp_path / "r").exists()  # no empty run folder left behind


def test_one_objective_values_mirror_the_flat_fields(tmp_path):
    """With one objective, `values` holds exactly the flat xtb/ml/qm numbers under the objective's name, and
    `models` holds just `model` (#92); a full run with QM on, so all three levels are checked."""
    config = qm_config(max_rounds=2, max_qm_calls=10)
    state = run_agent(config, tools=Toolset.from_object(FakeToolsRealCurate()), runs_root=tmp_path, run_id="one")
    name = config.target.name
    assert state["models"] == {name: state["model"]}
    for m in state["molecules"].values():
        assert m["values"].get(name, {}) == {lv: m[lv] for lv in ("xtb", "ml", "qm") if m[lv] is not None}
    assert any(m["qm"] is not None for m in state["molecules"].values())  # QM ran
