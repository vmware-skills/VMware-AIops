"""Capability runs must not rewrite tracked baseline scores."""
from pathlib import Path
from ..capability._scoring import score_output_path


def test_default_measurements_go_to_run_temporary_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("VMWARE_CAPABILITY_OUTPUT", raising=False)
    assert score_output_path(tmp_path) == tmp_path / "scores.json"
    assert score_output_path(tmp_path) != Path(__file__).parents[1] / "capability" / "_scores.json"


def test_explicit_measurement_output_is_respected(tmp_path, monkeypatch):
    output = tmp_path / "run-scores.json"
    monkeypatch.setenv("VMWARE_CAPABILITY_OUTPUT", str(output))
    assert score_output_path(tmp_path / "unused") == output
