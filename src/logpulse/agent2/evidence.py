"""Attach the raw log lines that support each signal, with their file and line."""

import pyarrow as pa

from .windows import fetch

LINES = 5
MAX_TEXT = 400


def attach(con, signals: list[dict], minutes: int):
    """Window signals get up to five lines, varied by template; timing gets its two lines."""
    windowed = [(i, s) for i, s in enumerate(signals) if s["detector_type"] != "timing"]
    timed = [(i, s) for i, s in enumerate(signals) if s["detector_type"] == "timing"]
    found = {}

    if windowed:
        con.register("wanted", pa.table({
            "i": [i for i, _ in windowed],
            "service": [s["service"] for _, s in windowed],
            "window_start": pa.array([s["window_start"] for _, s in windowed],
                                     pa.timestamp("us", tz="UTC")),
            "metric": [s["metric"] for _, s in windowed],
            "templates": pa.array([s["template_ids"] for _, s in windowed], pa.list_(pa.string())),
        }))
        for row in fetch(con, f"""
            WITH matched AS (
                SELECT w.i, l.source_file, l.source_line, l.raw_message, l.template_id,
                       l.timestamp,
                       coalesce(list_contains(w.templates, l.template_id), false) AS named,
                       CASE l.severity WHEN 'FATAL' THEN 4 WHEN 'CRITICAL' THEN 4
                            WHEN 'ERROR' THEN 3 WHEN 'WARNING' THEN 2 ELSE 1 END AS rank,
                       CASE WHEN w.metric = 'p95_latency_ms' THEN l.latency_ms END AS slow
                FROM wanted w
                JOIN (SELECT *, time_bucket(to_minutes({int(minutes)}), timestamp) AS bucket
                      FROM logs) l
                  ON l.series = w.service AND l.bucket = w.window_start),
            varied AS (
                SELECT *, row_number() OVER (
                           PARTITION BY i, template_id
                           ORDER BY slow DESC NULLS LAST, timestamp, source_line) AS repeat
                FROM matched)
            SELECT * FROM varied
            QUALIFY row_number() OVER (
                PARTITION BY i ORDER BY named DESC, repeat, slow DESC NULLS LAST, rank DESC,
                                        timestamp, source_line) <= {LINES}
            ORDER BY i, timestamp, source_line"""):
            found.setdefault(row["i"], []).append(row)
        con.unregister("wanted")

    if timed:
        refs = [(i, f, n) for i, s in timed for f, n in s["refs"]]
        con.register("refs", pa.table({"i": [r[0] for r in refs],
                                       "source_file": [r[1] for r in refs],
                                       "source_line": [r[2] for r in refs]}))
        for row in fetch(con, """SELECT r.i, l.source_file, l.source_line, l.raw_message
                                 FROM refs r JOIN logs l USING (source_file, source_line)
                                 ORDER BY r.i, l.timestamp, l.source_line"""):
            found.setdefault(row["i"], []).append(row)
        con.unregister("refs")

    for i, item in enumerate(signals):
        rows = found.get(i, [])
        item["evidence_refs"] = [f"{r['source_file']}:{r['source_line']}" for r in rows]
        item["evidence_snippets"] = [(r["raw_message"] or "")[:MAX_TEXT] for r in rows]
        if not item["template_ids"]:  # detectors that do not name templates
            item["template_ids"] = list(dict.fromkeys(
                r["template_id"] for r in rows if r.get("template_id")))
