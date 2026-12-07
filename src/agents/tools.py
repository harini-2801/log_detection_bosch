"""Deterministic, read-only query tools for the Log Analysis Agent (Member 4, Milestone 1).

Every number the agent reports should come from one of these four functions:

    get_dataset_overview()
    get_service_metrics(service, start, end)
    get_top_templates(service, level)
    search_logs(service, level, start, end, keyword, limit)

Each returns a small JSON-serialisable dict. Bad input returns {"error": ...}
instead of an empty result, so the agent cannot mistake a typo in a service
name for "nothing went wrong".

The dataset is chosen with the LOGPULSE_DATASET environment variable
("openstack" by default, or "bgl"), or by creating LogTools(<folder>).
"""

import os
from datetime import datetime
from pathlib import Path

import duckdb

from src.schemas.contracts import ERROR_LEVELS

PROCESSED_DIR = Path(__file__).resolve().parents[2] / "data" / "processed"

# Hard limits keep tool output small enough to fit in an LLM prompt.
MAX_ROWS = 100
MAX_TEXT = 400


def _clip(text):
    if text is None or len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT] + "...[truncated]"


def _iso(value):
    return value.isoformat(sep=" ") if value is not None else None


def _clamp(limit):
    return max(1, min(int(limit), MAX_ROWS))


def _parse_time(value, name):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must look like 'YYYY-MM-DD HH:MM:SS', got {value!r}")
    if parsed.tzinfo is not None:
        raise ValueError(f"{name} must not include a timezone; log timestamps have none")
    return parsed


def _where(conditions):
    """Build a WHERE clause from (sql, value) pairs, skipping unset values."""
    active = [(sql, value) for sql, value in conditions if value is not None]
    if not active:
        return "", []
    return "WHERE " + " AND ".join(sql for sql, _ in active), [value for _, value in active]


class LogTools:
    def __init__(self, data_dir):
        data_dir = Path(data_dir)
        logs = data_dir / "logs.parquet"
        metrics = data_dir / "metrics.parquet"
        for path in (logs, metrics):
            if not path.exists():
                raise FileNotFoundError(f"{path} not found; build the processed data first")
        # In-memory database with views over the files: nothing on disk is ever written.
        self._con = duckdb.connect()
        self._con.read_parquet(str(logs)).create_view("logs")
        self._con.read_parquet(str(metrics)).create_view("metrics")

    def close(self):
        self._con.close()

    def _rows(self, sql, params=()):
        # A cursor per query, so concurrent API requests do not share state.
        cursor = self._con.cursor()
        try:
            cursor.execute(sql, list(params))
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def _services(self):
        return [r["service"] for r in self._rows("SELECT DISTINCT service FROM logs ORDER BY 1")]

    def _check_service(self, service):
        if service is not None and service not in (known := self._services()):
            raise ValueError(f"unknown service {service!r}; available: {known}")

    def get_dataset_overview(self):
        """Size, time range, services, levels and event counts for the whole dataset."""
        totals = self._rows(
            """SELECT count(*) AS total_lines,
                      min(timestamp) AS first_timestamp,
                      max(timestamp) AS last_timestamp,
                      count(*) - count(timestamp) AS null_timestamps,
                      count(DISTINCT template_id) AS unique_templates,
                      count(correlation_id) AS lines_with_correlation_id,
                      count(latency_ms) AS lines_with_latency
               FROM logs"""
        )[0]
        totals["first_timestamp"] = _iso(totals["first_timestamp"])
        totals["last_timestamp"] = _iso(totals["last_timestamp"])

        services = self._rows(
            """SELECT service, count(*) AS log_count,
                      count(*) FILTER (WHERE list_contains(?, level)) AS error_count
               FROM logs GROUP BY service ORDER BY log_count DESC, service"""
            , [list(ERROR_LEVELS)])

        def counts(column):
            rows = self._rows(
                f"SELECT {column} AS k, count(*) AS n FROM logs GROUP BY 1 ORDER BY n DESC, k"
            )
            return {r["k"]: r["n"] for r in rows}

        return {
            **totals,
            "service_count": len(services),
            "services": services[:MAX_ROWS],
            "levels": counts("level"),
            "event_tags": counts("event_tag"),
        }

    def get_service_metrics(self, service, start=None, end=None, window_minutes=1, limit=30):
        """Windowed metrics for one service.

        `summary` covers every window in the range. `windows` holds at most
        `limit` of them: those with the most errors, shown in time order.
        """
        try:
            self._check_service(service)
            start_ts, end_ts = _parse_time(start, "start"), _parse_time(end, "end")
            window_minutes = int(window_minutes)
            limit = _clamp(limit)
        except ValueError as exc:
            return {"error": str(exc)}

        sizes = [r["m"] for r in self._rows(
            "SELECT DISTINCT date_diff('minute', window_start, window_end) AS m "
            "FROM metrics ORDER BY 1")]
        if window_minutes not in sizes:
            return {"error": f"no {window_minutes}-minute windows; available sizes: {sizes}"}

        # A window is included when it overlaps the requested [start, end) range.
        where, params = _where([
            ("service = ?", service),
            ("date_diff('minute', window_start, window_end) = ?", window_minutes),
            ("window_end > ?", start_ts),
            ("window_start < ?", end_ts),
        ])
        summary = self._rows(
            f"""SELECT count(*) AS window_count,
                       coalesce(sum(log_count), 0)::BIGINT AS log_count,
                       coalesce(sum(error_count), 0)::BIGINT AS error_count,
                       coalesce(sum(warn_count), 0)::BIGINT AS warn_count,
                       coalesce(sum(restart_count), 0)::BIGINT AS restart_count,
                       coalesce(sum(slow_count), 0)::BIGINT AS slow_count,
                       coalesce(sum(timeout_count), 0)::BIGINT AS timeout_count,
                       round(sum(error_count) / nullif(sum(log_count), 0), 4) AS error_rate,
                       round(max(p95_latency_ms), 1) AS worst_window_p95_latency_ms
                FROM metrics {where}""", params)[0]

        windows = self._rows(
            f"""SELECT window_start, log_count, error_count, warn_count, restart_count,
                       slow_count, timeout_count, round(error_rate, 4) AS error_rate,
                       round(p50_latency_ms, 1) AS p50_latency_ms,
                       round(p95_latency_ms, 1) AS p95_latency_ms
                FROM metrics {where}
                ORDER BY error_count DESC, p95_latency_ms DESC NULLS LAST, window_start
                LIMIT {limit}""", params)
        windows.sort(key=lambda w: w["window_start"])
        for window in windows:
            window["window_start"] = _iso(window["window_start"])

        return {
            "service": service,
            "window_minutes": window_minutes,
            "summary": summary,
            "windows": windows,
            "truncated": summary["window_count"] > len(windows),
        }

    def get_top_templates(self, service=None, level=None, limit=10):
        """Most frequent message templates, each with one real example line."""
        try:
            self._check_service(service)
            limit = _clamp(limit)
        except ValueError as exc:
            return {"error": str(exc)}

        where, params = _where([
            ("service = ?", service),
            ("level = ?", level.upper() if level else None),
        ])
        total = self._rows(f"SELECT count(*) AS n FROM logs {where}", params)[0]["n"]
        rows = self._rows(
            f"""SELECT template_id, any_value(template) AS template, count(*) AS count,
                       min(timestamp) AS first_seen, max(timestamp) AS last_seen,
                       arg_min(raw_line, timestamp) AS example
                FROM logs {where}
                GROUP BY template_id
                ORDER BY count DESC, template_id
                LIMIT {limit}""", params)
        for row in rows:
            row["share"] = round(row["count"] / total, 4)
            row["first_seen"] = _iso(row["first_seen"])
            row["last_seen"] = _iso(row["last_seen"])
            row["template"] = _clip(row["template"])
            row["example"] = _clip(row["example"])

        return {"service": service, "level": level, "matching_lines": total, "templates": rows}

    def search_logs(self, service=None, level=None, start=None, end=None, keyword=None, limit=20):
        """Raw log lines in time order. `keyword` is a case-insensitive substring."""
        try:
            self._check_service(service)
            start_ts, end_ts = _parse_time(start, "start"), _parse_time(end, "end")
            limit = _clamp(limit)
        except ValueError as exc:
            return {"error": str(exc)}

        where, params = _where([
            ("service = ?", service),
            ("level = ?", level.upper() if level else None),
            ("timestamp >= ?", start_ts),
            ("timestamp < ?", end_ts),
            ("contains(lower(raw_line), lower(?))", keyword or None),
        ])
        total = self._rows(f"SELECT count(*) AS n FROM logs {where}", params)[0]["n"]
        rows = self._rows(
            f"""SELECT timestamp, service, level, event_tag, correlation_id, resource_id,
                       latency_ms, template_id, raw_line
                FROM logs {where}
                ORDER BY timestamp, raw_line
                LIMIT {limit}""", params)
        for row in rows:
            row["timestamp"] = _iso(row["timestamp"])
            row["raw_line"] = _clip(row["raw_line"])

        return {"total_matches": total, "returned": len(rows),
                "truncated": total > len(rows), "records": rows}


_default = {}


def _tools():
    dataset = os.environ.get("LOGPULSE_DATASET", "openstack")
    if dataset not in _default:
        _default[dataset] = LogTools(PROCESSED_DIR / dataset)
    return _default[dataset]


def get_dataset_overview():
    return _tools().get_dataset_overview()


def get_service_metrics(service, start=None, end=None, window_minutes=1, limit=30):
    return _tools().get_service_metrics(service, start, end, window_minutes, limit)


def get_top_templates(service=None, level=None, limit=10):
    return _tools().get_top_templates(service, level, limit)


def search_logs(service=None, level=None, start=None, end=None, keyword=None, limit=20):
    return _tools().search_logs(service, level, start, end, keyword, limit)
