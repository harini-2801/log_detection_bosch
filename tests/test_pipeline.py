import json
from types import SimpleNamespace

import duckdb
import jsonschema
import pytest

from logpulse.agent1 import pipeline
from logpulse.agent1.adaptation import (AdaptationError, GroqProvider, MockProvider,
                                        get_provider)
from logpulse.agent1.inspection import sha256
from logpulse.agent1.storage import SCHEMA, connect
from logpulse.agent1.templates import Templates

LINES = ["2024-01-01 10:00:00 INFO api user 1 logged in",
         "2024-01-01 10:00:01 WARN api user 2 logged in",
         "2024-01-01 10:00:02 ERROR db connection refused req=abc"]
CONFIG = {
    "config_version": 1, "source_format": "synthetic", "input_type": "text",
    "patterns": [r"(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (?P<level>[A-Z]+) (?P<svc>\w+) (?P<msg>.*)"],
    "extractors": [{"from": "msg", "regex": r"req=(?P<rid>\w+)"}],
    "fields": {"timestamp": "ts", "severity": "level", "service": "svc",
               "message": "msg", "request_id": "rid"},
    "timestamp": {"format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC"},
    "severity_map": {"WARN": "WARNING"},
}


@pytest.fixture
def raw(tmp_path):
    folder = tmp_path / "raw"
    folder.mkdir()
    (folder / "app.log").write_text("\n".join(LINES * 100 + ["broken line"]) + "\n")
    return folder


def query(path, sql):
    con = connect()
    rows = con.execute(sql.format(f"read_parquet('{path}')")).fetchall()
    con.close()
    return rows


def test_end_to_end(tmp_path, raw):
    before = sha256(raw / "app.log")
    summary = pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(CONFIG))
    assert summary["records"] == {"total": 301, "parsed": 300, "partial": 0,
                                  "rejected": 1, "empty": 0}
    assert sha256(raw / "app.log") == before

    rejected = (tmp_path / "data/interim/demo/rejected.jsonl").read_text().splitlines()
    assert json.loads(rejected[0])["raw"] == "broken line"

    logs = tmp_path / "data/processed/demo/logs.parquet"
    features = tmp_path / "data/features/demo/features.parquet"
    assert query(logs, "SELECT count(*), count(DISTINCT template_id) FROM {}") == [(300, 2)]
    assert query(logs, "SELECT DISTINCT template FROM {} ORDER BY 1") == [
        ("connection refused req=abc",), ("user <NUM> logged in",)]
    assert query(features, "SELECT sum(is_error::int), sum(is_warning::int), "
                           "sum(has_request_id::int), count(*) FROM {}") == [(100, 100, 100, 300)]

    con = duckdb.connect(str(tmp_path / "data/logpulse.duckdb"), read_only=True)
    assert con.execute("SELECT count(*) FROM demo.logs JOIN demo.features "
                       "USING (source_file, source_line)").fetchone() == (300,)
    con.close()
    assert (tmp_path / "artifacts/drain3/demo/state.bin").stat().st_size > 0


def test_output_matches_canonical_schema(tmp_path, raw):
    pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(CONFIG))
    schema = json.loads((pipeline.ROOT / "configs/schemas/canonical_log_schema.json").read_text())
    assert SCHEMA.names == schema["required"] == list(schema["properties"])
    con = connect()
    cursor = con.execute(f"SELECT * REPLACE (strftime(timestamp, '%Y-%m-%dT%H:%M:%SZ') AS timestamp) "
                         f"FROM read_parquet('{tmp_path}/data/processed/demo/logs.parquet')")
    names = [c[0] for c in cursor.description]
    for row in cursor.fetchall():
        jsonschema.validate(dict(zip(names, row)), schema)
    con.close()


def test_approved_config_is_reused_without_a_provider(tmp_path, raw):
    pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(CONFIG))
    summary = pipeline.run(raw, "demo", root=tmp_path)
    assert summary["config"] == "approved file demo.json"
    assert summary["templates"] == 2  # state is rebuilt, not accumulated


def test_datasets_do_not_share_templates(tmp_path, raw):
    pipeline.run(raw, "one", root=tmp_path, provider=MockProvider(CONFIG))
    other = tmp_path / "other"
    other.mkdir()
    (other / "x.log").write_text("2024-01-01 10:00:00 INFO job disk almost full req=z1\n" * 50)
    summary = pipeline.run(other, "two", root=tmp_path, provider=MockProvider(CONFIG))
    assert summary["templates"] == 1
    assert (tmp_path / "artifacts/drain3/one/state.bin").exists()


def test_without_a_provider_nothing_is_pretended(tmp_path, raw, monkeypatch):
    monkeypatch.delenv("LOGPULSE_LLM_PROVIDER", raising=False)
    assert get_provider() is None
    with pytest.raises(pipeline.PipelineError, match="unavailable"):
        pipeline.run(raw, "demo", root=tmp_path)


@pytest.mark.parametrize("patterns", [["(?P<ts>x) (?P<level>y) (?P<svc>z) (?P<msg>.*)"],
                                      [r"(?P<ts>(\d+)+)(?P<level>)(?P<svc>)(?P<msg>)"]])
def test_bad_proposal_cannot_reach_parsing(tmp_path, raw, patterns):
    with pytest.raises(pipeline.PipelineError, match="REJECTED"):
        pipeline.run(raw, "demo", root=tmp_path,
                     provider=MockProvider({**CONFIG, "patterns": patterns}))
    assert not (tmp_path / "data/processed/demo/logs.parquet").exists()
    assert not (tmp_path / "configs/parsers/approved/demo.json").exists()


def test_needs_review_then_human_approval(tmp_path, raw):
    (raw / "app.log").write_text("\n".join(LINES * 100 + ["broken"] * 30) + "\n")
    with pytest.raises(pipeline.PipelineError, match="NEEDS_REVIEW"):
        pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(CONFIG))
    proposed = tmp_path / "data/interim/demo/proposed_config.json"
    assert pipeline.approve(raw, "demo", proposed, root=tmp_path)["status"] == "NEEDS_REVIEW"
    # Approval does not override the full-dataset gate: about 9% fail here.
    with pytest.raises(pipeline.PipelineError, match="full dataset"):
        pipeline.run(raw, "demo", root=tmp_path)
    summary = pipeline.run(raw, "demo", root=tmp_path, thresholds={"approve": 0.85})
    assert summary["records"]["rejected"] == 30


def test_provider_reply_handling():
    def client(finish_reason, text):
        choice = SimpleNamespace(finish_reason=finish_reason,
                                 message=SimpleNamespace(content=text))
        response = SimpleNamespace(choices=[choice])
        completions = SimpleNamespace(create=lambda **kwargs: response)
        return SimpleNamespace(chat=SimpleNamespace(completions=completions))

    profile = dict.fromkeys(
        ["files", "candidate_match_rates", "structured_keys", "common_shapes", "samples"], [])
    reply = '```json\n{"config": {"a": 1}, "explanation": "x"}\n```'
    assert GroqProvider(client=client("stop", reply)).propose(profile).config == {"a": 1}
    for bad in (client("stop", "import os"), client("length", ""),
                client("stop", '{"config": "rm -rf"}')):
        with pytest.raises(AdaptationError):
            GroqProvider(client=bad).propose(profile)


def test_drain3_templates():
    templates = Templates()
    first, second = templates.add("session 10 opened"), templates.add("session 11 opened")
    assert first == second and templates.final()[first] == "session <NUM> opened"
    assert templates.add("   ") is None
