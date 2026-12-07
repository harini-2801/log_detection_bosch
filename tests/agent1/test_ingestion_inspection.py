import json

import pytest

from logpulse.agent1.ingestion import list_files, read_records
from logpulse.agent1.inspection import inspect_dataset


def test_every_supported_format(tmp_path):
    (tmp_path / "a.log").write_bytes(b"one\r\ntwo\xff\n")
    (tmp_path / "b.txt").write_text("three\n")
    (tmp_path / "c.csv").write_bytes(b'ts,msg\n1,"multi\nline"\n2\n')
    (tmp_path / "d.json").write_text(json.dumps([{"m": 1}, 5]))
    (tmp_path / "e.jsonl").write_text('{"m": 2}\nnot json\n')
    records = {(r.source_file, r.source_line): r for r in read_records(tmp_path)}
    assert records["a.log", 1].text == "one"
    assert records["a.log", 2].encoding_issue
    assert records["b.txt", 1].text == "three"
    assert records["c.csv", 3].data == {"ts": "1", "msg": "multi\nline"}
    assert records["c.csv", 4].error
    assert records["d.json", 1].data == {"m": 1} and records["d.json", 2].error
    assert records["e.jsonl", 1].data == {"m": 2} and records["e.jsonl", 2].error


def test_label_and_readme_files_are_not_ingested(tmp_path):
    for name in ("x.log", "anomaly_labels.txt", "README.md"):
        (tmp_path / name).write_text("x\n")
    used, skipped = list_files(tmp_path)
    assert [f.name for f in used] == ["x.log"]
    assert sorted(f.name for f in skipped) == ["README.md", "anomaly_labels.txt"]


def test_unsupported_input(tmp_path):
    (tmp_path / "x.bin").write_text("x")
    with pytest.raises(ValueError):
        list_files(tmp_path / "x.bin")


def test_profile_and_disjoint_samples(log_dir):
    profile, design, holdout = inspect_dataset(log_dir, sample_size=50)
    assert profile["total_records"] == 120
    assert profile["candidate_match_rates"]["timestamp_iso"] == 1.0
    assert len(design) == len(holdout) == 25
    assert not {r.source_line for r in design} & {r.source_line for r in holdout}
