"""The detectors. Each returns scored candidates; `flagged` applies the threshold.

Every baseline uses past windows or the fit split only. Scores from different detectors
are on different scales and are not probabilities.
"""

from collections import defaultdict
from datetime import timedelta

import numpy as np

from .windows import fetch

COUNT_METRICS = ("log_count", "error_count", "warn_count")
METRICS = COUNT_METRICS + ("p95_latency_ms",)


def signal(detector, row, score, baseline, observed, metric, **extra) -> dict:
    return {"detector_type": detector, "service": row["service"],
            "window_start": row["window_start"], "window_end": row["window_end"],
            "score": float(score), "baseline_value": float(baseline),
            "observed_value": float(observed), "metric": metric, "template_ids": [],
            "entity_id": None, "split": row.get("split", "test"), **extra}


def calibrate(candidates: list[dict], quantile: float) -> float:
    """Threshold from unlabelled calibration scores: one maximum score per window."""
    per_window = defaultdict(float)
    for c in candidates:
        if c["split"] == "calibrate":
            key = c["entity_id"] or c["window_start"]
            per_window[key] = max(per_window[key], c["score"])
    if not per_window:
        raise ValueError("no calibration data: cannot set a threshold")
    return float(np.quantile(list(per_window.values()), quantile))


def flagged(candidates: list[dict], threshold: float, inclusive: bool = False) -> list[dict]:
    keep = (lambda s: s >= threshold) if inclusive else (lambda s: s > threshold)
    return [{**c, "threshold": float(threshold)} for c in candidates if keep(c["score"])]


def _floor(metric: str, centre: float) -> float:
    """Smallest allowed spread, so a flat history does not turn tiny changes into alarms."""
    if metric in COUNT_METRICS:
        return max(1.0, 0.1 * centre)
    return max(1.0, 0.05 * centre)


def _median_mad(history: np.ndarray):
    centre = float(np.median(history))
    return centre, 1.4826 * float(np.median(np.abs(history - centre)))


def _ewma(history: np.ndarray, alpha: float):
    mean, variance = float(history[0]), 0.0
    for value in history[1:]:
        difference = float(value) - mean
        mean += alpha * difference
        variance = (1 - alpha) * (variance + alpha * difference * difference)
    return mean, variance ** 0.5


def zscore(rows: list[dict], settings: dict, method: str = "median") -> list[dict]:
    """Upward deviation of each metric from the same series' preceding windows.

    `rows` must be ordered by series then time. Empty windows are not in the table, so a
    complete stop in logging is not detected.
    """
    size, minimum = settings["history_windows"], settings["min_history_windows"]
    history = defaultdict(list)
    candidates = []
    for row in rows:
        best = (0.0, 0.0, 0.0, "log_count")
        for metric in METRICS:
            value = row[metric]
            if value is None:
                continue
            past = history[row["service"], metric]
            if len(past) >= minimum:
                recent = np.array(past[-size:], dtype=float)
                centre, spread = (_median_mad(recent) if method == "median"
                                  else _ewma(recent, settings["ewma_alpha"]))
                score = (value - centre) / max(spread, _floor(metric, centre))
                if score > best[0]:
                    best = (score, centre, value, metric)
            past.append(value)
        candidates.append(signal("zscore", row, *best))
    return candidates


def severity_rule(rows: list[dict]) -> list[dict]:
    """Baseline to beat: any CRITICAL or FATAL record in the window. Not emitted."""
    return [signal("severity_rule", r, r["critical_count"] > 0, 0, r["critical_count"],
                   "critical_count") for r in rows]


def rare_template(con, rows: list[dict], settings: dict) -> list[dict]:
    """New or rare templates among WARNING and above.

    Score = occurrences in this window / (1 + all earlier occurrences). A score of 1 or
    more means the template is new, or this window holds more of it than all history.
    """
    minutes = int(settings["window_minutes"])
    starts = sorted({r["window_start"] for r in rows})
    warmup = settings["rare_warmup_windows"]
    if len(starts) <= warmup:
        return []
    split = {r["window_start"]: r["split"] for r in rows}
    found = fetch(con, f"""
        WITH counts AS (
            SELECT time_bucket(to_minutes({minutes}), timestamp) AS window_start,
                   series AS service, template_id, count(*) AS n
            FROM logs
            WHERE severity IN ('WARNING', 'ERROR', 'CRITICAL', 'FATAL')
              AND template_id IS NOT NULL
            GROUP BY ALL)
        SELECT *, coalesce(sum(n) OVER (
                   PARTITION BY template_id ORDER BY window_start
                   RANGE BETWEEN UNBOUNDED PRECEDING AND INTERVAL 1 MICROSECOND PRECEDING),
                   0) AS prior
        FROM counts ORDER BY window_start, service, template_id""")
    grouped = defaultdict(list)
    for item in found:
        if item["window_start"] >= starts[warmup]:
            grouped[item["window_start"], item["service"]].append(item)
    candidates = []
    for (start, service), items in grouped.items():
        scored = sorted(((i["n"] / (1 + float(i["prior"])), i) for i in items),
                        key=lambda pair: -pair[0])
        score, top = scored[0]
        row = {"service": service, "window_start": start,
               "window_end": start + timedelta(minutes=minutes), "split": split[start]}
        unusual = [i["template_id"] for s, i in scored if s >= settings["rare_threshold"]]
        candidates.append(signal("rare_template", row, score, top["prior"], top["n"],
                                 "template_count", template_ids=unusual or [top["template_id"]]))
    return candidates


def timing(con, split: str, settings: dict) -> list[dict]:
    """Slow steps in a VM lifecycle: the gap between consecutive events of one instance.

    Each (previous template, next template) step is compared with the same step in the
    fit split. One candidate per instance, for its most unusual step.
    """
    events = fetch(con, f"""
        SELECT instance_id, series AS service, template_id, timestamp, source_file,
               source_line, {split} AS split
        FROM (SELECT *, timestamp AS window_start FROM logs
              WHERE instance_id IS NOT NULL AND template_id IS NOT NULL)
        ORDER BY instance_id, timestamp, source_line""")
    steps = [(a, b, (b["timestamp"] - a["timestamp"]).total_seconds())
             for a, b in zip(events, events[1:]) if a["instance_id"] == b["instance_id"]]
    reference = defaultdict(list)
    for a, b, gap in steps:
        if b["split"] == "fit":
            reference[a["template_id"], b["template_id"]].append(gap)
    model = {}
    for key, gaps in reference.items():
        if len(gaps) >= settings["timing_min_support"]:
            centre, spread = _median_mad(np.array(gaps))
            model[key] = (centre, max(spread, settings["timing_min_scale_seconds"]))

    worst = {}
    for a, b, gap in steps:
        known = model.get((a["template_id"], b["template_id"]))
        if not known:
            continue
        score = max(0.0, (gap - known[0]) / known[1])
        instance = b["instance_id"]
        if instance not in worst or score > worst[instance]["score"]:
            row = {"service": b["service"], "window_start": a["timestamp"],
                   "window_end": b["timestamp"], "split": b["split"]}
            worst[instance] = signal(
                "timing", row, score, known[0], gap, "step_seconds", entity_id=instance,
                template_ids=[a["template_id"], b["template_id"]],
                refs=[(a["source_file"], a["source_line"]), (b["source_file"], b["source_line"])],
                source_file=b["source_file"])
    return list(worst.values())


def _vectors(rows: list[dict]) -> np.ndarray:
    return np.array([[np.log1p(r["log_count"]), np.log1p(r["error_count"]),
                      np.log1p(r["warn_count"]), r["error_rate"], r["template_count"],
                      r["p95_latency_ms"] or 0.0] for r in rows], dtype=float)


def isolation_forest(rows: list[dict], settings: dict, seed: int = 0) -> list[dict]:
    """Isolation Forest over window features, fitted on the fit split."""
    from sklearn.ensemble import IsolationForest

    train = [r for r in rows if r["split"] == "fit"]
    if not train:
        raise ValueError("no fit data for the isolation forest")
    forest = IsolationForest(n_estimators=settings["isolation_trees"], random_state=seed)
    forest.fit(_vectors(train))
    scores = -forest.score_samples(_vectors(rows))
    typical = float(np.median(scores))
    return [signal("isoforest", r, s, typical, s, "window_features")
            for r, s in zip(rows, scores)]
