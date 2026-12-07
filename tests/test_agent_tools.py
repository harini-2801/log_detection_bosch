"""Unit tests for src/agents/tools.py on a tiny hand-made dataset with known answers."""

import json
from datetime import datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.agents.tools import MAX_ROWS, MAX_TEXT, LogTools
from src.schemas.contracts import NormalizedLogRecord, WindowMetric

T0 = datetime(2017, 5, 14, 10, 0, 0)


def log(seconds, service, level, message, tag="normal", template_id="T1", latency=None):
    return NormalizedLogRecord(
        timestamp=T0 + timedelta(seconds=seconds), service=service, level=level,
        event_tag=tag, template_id=template_id, template=message, message=message,
        latency_ms=latency, raw_line=f"{service} {level} {message}").model_dump()


def window(minute, service, logs, errors, p95, size=1):
    start = T0 + timedelta(minutes=minute)
    return WindowMetric(
        window_start=start, window_end=start + timedelta(minutes=size), service=service,
        log_count=logs, error_count=errors, warn_count=0, restart_count=0, slow_count=0,
        timeout_count=0, error_rate=errors / logs, p50_latency_ms=p95,
        p95_latency_ms=p95).model_dump()


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    folder = tmp_path_factory.mktemp("data")
    logs = [
        log(1, "nova-api", "INFO", "GET /servers 200", latency=100.0),
        log(2, "nova-api", "INFO", "GET /servers 200", latency=300.0),
        log(61, "nova-api", "ERROR", "RPC timed out", tag="error", template_id="T2"),
        log(62, "nova-compute", "WARNING", "100% disk_used", tag="warn", template_id="T3"),
        log(400, "nova-compute", "INFO", "x" * 1000, template_id="T4"),
    ]
    metrics = [
        window(0, "nova-api", 2, 0, 300.0),
        window(1, "nova-api", 1, 1, 900.0),
        window(1, "nova-compute", 1, 0, None),
        window(0, "nova-api", 3, 1, 900.0, size=5),
    ]
    pq.write_table(pa.Table.from_pylist(logs), folder / "logs.parquet")
    pq.write_table(pa.Table.from_pylist(metrics), folder / "metrics.parquet")
    instance = LogTools(folder)
    yield instance
    instance.close()


def test_overview_counts(tools):
    result = tools.get_dataset_overview()
    assert result["total_lines"] == 5
    assert result["null_timestamps"] == 0
    assert result["unique_templates"] == 4
    assert result["lines_with_latency"] == 2
    assert result["levels"] == {"INFO": 3, "ERROR": 1, "WARNING": 1}
    assert result["services"][0] == {"service": "nova-api", "log_count": 3, "error_count": 1}
    assert result["first_timestamp"] == "2017-05-14 10:00:01"


def test_metrics_summary_does_not_mix_window_sizes(tools):
    one = tools.get_service_metrics("nova-api")
    five = tools.get_service_metrics("nova-api", window_minutes=5)
    assert one["summary"]["window_count"] == 2
    assert one["summary"]["log_count"] == five["summary"]["log_count"] == 3
    assert one["summary"]["error_rate"] == pytest.approx(0.3333)
    assert one["summary"]["worst_window_p95_latency_ms"] == 900.0


def test_metrics_time_range(tools):
    result = tools.get_service_metrics("nova-api", start="2017-05-14 10:01:00")
    assert [w["window_start"] for w in result["windows"]] == ["2017-05-14 10:01:00"]
    assert result["truncated"] is False


def test_metrics_truncation_keeps_worst_window(tools):
    result = tools.get_service_metrics("nova-api", limit=1)
    assert result["truncated"] is True
    assert result["windows"][0]["error_count"] == 1
    assert result["summary"]["window_count"] == 2


def test_metrics_empty_range(tools):
    result = tools.get_service_metrics("nova-api", start="2030-01-01")
    assert result["summary"]["log_count"] == 0
    assert result["summary"]["error_rate"] is None
    assert result["windows"] == []


def test_top_templates(tools):
    result = tools.get_top_templates("nova-api")
    assert result["matching_lines"] == 3
    assert [(t["template_id"], t["count"]) for t in result["templates"]] == [("T1", 2), ("T2", 1)]
    assert result["templates"][0]["share"] == pytest.approx(0.6667)
    errors = tools.get_top_templates(level="error")
    assert [t["template_id"] for t in errors["templates"]] == ["T2"]


def test_search_filters_and_order(tools):
    result = tools.search_logs(service="nova-api", keyword="get /SERVERS")
    assert result["total_matches"] == 2
    assert result["records"][0]["timestamp"] < result["records"][1]["timestamp"]
    ranged = tools.search_logs(start="2017-05-14 10:01:01", end="2017-05-14 10:01:02")
    assert [r["level"] for r in ranged["records"]] == ["ERROR"]  # end is exclusive


def test_search_keyword_is_literal_not_a_pattern(tools):
    assert tools.search_logs(keyword="100% disk_used")["total_matches"] == 1
    assert tools.search_logs(keyword="%")["total_matches"] == 1
    assert tools.search_logs(keyword="' OR 1=1 --")["total_matches"] == 0


def test_search_output_is_bounded(tools):
    result = tools.search_logs(limit=1)
    assert (result["returned"], result["total_matches"], result["truncated"]) == (1, 5, True)
    assert tools.search_logs(limit=10**9)["returned"] <= MAX_ROWS
    long_line = tools.search_logs(keyword="xxxx")["records"][0]["raw_line"]
    assert len(long_line) < MAX_TEXT + 20


@pytest.mark.parametrize("call", [
    lambda t: t.get_service_metrics("nova-nope"),
    lambda t: t.get_service_metrics("nova-api", start="yesterday"),
    lambda t: t.get_service_metrics("nova-api", window_minutes=7),
    lambda t: t.get_top_templates("nova-nope"),
    lambda t: t.search_logs(service="nova-nope"),
    lambda t: t.search_logs(end="2017-05-14T10:00:00+05:30"),
])
def test_bad_input_returns_error(tools, call):
    assert "error" in call(tools)


def test_every_result_is_json_serialisable(tools):
    for result in (tools.get_dataset_overview(), tools.get_service_metrics("nova-api"),
                   tools.get_top_templates(), tools.search_logs()):
        json.dumps(result)


def test_missing_data_is_reported(tmp_path):
    with pytest.raises(FileNotFoundError):
        LogTools(tmp_path)
