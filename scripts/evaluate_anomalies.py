"""Evaluate Agent 2 against ground truth. This is the only code that reads labels.

    python scripts/evaluate_anomalies.py openstack bgl
"""

import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa

from logpulse.agent2 import detectors, pipeline
from logpulse.agent2.windows import fetch, open_logs, window_rows

ROOT = Path(__file__).resolve().parents[1]
BUDGET = 0.05  # equal alarm budget: the top 5% of test windows
SEEDS = range(5)


def prf(flagged: set, positive: set, population: set) -> dict:
    tp, fp = len(flagged & positive), len(flagged - positive)
    fn, negatives = len(positive - flagged), len(population - positive)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {"flagged": tp + fp, "tp": tp, "fp": fp, "fn": fn,
            "precision": round(precision, 3), "recall": round(recall, 3),
            "f1": round(2 * precision * recall / (precision + recall), 3) if tp else 0.0,
            "false_positive_rate": round(fp / negatives, 4) if negatives else 0.0}


def average_precision(scores, truth) -> float:
    """Area under the precision-recall curve; tied scores are taken together."""
    order = np.argsort(-np.asarray(scores, dtype=float), kind="stable")
    scores, truth = np.asarray(scores, dtype=float)[order], np.asarray(truth, dtype=float)[order]
    ends = np.r_[np.nonzero(np.diff(scores))[0], len(scores) - 1]
    hits = np.cumsum(truth)[ends]
    precision, recall = hits / (ends + 1), hits / truth.sum()
    return float(np.sum(np.diff(np.r_[0.0, recall]) * precision))


def episodes(times: list, gap_seconds: int = 600) -> list[tuple]:
    """Group sorted alert times into (start, end) runs separated by more than the gap."""
    runs = []
    for t in times:
        if runs and (t - runs[-1][1]).total_seconds() <= gap_seconds:
            runs[-1][1] = t
        else:
            runs.append([t, t])
    return [tuple(r) for r in runs]


def episode_results(flagged_starts: set, runs: list, minutes: int) -> dict:
    size = timedelta(minutes=minutes)
    ordered = sorted(flagged_starts)
    delays = []
    for start, end in runs:
        hit = next((w for w in ordered if w + size > start and w <= end), None)
        if hit is not None:  # a live system could alert only when the window closes
            delays.append((hit + size - start).total_seconds() / 60)
    return {"episodes": len(runs), "episode_recall": round(len(delays) / len(runs), 3),
            "median_delay_min": round(statistics.median(delays), 1) if delays else None,
            "p90_delay_min": round(float(np.quantile(delays, 0.9)), 1) if delays else None}


def peak_memory_mb():
    """Peak memory of this whole process, if the platform can report it."""
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in
                ("peak", "now", "a", "b", "c", "d", "e", "f")]

        counters = Counters(cb=ctypes.sizeof(Counters))
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                                   wintypes.DWORD]
        if kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters),
                                          counters.cb):
            return round(counters.peak / 2**20)
    except (AttributeError, OSError):
        pass
    return None


def per_window(candidates, field="score") -> dict:
    scores = defaultdict(float)
    for c in candidates:
        scores[c["window_start"]] = max(scores[c["window_start"]], c[field])
    return scores


def bgl_alert_lines() -> pa.Table:
    lines = []
    with open(ROOT / "data/raw/bgl/BGL.log", "rb") as handle:
        for number, line in enumerate(handle, 1):
            if not line.startswith(b"- "):
                lines.append(number)
    return pa.table({"source_line": pa.array(lines, pa.int64())})


def evaluate_bgl(settings: dict, minutes: int) -> dict:
    settings = {**settings, "window_minutes": minutes}
    con = open_logs(ROOT / "data/processed/bgl/logs.parquet")
    started = time.time()
    rows, split = pipeline.prepare(con, "bgl", settings)
    windowing_seconds = round(time.time() - started, 1)

    con.register("alerts", bgl_alert_lines())
    alerts = fetch(con, f"""SELECT timestamp,
                               time_bucket(to_minutes({minutes}), timestamp) AS window_start
                            FROM logs JOIN alerts USING (source_line) ORDER BY timestamp""")
    population = {r["window_start"] for r in rows if r["split"] == "test"}
    positive = {a["window_start"] for a in alerts} & population
    first_test = min(population)
    runs = episodes([a["timestamp"] for a in alerts if a["timestamp"] >= first_test])
    days = len(population) * minutes / 1440
    ordered = sorted(population)
    truth = [w in positive for w in ordered]

    results = {"test_windows": len(population), "positive_windows": len(positive),
               "prevalence": round(len(positive) / len(population), 3),
               "windowing_seconds": windowing_seconds, "detectors": {}}
    for name in ("severity_rule", "zscore", "ewma", "rare_template", "isoforest"):
        runs_of_seed = []
        for seed in (SEEDS if name == "isoforest" else [0]):
            started = time.time()
            candidates, threshold, inclusive = pipeline.detect(
                con, rows, split, name, settings, seed)
            seconds = time.time() - started
            found = detectors.flagged(candidates, threshold, inclusive)
            flagged = {c["window_start"] for c in found} & population
            result = {**prf(flagged, positive, population), "threshold": round(threshold, 3),
                      "alarm_windows_per_data_day": round(len(flagged) / days, 1),
                      **episode_results(flagged, runs, minutes), "seconds": round(seconds, 1)}
            if name != "severity_rule":
                scores = per_window(candidates)
                values = [scores.get(w, 0.0) for w in ordered]
                result["pr_auc"] = round(average_precision(values, truth), 3)
                top = np.argsort(-np.array(values), kind="stable")[:int(BUDGET * len(ordered))]
                at_budget = prf({ordered[i] for i in top}, positive, population)
                result["budget_precision"] = at_budget["precision"]
                result["budget_recall"] = at_budget["recall"]
            runs_of_seed.append(result)
        best = runs_of_seed[0]
        if len(runs_of_seed) > 1:
            for key in ("precision", "recall", "f1", "pr_auc"):
                values = [r[key] for r in runs_of_seed]
                best[key] = round(statistics.mean(values), 3)
                best[f"{key}_range"] = [min(values), max(values)]
        results["detectors"][name] = best

    # How much does agreement between detectors help? (the ones Agent 2 emits)
    votes = Counter()
    for name in settings["emit"]:
        candidates, threshold, inclusive = pipeline.detect(con, rows, split, name, settings)
        if candidates:
            found = detectors.flagged(candidates, threshold, inclusive)
            votes.update({c["window_start"] for c in found} & population)
    results["agreement"] = {}
    for needed in (1, 2, 3):
        flagged = {w for w, n in votes.items() if n >= needed}
        results["agreement"][f"{needed}_or_more"] = {
            **prf(flagged, positive, population), **episode_results(flagged, runs, minutes)}
    con.close()
    return results


def evaluate_openstack(settings: dict) -> dict:
    con = open_logs(ROOT / "data/processed/openstack/logs.parquet")
    rows, split = pipeline.prepare(con, "openstack", settings)
    text = (ROOT / "data/raw/openstack/anomaly_labels.txt").read_text()
    labelled = {line.strip() for line in text.splitlines() if line.count("-") == 4}

    started = time.time()
    candidates = detectors.timing(con, split, settings)
    seconds = round(time.time() - started, 1)
    test = [c for c in candidates if c["split"] == "test"]
    population = {c["entity_id"] for c in test}
    timing = {"test_instances": len(population), "labelled": len(labelled & population),
              "seconds": seconds, "by_quantile": {}}
    for quantile in (0.95, 0.99, 0.995, 0.999):
        threshold = detectors.calibrate(candidates, quantile)
        flagged = {c["entity_id"] for c in detectors.flagged(test, threshold)}
        timing["by_quantile"][str(quantile)] = {
            "threshold": round(threshold, 2), **prf(flagged, labelled, population)}

    # No labels exist for window detectors here: report alarm load and the known error bursts.
    hours = Counter()
    files = {r["window_start"]: r["source_file"] for r in rows}
    for source_file in files.values():
        hours[source_file] += settings["window_minutes"] / 60
    errors = {r["window_start"] for r in rows if r["error_count"]}
    windows = {}
    for name in ("zscore", "ewma", "rare_template", "isoforest"):
        found, threshold, inclusive = pipeline.detect(con, rows, split, name, settings)
        flagged = {c["window_start"] for c in detectors.flagged(found, threshold, inclusive)}
        per_file = Counter(files[w] for w in flagged)
        windows[name] = {
            "alarm_windows_per_hour": {f: round(per_file[f] / hours[f], 2) for f in sorted(hours)},
            "error_windows_flagged": f"{len(flagged & errors)} of {len(errors)}"}
    con.close()
    return {"timing": timing, "window_detectors": windows}


def main(argv: list[str]) -> int:
    settings = pipeline.load_settings(ROOT)
    for dataset in argv or ["openstack", "bgl"]:
        if dataset == "openstack":
            result = evaluate_openstack(settings)
        elif dataset == "bgl":
            result = {f"{m}_minute": evaluate_bgl(settings, m) for m in (5, 1)}
        else:
            print(f"no ground truth known for {dataset}", file=sys.stderr)
            return 2
        result["peak_process_memory_mb"] = peak_memory_mb()
        folder = ROOT / "reports" / "agent2" / dataset
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "evaluation.json").write_text(json.dumps(result, indent=2) + "\n",
                                                encoding="utf-8")
        print(f"=== {dataset}\n{json.dumps(result, indent=1)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
