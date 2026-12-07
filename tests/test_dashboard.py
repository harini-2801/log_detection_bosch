"""The dashboard must report exactly what Agent 1 wrote, and every view must render."""

import json

import pytest
from test_pipeline import CONFIG, LINES

import queries
from logpulse.agent1 import pipeline
from logpulse.agent1.adaptation import MockProvider
from logpulse.agent1.storage import SCHEMA
from logpulse.agent2 import pipeline as agent2


@pytest.fixture(scope="module")
def root(tmp_path_factory):
    folder = tmp_path_factory.mktemp("dash")
    raw = folder / "raw"
    raw.mkdir()
    (raw / "app.log").write_text("\n".join(LINES * 100 + ["broken line"]) + "\n")
    pipeline.run(raw, "demo", root=folder, provider=MockProvider(CONFIG))
    return folder


def test_values_match_the_run(root):
    assert queries.available(root) == ["demo"]
    ds = queries.Dataset(root, "demo")
    assert ds.report("run_summary")["records"]["rejected"] == 1
    assert {r["label"]: r["records"] for r in ds.counts("severity")} == {
        "INFO": 100, "WARNING": 100, "ERROR": 100}
    assert ds.counts("component") == [{"label": queries.NONE, "records": 300}]
    assert ds.template_totals()["templates"] == 2
    assert sum(t["records"] for t in ds.templates()) == 300
    assert ds.feature_flags()["is_error"] == 100
    assert sum(b["records"] for b in ds.message_lengths()) == 300
    assert ds.rejected()[0]["raw"] == "broken line"
    assert ds.config()[0]["source_format"] == "synthetic"
    assert queries.FIELDS == SCHEMA.names


def test_search_filters_and_paging(root):
    ds = queries.Dataset(root, "demo")
    total, rows = ds.search(filters={"severity": ["ERROR"], "service": ["db"]}, size=25)
    assert (total, len(rows)) == (100, 25)
    assert ds.search("connection", page=4, size=25)[1][0]["source_line"] > rows[0]["source_line"]
    assert ds.search("' OR 1=1 --")[0] == 0
    with pytest.raises(ValueError):
        ds.counts("message; DROP TABLE logs")


def test_every_view_renders(root, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setenv("LOGPULSE_ROOT", str(root))
    views = ["Command Center", "Anomaly Timeline", "Incidents", "VM Timing",
             "Detector Scorecard", "Overview", "Ingestion", "Parser & Guardrails", "Normalisation", "Templates",
             "Record Features", "Log Explorer", "Quality & Outputs"]
    for view in views:
        app = testing.AppTest.from_file(str(pipeline.ROOT / "dashboard" / "app.py"),
                                        default_timeout=60)
        app.query_params["view"] = view
        app.run()
        assert not app.exception, (view, [e.value for e in app.exception])


def test_anomaly_views_show_what_agent2_wrote(root, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    settings = {**agent2.load_settings(), "datasets": {}, "min_history_windows": 1,
                "rare_warmup_windows": 0, "metrics_window_minutes": [1, 5],
                "window_minutes": 1, "emit": ["zscore", "rare_template", "severity_rule"]}
    (root / "configs").mkdir(exist_ok=True)
    (root / "configs/agent2.json").write_text(json.dumps(settings))
    summary = agent2.run("demo", root=root, settings=settings)
    ds = queries.Dataset(root, "demo")
    totals = ds.anomaly_totals()
    assert totals["signals"] == sum(summary["signals"].values()) > 0
    assert totals["incidents"] == summary["incidents"]
    first = ds.incidents()[0]
    assert ds.incident_signals(first["anomaly_ids"])[0]["evidence_snippets"]
    service = ds.metric_services()[0]
    assert ds.timeline(service)["metrics"]
    assert ds.timeline(service, ds.signal_days(service)[0]["day"])["marks"]

    monkeypatch.setenv("LOGPULSE_ROOT", str(root))
    for view in ("Command Center", "Anomaly Timeline", "Incidents", "VM Timing"):
        app = testing.AppTest.from_file(str(pipeline.ROOT / "dashboard" / "app.py"),
                                        default_timeout=60)
        app.query_params["view"] = view
        app.run()
        assert not app.exception, (view, [e.value for e in app.exception])
