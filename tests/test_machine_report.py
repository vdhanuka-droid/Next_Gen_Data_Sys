"""The exploratory machine-label report must never accept human labels or the human directory."""

import pytest

from pilot import audit, machine_report


def _write(path, source):
    audit.write_csv(path, [{"pair_id": "p", "label_source": source}], ["pair_id", "label_source"])


def test_refuses_non_machine_labels(tmp_path):
    _write(tmp_path / "x.csv", "human")
    with pytest.raises(SystemExit, match="machine labels only"):
        machine_report.load_machine_labels(tmp_path / "x.csv")
    _write(tmp_path / "y.csv", "llm:claude-opus-5-5")
    assert machine_report.load_machine_labels(tmp_path / "y.csv")[0]["pair_id"] == "p"


def test_refuses_human_annotation_directory(tmp_path):
    d = tmp_path / "annotations" / "audit" / "stage" / "main"
    d.mkdir(parents=True)
    _write(d / "z.csv", "llm:x")
    with pytest.raises(SystemExit, match="human annotation directory"):
        machine_report.load_machine_labels(d / "z.csv")
