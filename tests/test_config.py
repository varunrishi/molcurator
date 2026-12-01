"""load_config: seeds inline or from a CSV (seeds_file); targets as one or several objectives."""
from pathlib import Path

import pytest
import yaml

from molcurator.config import RunConfig, load_config

ROOT = Path(__file__).parents[1]
GAP = {"name": "homo_lumo_gap", "min": 4.0, "max": 4.5}
DIPOLE = {"name": "dipole_moment", "min": 3.0}


def write_config(tmp_path: Path, seeds_lines: str) -> Path:
    path = tmp_path / "run.yaml"
    path.write_text(f"target:\n  name: homo_lumo_gap\n  min: 3.0\n  max: 3.5\n{seeds_lines}")
    return path


def test_seeds_file_is_read_relative_to_the_config(tmp_path):
    (tmp_path / "seeds").mkdir()
    (tmp_path / "seeds" / "s.csv").write_text("smiles,mol_id\nC1=CC=CC=C1,a\n\nOCC,b\n,c\n")
    config = load_config(write_config(tmp_path, "seeds_file: seeds/s.csv\n"))
    assert config.seeds == ["c1ccccc1", "CCO"]  # canonicalised, in file order; blank rows skipped


def test_seeds_and_seeds_file_together_is_an_error(tmp_path):
    (tmp_path / "s.csv").write_text("smiles\nCCO\n")
    with pytest.raises(ValueError, match="not both"):
        load_config(write_config(tmp_path, "seeds: [CCO]\nseeds_file: s.csv\n"))


def test_seeds_file_needs_a_smiles_column(tmp_path):
    (tmp_path / "s.csv").write_text("smi\nCCO\n")
    with pytest.raises(ValueError, match="no 'smiles' column"):
        load_config(write_config(tmp_path, "seeds_file: s.csv\n"))


def test_an_empty_seeds_file_is_rejected(tmp_path):
    (tmp_path / "s.csv").write_text("smiles\n")
    with pytest.raises(ValueError, match="seeds"):
        load_config(write_config(tmp_path, "seeds_file: s.csv\n"))


def test_homo_lumo_preset_uses_the_qm9_seeds():
    config = load_config(ROOT / "configs" / "homo_lumo.yaml")
    assert len(config.seeds) == 10  # data/seeds/homo_lumo.csv


def run_config(target, **extra) -> RunConfig:
    return RunConfig.model_validate({"target": target, "seeds": ["CCO"], **extra})


def test_one_objective_is_a_mapping_or_a_one_item_list():
    assert run_config(GAP) == run_config([GAP])
    assert run_config(GAP).target.name == "homo_lumo_gap"


def test_two_objectives_keep_their_weights_and_margins():
    config = run_config([GAP | {"margin": 0.5}, DIPOLE | {"weight": 2}])
    gap, dipole = config.objectives
    assert (gap.weight, gap.margin, dipole.weight, dipole.margin) == (1.0, 0.5, 2.0, None)
    assert dipole.units == "debye"  # left out: the property's own unit
    with pytest.raises(ValueError, match="homo_lumo_gap, dipole_moment"):
        config.target  # SCREEN and ranking need #92/#93 first


@pytest.mark.parametrize("target, error", [
    ([GAP, {"name": "dipole", "min": 3.0}], "Did you mean 'dipole_moment'"),  # checked on the second one too
    ([GAP, DIPOLE | {"units": "eV"}], "in debye"),
    ([], "at least 1 item"),
    ([GAP, "dipole_moment"], "objectives.1"),  # each entry is a mapping
    ([GAP, GAP | {"min": 3.0}], "only once"),
])
def test_bad_objectives_are_refused_at_load(target, error):
    with pytest.raises(ValueError, match=error):
        run_config(target)


def test_one_shared_margin_is_refused_for_several_objectives():
    with pytest.raises(ValueError, match="its own margin"):
        run_config([GAP, DIPOLE], screening={"margin": 0.5})


@pytest.mark.parametrize("name", ["homo_lumo", "tadf"])
def test_shipped_configs_load_unedited(name):
    assert len(load_config(ROOT / "configs" / f"{name}.yaml").objectives) == 1


def saved_and_reloaded(config: RunConfig) -> dict:
    return yaml.safe_load(yaml.safe_dump(config.model_dump(mode="json")))  # as runner.py writes config.yaml


def test_a_saved_config_keeps_the_target_mapping_and_reloads_equal():
    one = run_config(GAP)
    data = saved_and_reloaded(one)
    assert data["target"] == GAP | {"units": "eV"} and "objectives" not in data
    assert RunConfig.model_validate(data) == one
    two = run_config([GAP | {"margin": 0.5}, DIPOLE | {"weight": 2}])
    assert RunConfig.model_validate(saved_and_reloaded(two)) == two
