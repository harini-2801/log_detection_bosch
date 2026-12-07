"""Read-only access to what the agents already wrote. No parsing or detection happens here."""

import json
import os
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
NONE = "(none)"
FIELDS = ["timestamp", "severity", "service", "component", "message", "source_file",
          "source_line", "raw_message", "request_id", "instance_id", "latency_ms",
          "template_id", "template", "parse_status", "attributes"]
FILTERABLE = ("severity", "service", "component", "parse_status")
UTC_TEXT = "strftime(timestamp AT TIME ZONE 'UTC', '%Y-%m-%d %H:%M:%S.%g')"


def project_root() -> Path:
    return Path(os.environ.get("LOGPULSE_ROOT") or ROOT)


def available(root: Path) -> list[str]:
    """Datasets that have both processed records and a run summary."""
    names = [p.parent.name for p in (root / "data" / "processed").glob("*/logs.parquet")
             if (root / "reports" / "agent1" / p.parent.name / "run_summary.json").exists()]
    order = {"openstack": 0, "bgl": 1}
    return sorted(names, key=lambda n: (order.get(n, 2), n))


def _literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


class Dataset:
    def __init__(self, root: Path, name: str):
        self.root, self.name = root, name
        self.paths = {
            "Normalised records": root / "data/processed" / name / "logs.parquet",
            "Record features": root / "data/features" / name / "features.parquet",
            "DuckDB catalogue": root / "data/logpulse.duckdb",
            "Drain3 state": root / "artifacts/drain3" / name / "state.bin",
            "Rejected records": root / "data/interim" / name / "rejected.jsonl",
            "Reports": root / "reports/agent1" / name,
            "Window metrics": root / "data/processed" / name / "metrics.parquet",
            "Anomaly signals": root / "data/processed" / name / "anomalies.parquet",
            "Incidents": root / "data/processed" / name / "incidents.parquet",
        }
        self.con = duckdb.connect()
        for view, key in (("logs", "Normalised records"), ("features", "Record features")):
            self.con.execute(f"CREATE VIEW {view} AS "
                             f"SELECT * FROM read_parquet({_literal(self.paths[key])})")

    def rows(self, sql: str, params=()) -> list[dict]:
        cursor = self.con.cursor()
        try:
            cursor.execute(sql, list(params))
            names = [c[0] for c in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]
        finally:
            cursor.close()

    # ---- reports and configuration -------------------------------------------------

    def report(self, name: str) -> dict | None:
        path = self.paths["Reports"] / f"{name}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def config(self) -> tuple[dict | None, str | None]:
        """The parser configuration named by the run summary, if it is still on disk."""
        origin = (self.report("run_summary") or {}).get("config", "")
        name = origin.split("file ", 1)[1] if "file " in origin else f"{self.name}.json"
        path = self.root / "configs/parsers/approved" / name
        if not path.exists():
            return None, None
        return json.loads(path.read_text(encoding="utf-8")), name

    def rejected(self, limit: int = 100) -> list[dict]:
        path = self.paths["Rejected records"]
        if not path.exists():
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for _, line in zip(range(limit), handle)]

    def outputs(self) -> list[dict]:
        found = []
        for label, path in self.paths.items():
            files = [path] if path.is_file() else list(path.glob("*")) if path.is_dir() else []
            found.append({"output": label,
                          "location": path.relative_to(self.root).as_posix(),
                          "size_bytes": sum(f.stat().st_size for f in files) if files else None})
        return found

    # ---- records -------------------------------------------------------------------

    def counts(self, column: str, limit: int = 15) -> list[dict]:
        if column not in FILTERABLE:
            raise ValueError(column)
        return self.rows(f"SELECT coalesce({column}, '{NONE}') AS label, count(*) AS records "
                         f"FROM logs GROUP BY 1 ORDER BY records DESC, label LIMIT {int(limit)}")

    def field_fill(self) -> list[dict]:
        """How many records have a value in each canonical field."""
        selects = ", ".join(
            f"count(*) FILTER (WHERE {f} IS NOT NULL AND CAST({f} AS VARCHAR) <> '') AS {f}"
            for f in FIELDS)
        row = self.rows(f"SELECT count(*) AS total, {selects} FROM logs")[0]
        total = row.pop("total")
        return [{"field": f, "filled": n, "share": n / total if total else 0}
                for f, n in row.items()]

    def templates(self, search: str = "", limit: int = 200) -> list[dict]:
        return self.rows(
            f"""SELECT template_id, any_value(template) AS template, count(*) AS records,
                       count(*) / (SELECT count(*) FROM logs) AS share,
                       string_agg(DISTINCT coalesce(severity, '{NONE}'), ', ') AS severities
                FROM logs WHERE template_id IS NOT NULL
                  AND (? = '' OR contains(lower(template), lower(?)))
                GROUP BY template_id ORDER BY records DESC, template_id LIMIT {int(limit)}""",
            [search, search])

    def template_totals(self) -> dict:
        return self.rows(
            """SELECT count(*) AS templates,
                      count(*) FILTER (WHERE n = 1) AS single_record,
                      coalesce(sum(n) FILTER (WHERE rank <= 10), 0) / nullif(sum(n), 0) AS top10_share
               FROM (SELECT n, row_number() OVER (ORDER BY n DESC) AS rank
                     FROM (SELECT count(*) AS n FROM logs WHERE template_id IS NOT NULL
                           GROUP BY template_id))""")[0]

    def template_samples(self, template_id: str, limit: int = 8) -> list[dict]:
        return self.rows(
            f"""SELECT {UTC_TEXT} AS time_utc, severity, component, message, source_file, source_line
                FROM logs WHERE template_id = ? LIMIT {int(limit)}""", [template_id])

    def search(self, text: str = "", filters: dict | None = None, template_id: str = "",
               page: int = 1, size: int = 50) -> tuple[int, list[dict]]:
        clauses, params = [], []
        if text:
            clauses.append("contains(lower(raw_message), lower(?))")
            params.append(text)
        if template_id:
            clauses.append("template_id = ?")
            params.append(template_id.strip().upper())
        for column, values in (filters or {}).items():
            if column not in FILTERABLE:
                raise ValueError(column)
            if values:
                clauses.append(f"list_contains(?, coalesce({column}, '{NONE}'))")
                params.append(list(values))
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        total = self.rows(f"SELECT count(*) AS n FROM logs {where}", params)[0]["n"]
        records = self.rows(
            f"""SELECT {UTC_TEXT} AS time_utc, severity, service, component, message,
                       template_id, parse_status, source_file, source_line
                FROM logs {where} ORDER BY source_file, source_line
                LIMIT {int(size)} OFFSET {(max(int(page), 1) - 1) * int(size)}""", params)
        return total, records

    def record(self, source_file: str, source_line: int) -> tuple[dict | None, dict | None]:
        key = [source_file, int(source_line)]
        where = "WHERE source_file = ? AND source_line = ?"
        record = self.rows(f"SELECT * REPLACE ({UTC_TEXT} AS timestamp) FROM logs {where}", key)
        feature = self.rows(f"SELECT * FROM features {where}", key)
        return (record[0] if record else None), (feature[0] if feature else None)

    def examples(self) -> list[dict]:
        """A few records to inspect: one per severity and parse status."""
        return self.rows(
            f"""SELECT coalesce(severity, '{NONE}') AS severity, parse_status,
                       min_by(source_file, source_line) AS source_file,
                       min(source_line) AS source_line
                FROM logs GROUP BY 1, 2 ORDER BY 1, 2""")

    # ---- record-level features -----------------------------------------------------

    def feature_flags(self) -> dict:
        return self.rows(
            """SELECT count(*) AS total,
                      count(*) FILTER (WHERE is_error) AS is_error,
                      count(*) FILTER (WHERE is_warning) AS is_warning,
                      count(*) FILTER (WHERE is_critical) AS is_critical,
                      count(*) FILTER (WHERE has_request_id) AS has_request_id,
                      count(*) FILTER (WHERE has_instance_id) AS has_instance_id,
                      median(message_length) AS median_length, max(message_length) AS max_length
               FROM features""")[0]

    def message_lengths(self) -> list[dict]:
        bins = [0, 25, 50, 100, 150, 200, 300, 500]
        cases = " ".join(f"WHEN message_length < {high} THEN {i}" for i, high in enumerate(bins[1:]))
        labels = [f"{low}-{high - 1}" for low, high in zip(bins, bins[1:])] + [f"{bins[-1]}+"]
        rows = self.rows(f"SELECT CASE {cases} ELSE {len(bins) - 1} END AS bin, count(*) AS records "
                         "FROM features GROUP BY 1 ORDER BY 1")
        found = {r["bin"]: r["records"] for r in rows}
        return [{"label": label, "records": found.get(i, 0)} for i, label in enumerate(labels)]

    # ---- Agent 2: anomalies --------------------------------------------------------

    def has_anomalies(self) -> bool:
        return all(self.paths[k].exists()
                   for k in ("Window metrics", "Anomaly signals", "Incidents"))

    def _file(self, key: str) -> str:
        return f"read_parquet({_literal(self.paths[key])})"

    def agent2_report(self, name: str) -> dict | None:
        path = self.root / "reports/agent2" / self.name / f"{name}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def window_minutes(self) -> int:
        path = self.root / "configs/agent2.json"
        if not path.exists():
            return 5
        return int(json.loads(path.read_text(encoding="utf-8"))["window_minutes"])

    def anomaly_totals(self) -> dict:
        signals, incidents = self._file("Anomaly signals"), self._file("Incidents")
        return {
            "signals": self.rows(f"SELECT count(*) AS n FROM {signals}")[0]["n"],
            "detectors": self.rows(f"SELECT detector_type AS detector, count(*) AS signals "
                                   f"FROM {signals} GROUP BY 1 ORDER BY 2 DESC"),
            "severity": self.rows(f"SELECT severity AS label, count(*) AS signals "
                                  f"FROM {signals} GROUP BY 1"),
            **self.rows(f"""SELECT count(*) AS incidents,
                                   count(*) FILTER (WHERE detector_count >= 2) AS agreed,
                                   count(*) FILTER (WHERE detector_count >= 3) AS strong
                            FROM {incidents}""")[0],
        }

    def _bucket(self) -> str:
        """Days for long datasets, hours for short ones."""
        days = self.rows(f"SELECT date_diff('day', min(window_start), max(window_start)) AS d "
                         f"FROM {self._file('Window metrics')}")[0]["d"]
        return "day" if (days or 0) > 7 else "hour"

    def signal_buckets(self) -> tuple[str, list[dict]]:
        bucket = self._bucket()
        return bucket, self.rows(
            f"""SELECT date_trunc('{bucket}', window_start AT TIME ZONE 'UTC') AS time,
                       detector_type AS detector, service, count(*) AS signals
                FROM {self._file('Anomaly signals')} GROUP BY ALL ORDER BY 1""")

    def metric_services(self) -> list[str]:
        """Services, the ones with most signals first."""
        return [r["service"] for r in self.rows(
            f"""SELECT m.service, count(a.anomaly_id) AS n
                FROM (SELECT DISTINCT service FROM {self._file('Window metrics')}) m
                LEFT JOIN {self._file('Anomaly signals')} a USING (service)
                GROUP BY 1 ORDER BY n DESC, 1""")]

    def signal_days(self, service: str) -> list[dict]:
        return self.rows(
            f"""SELECT CAST(window_start AT TIME ZONE 'UTC' AS DATE) AS day, count(*) AS signals
                FROM {self._file('Anomaly signals')} WHERE service = ?
                GROUP BY 1 ORDER BY 2 DESC, 1""", [service])

    def timeline(self, service: str, day=None) -> dict:
        """Window metrics for one service: one day in detail, or everything summarised."""
        minutes = self.window_minutes()
        if day is None:
            unit = self._bucket()
            start = f"date_trunc('{unit}', window_start AT TIME ZONE 'UTC')"
            end = f"{start} + INTERVAL 1 {unit}"
            where, params = "", [service]
        else:
            start = "window_start AT TIME ZONE 'UTC'"
            end = "window_end AT TIME ZONE 'UTC'"
            where = "AND CAST(window_start AT TIME ZONE 'UTC' AS DATE) = ?"
            params = [service, day]
        metrics = self.rows(
            f"""SELECT {start} AS start, {end} AS "end", sum(log_count) AS log_count,
                       sum(error_count) AS error_count, sum(warn_count) AS warn_count,
                       max(p95_latency_ms) AS p95_latency_ms
                FROM {self._file('Window metrics')}
                WHERE service = ? AND date_diff('minute', window_start, window_end) = {minutes}
                  {where}
                GROUP BY 1, 2 ORDER BY 1""", params)
        marks = self.rows(
            f"""SELECT {start} AS time, detector_type AS detector, count(*) AS signals
                FROM {self._file('Anomaly signals')} WHERE service = ? {where}
                GROUP BY 1, 2 ORDER BY 1""", params)
        return {"metrics": metrics, "marks": marks,
                "grain": f"{minutes}-minute windows" if day is not None else f"one bar per {unit}"}

    def incidents(self, detectors: tuple = (), min_agree: int = 1, service: str = "",
                  limit: int = 200) -> list[dict]:
        clauses, params = ["detector_count >= ?"], [int(min_agree)]
        if detectors:
            clauses.append("list_has_any(detectors, ?)")
            params.append(list(detectors))
        if service:
            clauses.append("service = ?")
            params.append(service)
        return self.rows(
            f"""SELECT rank, incident_id, severity, service,
                       strftime(start AT TIME ZONE 'UTC', '%Y-%m-%d %H:%M:%S') AS start_utc,
                       round(date_diff('second', start, "end") / 60, 1) AS minutes,
                       detectors, detector_count, signal_count, anomaly_ids
                FROM {self._file('Incidents')} WHERE {' AND '.join(clauses)}
                ORDER BY rank LIMIT {int(limit)}""", params)

    def incident_signals(self, anomaly_ids: list, limit: int = 12) -> list[dict]:
        """One signal from each detector first, then the rest in time order."""
        return self.rows(
            f"""SELECT *, strftime(window_start AT TIME ZONE 'UTC', '%Y-%m-%d %H:%M:%S') AS start_utc
                FROM {self._file('Anomaly signals')} WHERE list_contains(?, anomaly_id)
                QUALIFY true
                ORDER BY row_number() OVER (PARTITION BY detector_type ORDER BY window_start),
                         window_start, detector_type
                LIMIT {int(limit)}""", [list(anomaly_ids)])

    def vm_durations(self) -> list[dict]:
        """First-to-last time of every VM instance, with whether the timing detector flagged it."""
        return self.rows(
            f"""SELECT v.*, a.entity_id IS NOT NULL AS flagged
                FROM (SELECT instance_id, min(source_file) AS source_file, count(*) AS events,
                             epoch(max(timestamp) - min(timestamp)) AS seconds
                      FROM logs WHERE instance_id IS NOT NULL GROUP BY 1) v
                LEFT JOIN (SELECT DISTINCT entity_id FROM {self._file('Anomaly signals')}
                           WHERE detector_type = 'timing') a ON a.entity_id = v.instance_id
                ORDER BY seconds DESC""")

    def vm_flagged(self) -> list[dict]:
        return self.rows(
            f"""SELECT entity_id AS instance_id, severity, round(score, 1) AS score,
                       round(observed_value, 1) AS step_seconds,
                       round(baseline_value, 1) AS healthy_seconds,
                       split_part(evidence_refs[1], ':', 1) AS source_file
                FROM {self._file('Anomaly signals')} WHERE detector_type = 'timing'
                ORDER BY score DESC""")

    def vm_steps(self, instance_id: str) -> list[dict]:
        """Each step of one VM beside the median for the same step across all VMs."""
        return self.rows(
            """WITH steps AS (
                   SELECT instance_id, template_id, template,
                          lag(template_id) OVER w AS previous,
                          epoch(timestamp - lag(timestamp) OVER w) AS seconds,
                          row_number() OVER w AS position
                   FROM logs WHERE instance_id IS NOT NULL
                   WINDOW w AS (PARTITION BY instance_id ORDER BY timestamp, source_line)),
               typical AS (
                   SELECT previous, template_id, median(seconds) AS median_seconds
                   FROM steps WHERE previous IS NOT NULL GROUP BY 1, 2)
               SELECT position, regexp_replace(template, '^\\[instance: <UUID>\\] ', '') AS step,
                      seconds, median_seconds
               FROM steps JOIN typical USING (previous, template_id)
               WHERE instance_id = ? ORDER BY position""", [instance_id])
