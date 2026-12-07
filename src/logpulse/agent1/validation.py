"""Independent guardrails: is the configuration safe, and does it actually work?"""

import json
import re
from collections import Counter
from pathlib import Path
from re import _constants as sre, _parser as sre_parser
from zoneinfo import ZoneInfo

import jsonschema

from .normalization import Normalizer
from .parsing import Parser, Redactor

APPROVED, REJECTED, NEEDS_REVIEW = "APPROVED", "REJECTED", "NEEDS_REVIEW"
THRESHOLDS = {"approve": 0.98, "review": 0.80}
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "configs" / "schemas" / "parser_config_schema.json"


def _walk(node, inside_open_repeat, counts):
    """Visit a parsed regex (a SubPattern, or any nesting of tuples and lists)."""
    if isinstance(node, sre_parser.SubPattern):
        for op, arg in node:
            if op in (sre.GROUPREF, sre.GROUPREF_EXISTS):
                raise ValueError("backreferences are not allowed")
            if op in (sre.MAX_REPEAT, sre.MIN_REPEAT):
                _, high, sub = arg
                unbounded = high == sre.MAXREPEAT
                if unbounded and inside_open_repeat:
                    raise ValueError("nested unbounded repetition is not allowed")
                if unbounded and len(sub) == 1 and sub[0][0] == sre.ANY:
                    counts["any"] += 1
                _walk(sub, inside_open_repeat or unbounded, counts)
            else:
                _walk(arg, inside_open_repeat, counts)
    elif isinstance(node, (tuple, list)):
        for item in node:
            _walk(item, inside_open_repeat, counts)


def check_regex(pattern: str) -> re.Pattern:
    """Compile with basic restrictions against runaway backtracking (not a proof of safety)."""
    try:
        compiled = re.compile(pattern)
        counts = Counter()
        _walk(sre_parser.parse(pattern), False, counts)
    except re.error as exc:
        raise ValueError(f"invalid regex: {exc}") from exc
    if counts["any"] > 3:
        raise ValueError("too many unbounded wildcards (.* or .+)")
    return compiled


def check_config(config) -> list[str]:
    """Static checks. An empty list means the configuration is well formed and safe to run."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = [f"schema: {'/'.join(map(str, e.path)) or '<root>'}: {e.message}"
              for e in jsonschema.Draft202012Validator(schema).iter_errors(config)]
    if errors:
        return errors

    groups = set()
    patterns = config.get("patterns", [])
    extractors = config.get("extractors", [])
    if config["input_type"] == "text" and not patterns:
        errors.append("text input needs at least one pattern")
    if config["input_type"] != "text" and patterns:
        errors.append("patterns are only allowed for text input")
    for pattern in patterns + [e["regex"] for e in extractors]:
        try:
            groups |= set(check_regex(pattern).groupindex)
        except ValueError as exc:
            errors.append(str(exc))
    if config["input_type"] == "text" and not errors:
        wanted = list(config["fields"].values()) + [e["from"] for e in extractors]
        if hint := config["timestamp"].get("epoch_hint"):
            wanted.append(hint)
        if missing := sorted(set(wanted) - groups):
            errors.append(f"no regex group named: {missing}")
        for name in config.get("withhold", []):
            if any(name not in re.compile(p).groupindex for p in patterns):
                errors.append(f"every pattern needs a group for withheld field {name!r}")
    if set(config.get("withhold", [])) & set(config["fields"].values()):
        errors.append("a withheld field cannot also be mapped")
    if "latency" in config["fields"] and "latency_unit" not in config:
        errors.append("latency needs an explicit latency_unit")
    try:
        ZoneInfo(config["timestamp"]["timezone"])
    except Exception:
        errors.append(f"unknown timezone: {config['timestamp']['timezone']!r}")
    return errors


def evaluate(config: dict, records, mask: str | None = None) -> dict:
    """Run the configuration over sample records and measure what comes out."""
    parser, normalizer = Parser(config), Normalizer(config)
    redactor, hidden = Redactor(config, mask), re.compile(mask) if mask else None
    exposed = 0
    total = matched = valid = 0
    coverage, reasons, examples = Counter(), Counter(), []
    for record in records:
        total += 1
        extraction, reason = parser.parse(record)
        if hidden:
            exposed += parser.exposes(record, hidden)
        if extraction:
            matched += 1
            coverage.update(k for k, v in extraction.values.items() if v is not None)
            result, reason = normalizer.normalize(extraction, record.source_file, record.source_line)
            if result:
                valid += 1
                coverage["severity_recognised"] += bool(
                    result["severity"] and extraction.values.get("severity"))
        if reason:
            reasons[reason.split(":")[0]] += 1
            if len(examples) < 5:
                examples.append({"file": record.source_file, "line": record.source_line,
                                 "reason": reason,
                                 "text": (redactor.text(record) or "<WITHHELD>")[:300]})

    def rate(n, d):
        return round(n / d, 4) if d else 0.0

    metrics = {
        "records": total,
        "match_rate": rate(matched, total),
        "valid_rate": rate(valid, total),  # matched and has a usable timestamp
        "coverage": {f: rate(coverage[f], matched) for f in config["fields"]},
        "failure_reasons": dict(reasons),
        "failure_examples": examples,
        "records_exposing_masked_text": exposed,
    }
    if coverage["severity"]:
        metrics["severity_recognised"] = rate(coverage["severity_recognised"], coverage["severity"])
    return metrics


def validate_config(config, design, holdout, thresholds=None, mask=None) -> dict:
    """Return {"status", "errors", "warnings", "design", "holdout"}."""
    limits = {**THRESHOLDS, **(thresholds or {})}
    result = {"status": REJECTED, "errors": check_config(config), "warnings": []}
    if result["errors"]:
        return result
    review = result["warnings"]
    if mask and config["input_type"] != "text" and not config.get("withhold"):
        review.append("a mask was given but the configuration withholds nothing")
    for name, records in (("design", design), ("holdout", holdout)):
        if not records:
            review.append(f"no {name} records to evaluate")
            continue
        metrics = result[name] = evaluate(config, records, mask)
        if metrics["records_exposing_masked_text"]:
            result["errors"].append(f"{name}: masked text is not withheld by the configuration")
        # Only required fields are held to the thresholds; optional ones may be sparse.
        checks = {"valid records": metrics["valid_rate"],
                  "message coverage": metrics["coverage"]["message"]}
        for label, value in checks.items():
            if value < limits["review"]:
                result["errors"].append(f"{name}: {label} {value:.1%} is below {limits['review']:.0%}")
            elif value < limits["approve"]:
                review.append(f"{name}: {label} {value:.1%} is below {limits['approve']:.0%}")
        if metrics.get("severity_recognised", 1.0) < limits["approve"]:
            review.append(f"{name}: some severity values are not in severity_map")
    for field, value in result.get("design", {}).get("coverage", {}).items():
        if value == 0:
            review.append(f"mapped field '{field}' was never found in the sample")
    result["status"] = REJECTED if result["errors"] else NEEDS_REVIEW if review else APPROVED
    return result
