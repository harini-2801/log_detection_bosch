"""Ground-truth labels must not reach reports, diagnostics or an AI provider."""

import pytest

from logpulse.agent1 import pipeline
from logpulse.agent1.adaptation import MockProvider

LABEL = "SECRETLABEL"
CONFIG = {
    "config_version": 1, "source_format": "labelled", "input_type": "text",
    "patterns": [r"(?P<label>\S+) (?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (?P<msg>.*)"],
    "fields": {"timestamp": "ts", "message": "msg"},
    "timestamp": {"format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC"},
    "withhold": ["label"],
}
MASK = r"^(\S+)"


class Recorder(MockProvider):
    def propose(self, profile):
        self.seen = profile
        return super().propose(profile)


@pytest.fixture
def raw(tmp_path):
    folder = tmp_path / "raw"
    folder.mkdir()
    lines = [f"{LABEL} 2024-01-01 10:00:00 disk failed"] * 200 + [f"{LABEL} broken"]
    (folder / "x.log").write_text("\n".join(lines) + "\n")
    return folder


def written_text(root):
    files = [*(root / "reports").rglob("*"), *(root / "data" / "interim").rglob("*")]
    return "".join(f.read_text(encoding="utf-8") for f in files if f.is_file())


def test_mask_hides_label_from_provider_and_files(tmp_path, raw):
    provider = Recorder(CONFIG)
    pipeline.run(raw, "demo", root=tmp_path, provider=provider, mask=MASK)
    assert provider.seen["samples"] and LABEL not in str(provider.seen)
    assert "<WITHHELD>" in provider.seen["samples"][0]
    assert LABEL not in written_text(tmp_path)


def test_existing_config_redacts_without_a_mask(tmp_path, raw):
    pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(CONFIG), mask=MASK)
    pipeline.inspect(raw, "demo", root=tmp_path)
    assert LABEL not in written_text(tmp_path)
    pipeline.run(raw, "demo", root=tmp_path)
    assert LABEL not in written_text(tmp_path)
    # The unparseable line is still traceable, by position only.
    rejected = (tmp_path / "data/interim/demo/rejected.jsonl").read_text()
    assert '"source_line": 201' in rejected and '"raw": null' in rejected


def test_proposal_that_keeps_masked_text_is_rejected(tmp_path, raw):
    leaky = {k: v for k, v in CONFIG.items() if k != "withhold"}
    with pytest.raises(pipeline.PipelineError, match="masked text is not withheld"):
        pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(leaky), mask=MASK)
    assert not (tmp_path / "data/processed/demo/logs.parquet").exists()
    assert LABEL not in written_text(tmp_path)


def test_every_pattern_must_locate_a_withheld_field(tmp_path, raw):
    partial = {**CONFIG, "patterns": CONFIG["patterns"] + [r"(?P<ts>\S+) (?P<msg>.*)"]}
    with pytest.raises(pipeline.PipelineError, match="every pattern needs a group"):
        pipeline.run(raw, "demo", root=tmp_path, provider=MockProvider(partial), mask=MASK)
