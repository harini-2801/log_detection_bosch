"""Agent 1 orchestrator: inspect, choose a configuration, validate, parse, store, report."""

import json
import logging
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .adaptation import AdaptationError
from .features import build_features
from .ingestion import list_files, read_file
from .inspection import describe, inspect_dataset, sha256, summary_markdown
from .normalization import Normalizer
from .parsing import Parser, Redactor
from .storage import BatchWriter, publish_logs, register_views
from .templates import Templates
from .validation import (APPROVED, REJECTED, THRESHOLDS, check_config, check_regex,
                         validate_config)

ROOT = Path(__file__).resolve().parents[3]
log = logging.getLogger("logpulse.agent1")


class PipelineError(RuntimeError):
    """The run stopped without publishing output."""


class Paths:
    def __init__(self, root: Path, dataset: str):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", dataset):
            raise PipelineError("dataset id must be lowercase letters, digits and underscores")
        data = root / "data"
        self.interim = data / "interim" / dataset
        self.logs = data / "processed" / dataset / "logs.parquet"
        self.features = data / "features" / dataset / "features.parquet"
        self.database = data / "logpulse.duckdb"
        self.drain_state = root / "artifacts" / "drain3" / dataset / "state.bin"
        self.reports = root / "reports" / "agent1" / dataset
        self.approved = root / "configs" / "parsers" / "approved" / f"{dataset}.json"


def _write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _known_config(paths, config_path):
    """The supplied or approved configuration, statically checked, or (None, None).

    It is loaded before inspection so its withheld fields never reach a report.
    """
    if not (config_path or paths.approved.exists()):
        return None, None
    source = Path(config_path or paths.approved).resolve()
    config = json.loads(source.read_text(encoding="utf-8"))
    if errors := check_config(config):
        raise PipelineError(f"configuration REJECTED ({source.name}): " + "; ".join(errors))
    return config, source


def _write_profile(paths, dataset, profile):
    _write_json(paths.reports / "dataset_profile.json", profile)
    (paths.reports / "dataset_profile.md").write_text(summary_markdown(dataset, profile),
                                                      encoding="utf-8")


def inspect(input_path, dataset: str, root: Path = ROOT, config_path=None, mask=None):
    """Profile a dataset. `mask` is a regex whose first group (or match) must stay hidden."""
    paths = Paths(Path(root), dataset)
    if mask:
        check_regex(mask)
    config, _ = _known_config(paths, config_path)
    profile, design, holdout = inspect_dataset(input_path, redactor=Redactor(config, mask))
    if mask and not profile["samples"]:
        raise PipelineError("the mask matched no sampled record")
    _write_profile(paths, dataset, profile)
    return profile, design, holdout


def _check(config, profile, design, holdout, paths, thresholds, mask) -> dict:
    result = validate_config(config, design, holdout, thresholds, mask)
    if result["status"] != REJECTED:
        found = {f["format"] for f in profile["files"]}
        if found != {config["input_type"]}:
            result["status"] = REJECTED
            result["errors"].append(f"config reads {config['input_type']}, input is {sorted(found)}")
    _write_json(paths.reports / "validation.json", result)
    return result


def _select_config(paths, config_path, provider, profile, design, holdout, thresholds, mask):
    """Return (config, validation result, origin). Raise unless the config may be used."""
    config, source = _known_config(paths, config_path)
    if config is not None:
        # A file in the approved folder was already accepted, possibly after human review.
        trusted = source.parent == paths.approved.parent.resolve()
        origin = f"{'approved' if trusted else 'supplied'} file {source.name}"
    else:
        if provider is None:
            raise PipelineError(
                f"no approved configuration at {paths.approved} and AI-assisted adaptation is "
                "unavailable (no provider configured). Supply --config, or set "
                "LOGPULSE_LLM_PROVIDER.")
        try:
            proposal = provider.propose(profile)
        except AdaptationError as exc:
            raise PipelineError(f"adaptation failed: {exc}") from exc
        config, trusted, origin = proposal.config, False, f"proposed by {proposal.provider}"
        _write_json(paths.interim / "proposed_config.json", config)
        _write_json(paths.reports / "proposal.json",
                    {"provider": proposal.provider, "explanation": proposal.explanation})

    result = _check(config, profile, design, holdout, paths, thresholds, mask)
    if result["status"] != REJECTED and config.get("withhold"):
        # A new proposal may withhold fields the first profile still showed.
        profile.update(describe(design, Redactor(config, mask)))
        _write_profile(paths, paths.reports.name, profile)
    if result["status"] == REJECTED:
        raise PipelineError(f"configuration REJECTED ({origin}): " + "; ".join(result["errors"]))
    if result["status"] != APPROVED:
        if not trusted:
            raise PipelineError(
                f"configuration NEEDS_REVIEW ({origin}): " + "; ".join(result["warnings"])
                + ". After checking it, run the 'approve' command.")
        for warning in result["warnings"]:
            log.warning("approved configuration: %s", warning)
    return config, result, origin


def approve(input_path, dataset: str, config_path, root: Path = ROOT, mask=None) -> dict:
    """Human approval. A REJECTED configuration cannot be approved."""
    paths = Paths(Path(root), dataset)
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    profile, design, holdout = inspect(input_path, dataset, root, config_path, mask)
    result = _check(config, profile, design, holdout, paths, None, mask)
    if result["status"] == REJECTED:
        raise PipelineError("cannot approve: " + "; ".join(result["errors"]))
    _write_json(paths.approved, config)
    return result


def run(input_path, dataset: str, root: Path = ROOT, config_path=None, provider=None,
        thresholds=None, mask=None) -> dict:
    started = time.time()
    paths = Paths(Path(root), dataset)
    files, _ = list_files(input_path)
    hashes = {f.name: sha256(f) for f in files}

    log.info("inspecting %d file(s)", len(files))
    profile, design, holdout = inspect(input_path, dataset, root, config_path, mask)
    config, validation, origin = _select_config(
        paths, config_path, provider, profile, design, holdout, thresholds, mask)
    log.info("configuration %s: %s", validation["status"], origin)

    parser, normalizer, templates = Parser(config), Normalizer(config), Templates()
    redactor = Redactor(config, mask)
    counts, reasons = Counter(), Counter()
    parsed_path = paths.interim / "parsed.parquet"
    rejected_path = paths.interim / "rejected.jsonl"
    writer = BatchWriter(parsed_path)
    with open(rejected_path, "w", encoding="utf-8") as rejected:
        for file in files:
            for record in read_file(file):
                counts["total"] += 1
                extraction, reason = parser.parse(record)
                if extraction:
                    row, reason = normalizer.normalize(
                        extraction, record.source_file, record.source_line)
                if reason:
                    counts["empty" if reason == "empty record" else "rejected"] += 1
                    reasons[reason.split(":")[0]] += 1
                    rejected.write(json.dumps(
                        {"source_file": record.source_file, "source_line": record.source_line,
                         "reason": reason, "raw": redactor.text(record)},
                        ensure_ascii=False) + "\n")
                    continue
                row["template_id"] = templates.add(row["message"])
                counts[row["parse_status"]] += 1
                writer.add(row)
                if counts["total"] % 500_000 == 0:
                    log.info("%s records read", f"{counts['total']:,}")
    writer.close()

    # The samples passed; now hold the whole dataset to the same standard.
    limit = 1 - {**THRESHOLDS, **(thresholds or {})}["approve"]
    attempted = counts["total"] - counts["empty"]
    failure_rate = counts["rejected"] / attempted if attempted else 1.0
    if failure_rate > limit or not writer.count:
        raise PipelineError(f"{failure_rate:.1%} of records failed on the full dataset; nothing "
                            f"was published. See {rejected_path}")

    final_templates = templates.final()
    publish_logs(parsed_path, final_templates, paths.logs)
    parsed_path.unlink()
    build_features(paths.logs, paths.features)
    register_views(paths.database, dataset, paths.logs, paths.features)
    templates.save(paths.drain_state)
    # Keep a newly accepted configuration; one reused from the approved folder is already kept.
    if not paths.approved.exists() and not origin.startswith("approved"):
        _write_json(paths.approved, config)
    if {f.name: sha256(f) for f in files} != hashes:
        raise PipelineError("raw input changed during the run")

    summary = {
        "dataset": dataset,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(time.time() - started, 1),
        "config": origin,
        "validation_status": validation["status"],
        "records": {k: counts[k] for k in ("total", "parsed", "partial", "rejected", "empty")},
        "failure_reasons": dict(reasons),
        "templates": len(final_templates),
        "input_sha256": hashes,
        "outputs": {"logs": str(paths.logs), "features": str(paths.features),
                    "database": str(paths.database), "rejected": str(rejected_path)},
    }
    _write_json(paths.reports / "run_summary.json", summary)
    return summary
