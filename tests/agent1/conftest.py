import pytest

LINES = [
    "2024-01-01 10:00:00 INFO api GET /users/1 took 5",
    "2024-01-01 10:00:01 WARN api GET /users/2 took 900",
    "2024-01-01 10:00:02 ERROR db connection refused req=abc",
]


def make_config(**changes):
    config = {
        "config_version": 1, "source_format": "synthetic", "input_type": "text",
        "patterns": [r"(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (?P<level>[A-Z]+) (?P<svc>\w+) (?P<msg>.*)"],
        "extractors": [{"from": "msg", "regex": r"req=(?P<rid>\w+)"}],
        "fields": {"timestamp": "ts", "severity": "level", "service": "svc",
                   "message": "msg", "request_id": "rid"},
        "timestamp": {"format": "%Y-%m-%d %H:%M:%S", "timezone": "UTC"},
        "severity_map": {"WARN": "WARNING"},
    }
    config.update(changes)
    return config


@pytest.fixture
def log_dir(tmp_path):
    folder = tmp_path / "raw"
    folder.mkdir()
    (folder / "app.log").write_text("\n".join(LINES * 40) + "\n", encoding="utf-8")
    return folder
