import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from logpulse.agent1.storage import SCHEMA, BatchWriter
from logpulse.agent2 import detectors, pipeline
from logpulse.agent2.windows import open_logs

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2024, 1, 1, tzinfo=timezone.utc)
SPIKE_WINDOW, SLOW_VM = 55, "vm-55"


def settings():
    value = pipeline.load_settings(ROOT)
    value["datasets"] = {}
    value["timing_min_support"] = 5
    return value


def write_logs(root):
    """60 five-minute windows: one VM each, then an error burst and a slow VM late on."""
    writer = BatchWriter(root / "data/processed/demo/logs.parquet")
    line = 0

    def add(when, severity, template_id, message, instance=None):
        nonlocal line
        line += 1
        row = dict.fromkeys(SCHEMA.names)
        row.update(timestamp=when, severity=severity, service="compute", message=message,
                   raw_message=message, source_file="app.log", source_line=line,
                   template_id=template_id, template=message, instance_id=instance,
                   parse_status="parsed")
        writer.add(row)

    for window in range(60):
        base = START + timedelta(minutes=5 * window)
        vm = f"vm-{window}"
        add(base, "INFO", "T1", "creating", vm)
        add(base + timedelta(seconds=60 if vm == SLOW_VM else 10), "INFO", "T2", "started", vm)
        for i in range(5):
            add(base + timedelta(seconds=70 + i), "INFO", "T3", "heartbeat")
        if window == SPIKE_WINDOW:
            for i in range(30):
                add(base + timedelta(seconds=100 + i), "ERROR", "T9", "disk read timed out")
    writer.close()


@pytest.fixture
def project(tmp_path):
    write_logs(tmp_path)
    return tmp_path


def anomalies(root):
    return pq.read_table(root / "data/processed/demo/anomalies.parquet").to_pylist()


def test_end_to_end(project):
    summary = pipeline.run("demo", root=project, settings=settings())
    found = anomalies(project)
    spike = START + timedelta(minutes=5 * SPIKE_WINDOW)
    by_type = {}
    for item in found:
        by_type.setdefault(item["detector_type"], []).append(item)

    assert [a["window_start"] for a in by_type["zscore"]] == [spike]
    assert by_type["zscore"][0]["observed_value"] > by_type["zscore"][0]["baseline_value"]
    assert [a["window_start"] for a in by_type["rare_template"]] == [spike]
    assert by_type["rare_template"][0]["template_ids"] == ["T9"]
    assert [a["entity_id"] for a in by_type["timing"]] == [SLOW_VM]
    assert by_type["timing"][0]["observed_value"] == 60
    assert summary["signals"] == {"zscore": 1, "rare_template": 1, "timing": 1}

    metrics = pq.read_table(project / "data/processed/demo/metrics.parquet").to_pylist()
    five = [m for m in metrics if m["window_end"] - m["window_start"] == timedelta(minutes=5)]
    assert sum(m["log_count"] for m in five) == 60 * 7 + 30
    assert sum(m["timeout_count"] for m in five) == 30


def test_every_signal_has_traceable_evidence(project):
    pipeline.run("demo", root=project, settings=settings())
    con = open_logs(project / "data/processed/demo/logs.parquet")
    for item in anomalies(project):
        assert 0 < len(item["evidence_refs"]) <= 5
        for ref, snippet in zip(item["evidence_refs"], item["evidence_snippets"], strict=True):
            source_file, line = ref.rsplit(":", 1)
            assert con.execute("SELECT raw_message FROM logs WHERE source_file = ? AND "
                               "source_line = ?", [source_file, int(line)]).fetchone() == (snippet,)
    con.close()


def test_rerun_gives_the_same_ids(project):
    pipeline.run("demo", root=project, settings=settings())
    first = [a["anomaly_id"] for a in anomalies(project)]
    pipeline.run("demo", root=project, settings=settings())
    assert [a["anomaly_id"] for a in anomalies(project)] == first
    assert len(set(first)) == len(first)


def test_zscore_uses_only_past_windows():
    def rows(values):
        return [{"service": "s", "window_start": i, "window_end": i + 1, "log_count": v,
                 "error_count": 0, "warn_count": 0, "p95_latency_ms": None}
                for i, v in enumerate(values)]

    early = detectors.zscore(rows([10] * 20), settings())
    later = detectors.zscore(rows([10] * 20 + [500]), settings())
    assert [c["score"] for c in early] == [c["score"] for c in later[:20]]
    assert later[-1]["score"] > 100


def test_missing_input_stops_cleanly(tmp_path):
    with pytest.raises(pipeline.Agent2Error, match="run Agent 1 first"):
        pipeline.run("demo", root=tmp_path, settings=settings())


def test_evaluation_metrics():
    spec = importlib.util.spec_from_file_location("ev", ROOT / "scripts/evaluate_anomalies.py")
    ev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ev)
    assert ev.average_precision([3, 2, 1], [1, 0, 1]) == pytest.approx((1 + 2 / 3) / 2)
    assert ev.average_precision([1, 1], [1, 0]) == 0.5
    assert ev.prf({1, 2}, {2, 3}, {1, 2, 3, 4})["f1"] == 0.5
    minute = timedelta(minutes=1)
    runs = ev.episodes([START, START + minute, START + 60 * minute])
    assert len(runs) == 2
    result = ev.episode_results({START}, runs, 5)
    assert result["episode_recall"] == 0.5 and result["median_delay_min"] == 5
