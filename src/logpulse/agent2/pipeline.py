"""Agent 2 orchestrator: window the logs, score, threshold, attach evidence, store."""

import hashlib
import json
import logging
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from . import detectors
from .evidence import attach
from .incidents import INCIDENT_SCHEMA, group
from .windows import metrics_table, open_logs, split_sql, window_rows

ROOT = Path(__file__).resolve().parents[3]
DETECTORS = ("severity_rule", "zscore", "rare_template", "timing", "isoforest")
log = logging.getLogger("logpulse.agent2")

ANOMALY_SCHEMA = pa.schema([
    # The plan's AnomalySignal fields, then additions for traceability.
    ("anomaly_id", pa.string()), ("window_start", pa.timestamp("us", tz="UTC")),
    ("window_end", pa.timestamp("us", tz="UTC")), ("service", pa.string()),
    ("detector_type", pa.string()), ("severity", pa.string()), ("score", pa.float64()),
    ("baseline_value", pa.float64()), ("observed_value", pa.float64()),
    ("template_ids", pa.list_(pa.string())), ("evidence_snippets", pa.list_(pa.string())),
    ("entity_id", pa.string()), ("metric", pa.string()), ("threshold", pa.float64()),
    ("evidence_refs", pa.list_(pa.string())),
])


class Agent2Error(RuntimeError):
    """The run stopped without publishing output."""


def load_settings(root: Path = ROOT) -> dict:
    return json.loads((Path(root) / "configs" / "agent2.json").read_text(encoding="utf-8"))


def prepare(con, dataset: str, settings: dict) -> tuple[list[dict], str]:
    """Window rows labelled with their split, and the per-record split expression."""
    split = split_sql(con, dataset, settings, "window_start")
    return window_rows(con, settings["window_minutes"], settings, split), split


def detect(con, rows: list[dict], split: str, name: str, settings: dict, seed: int = 0):
    """All scored candidates of one detector, the threshold, and whether it is inclusive."""
    if name == "zscore":
        candidates = detectors.zscore(rows, settings)
    elif name == "ewma":
        candidates = detectors.zscore(rows, settings, method="ewma")
    elif name == "severity_rule":
        return detectors.severity_rule(rows), 0.0, False
    elif name == "rare_template":
        return detectors.rare_template(con, rows, settings), settings["rare_threshold"], True
    elif name == "timing":
        candidates = detectors.timing(con, split, settings)
        if not candidates:
            return [], 0.0, False
        return candidates, detectors.calibrate(candidates, settings["timing_quantile"]), False
    elif name == "isoforest":
        candidates = detectors.isolation_forest(rows, settings, seed)
    else:
        raise Agent2Error(f"unknown detector: {name}")
    return candidates, detectors.calibrate(candidates, settings["threshold_quantile"]), False


def grade(score: float, threshold: float) -> str:
    ratio = score / threshold if threshold > 0 else 1.0
    return "high" if ratio >= 3 else "medium" if ratio >= 1.5 else "low"


def _record(item: dict) -> dict:
    key = "|".join(str(item[k]) for k in
                   ("detector_type", "service", "entity_id", "window_start", "metric"))
    item["anomaly_id"] = hashlib.sha1(key.encode()).hexdigest()[:16]
    # The severity rule has no scale: its score only counts records.
    item["severity"] = ("medium" if item["detector_type"] == "severity_rule"
                        else grade(item["score"], item["threshold"]))
    return {name: item[name] for name in ANOMALY_SCHEMA.names}


def _write(table: pa.Table, path: Path):
    temporary = path.with_suffix(".tmp")
    pq.write_table(table, temporary)
    temporary.replace(path)


def run(dataset: str, root: Path = ROOT, settings: dict | None = None) -> dict:
    started = time.time()
    root = Path(root)
    settings = settings or load_settings(root)
    folder = root / "data" / "processed" / dataset
    if not (folder / "logs.parquet").exists():
        raise Agent2Error(f"{folder / 'logs.parquet'} not found; run Agent 1 first")
    con = open_logs(folder / "logs.parquet")
    try:
        rows, split = prepare(con, dataset, settings)
        log.info("%d service windows", len(rows))
        metrics = metrics_table(con, settings)

        signals, thresholds, skipped = [], {}, {}
        for name in settings["emit"]:
            if name not in DETECTORS:
                raise Agent2Error(f"unknown detector in emit: {name}")
            try:
                candidates, threshold, inclusive = detect(con, rows, split, name, settings)
            except (ValueError, ImportError) as exc:
                skipped[name] = str(exc)
                log.warning("%s skipped: %s", name, exc)
                continue
            if not candidates:
                skipped[name] = "no data this detector can score"
                continue
            found = detectors.flagged(candidates, threshold, inclusive)
            thresholds[name] = round(threshold, 4)
            log.info("%s: %d signals (threshold %.3f)", name, len(found), threshold)
            signals += found

        signals.sort(key=lambda s: (s["window_start"], s["detector_type"], s["service"]))
        attach(con, signals, settings["window_minutes"])
        records = [_record(s) for s in signals]
        incidents = group(records, settings["incident_gap_minutes"])
    finally:
        con.close()

    # Outputs are written only after every step above succeeded.
    _write(metrics, folder / "metrics.parquet")
    _write(pa.Table.from_pylist(records, schema=ANOMALY_SCHEMA), folder / "anomalies.parquet")
    _write(pa.Table.from_pylist(incidents, schema=INCIDENT_SCHEMA), folder / "incidents.parquet")
    summary = {
        "dataset": dataset,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(time.time() - started, 1),
        "metric_rows": metrics.num_rows,
        "signals": dict(Counter(r["detector_type"] for r in records)),
        "signal_severity": dict(Counter(r["severity"] for r in records)),
        "incidents": len(incidents),
        "incidents_with_agreement": sum(i["detector_count"] > 1 for i in incidents),
        "thresholds": thresholds,
        "skipped": skipped,
        "outputs": {"metrics": str(folder / "metrics.parquet"),
                    "anomalies": str(folder / "anomalies.parquet"),
                    "incidents": str(folder / "incidents.parquet")},
    }
    report = root / "reports" / "agent2" / dataset
    report.mkdir(parents=True, exist_ok=True)
    (report / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n",
                                             encoding="utf-8")
    return summary
