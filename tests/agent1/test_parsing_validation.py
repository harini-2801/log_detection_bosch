import pytest
from conftest import LINES, make_config

from logpulse.agent1.ingestion import RawRecord
from logpulse.agent1.normalization import Normalizer
from logpulse.agent1.parsing import Parser
from logpulse.agent1.validation import check_config, validate_config


def records(lines):
    return [RawRecord("app.log", i, text) for i, text in enumerate(lines, 1)]


def run(config, text):
    extraction, reason = Parser(config).parse(RawRecord("app.log", 1, text))
    if reason:
        return None, reason
    return Normalizer(config).normalize(extraction, "app.log", 1)


def test_generic_parsing_and_optional_fields():
    config = make_config()
    record, _ = run(config, LINES[2])
    assert (record["service"], record["severity"], record["request_id"]) == ("db", "ERROR", "abc")
    assert record["raw_message"] == LINES[2] and record["instance_id"] is None
    record, _ = run(config, LINES[1])
    assert record["severity"] == "WARNING" and record["request_id"] is None
    assert record["parse_status"] == "parsed" and '"WARN"' in record["attributes"]


def test_structured_records_need_no_regex():
    config = {"config_version": 1, "source_format": "j", "input_type": "jsonl",
              "fields": {"timestamp": "time", "message": "body.text", "latency": "ms"},
              "timestamp": {"format": "iso8601", "timezone": "UTC"}, "latency_unit": "ms"}
    assert check_config(config) == []
    raw = RawRecord("a.jsonl", 1, "{}", data={"time": "2024-01-01T10:00:00+05:30",
                                              "body": {"text": "hi"}, "ms": 7, "host": "h1"})
    record, _ = Normalizer(config).normalize(Parser(config).parse(raw)[0], "a.jsonl", 1)
    assert record["timestamp"].isoformat() == "2024-01-01T04:30:00+00:00"
    assert (record["message"], record["latency_ms"]) == ("hi", 7.0)
    assert "h1" in record["attributes"]


def test_local_time_is_converted_to_utc_across_daylight_saving():
    config = make_config(timestamp={"format": "%Y-%m-%d %H:%M:%S",
                                    "timezone": "America/Los_Angeles"})
    normalizer = Normalizer(config)
    assert normalizer.timestamp("2005-06-03 15:00:00")[0].hour == 22
    assert normalizer.timestamp("2005-12-20 15:00:00")[0].hour == 23
    # 01:20 happened twice on 2005-10-30; the epoch hint says which one.
    repeated = "2005-10-30 01:20:02"
    stamp, ambiguous = normalizer.timestamp(repeated, "1130664002")
    assert (stamp.hour, ambiguous) == (9, False)
    stamp, ambiguous = normalizer.timestamp(repeated)
    assert (stamp.hour, ambiguous) == (8, True)


def test_bad_or_missing_timestamp_is_rejected_not_invented():
    record, reason = run(make_config(), "2024-13-45 10:00:00 INFO api x")
    assert record is None and reason.startswith("invalid timestamp")
    config = make_config(patterns=[r"(?P<ts>\d{4}-\d\d-\d\d)?(?P<msg>.*)"], extractors=[],
                         fields={"timestamp": "ts", "message": "msg"})
    assert run(config, "no date here") == (None, "missing timestamp")


def test_withheld_field_never_reaches_output():
    config = make_config(patterns=[r"(?P<label>\S+) (?P<ts>\S+ \S+) (?P<msg>.*)"], extractors=[],
                         fields={"timestamp": "ts", "message": "msg"}, withhold=["label"])
    record, _ = run(config, "SECRETLABEL 2024-01-01 10:00:00 boom")
    assert "SECRETLABEL" not in str(record)


@pytest.mark.parametrize("change", [
    {"python_code": "import os"},                              # unsupported operation
    {"patterns": ["(unclosed"]},                               # does not compile
    {"patterns": [r"(?P<ts>(\d+)+) (?P<msg>.*)"]},             # catastrophic backtracking
    {"patterns": [r"(?P<ts>a)(?P=ts) (?P<msg>.*)"]},           # backreference
    {"fields": {"timestamp": "ts"}},                           # required field missing
    {"fields": {"timestamp": "nope", "message": "msg"}},       # group does not exist
    {"timestamp": {"format": "iso8601", "timezone": "Mars/Base"}},
    {"fields": {"timestamp": "ts", "message": "msg", "latency": "msg"}},  # no unit
])
def test_invalid_configs_are_rejected(change):
    result = validate_config(make_config(**change), records(LINES), records(LINES))
    assert result["status"] == "REJECTED" and result["errors"]


def test_statuses():
    good = records(LINES * 20)
    assert validate_config(make_config(), good, good)["status"] == "APPROVED"
    mostly = records(LINES * 20 + ["garbage"] * 6)          # 91% parse
    assert validate_config(make_config(), good, mostly)["status"] == "NEEDS_REVIEW"
    half = records(LINES + ["garbage"] * 3)                  # half the holdout fails
    assert validate_config(make_config(), good, half)["status"] == "REJECTED"
    invented = make_config()
    invented["fields"]["instance_id"] = "vm"
    invented["extractors"].append({"from": "msg", "regex": r"vm=(?P<vm>\w+)"})
    assert validate_config(invented, good, good)["status"] == "NEEDS_REVIEW"
