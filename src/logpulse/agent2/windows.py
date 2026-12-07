"""Window tables built from Agent 1's logs.parquet, and the fit/calibrate/test split."""

from pathlib import Path

import pyarrow as pa

from ..agent1.storage import connect, literal

ERRORS = "('ERROR', 'CRITICAL', 'FATAL')"

METRIC_SCHEMA = pa.schema([
    ("window_start", pa.timestamp("us", tz="UTC")), ("window_end", pa.timestamp("us", tz="UTC")),
    ("service", pa.string()), ("log_count", pa.int64()), ("error_count", pa.int64()),
    ("warn_count", pa.int64()), ("restart_count", pa.int64()), ("slow_count", pa.int64()),
    ("timeout_count", pa.int64()), ("error_rate", pa.float64()),
    ("p50_latency_ms", pa.float64()), ("p95_latency_ms", pa.float64()),
])


def open_logs(logs: Path):
    """A DuckDB connection with a `logs` view. `series` is the service, else the component."""
    con = connect()
    con.execute(f"""CREATE VIEW logs AS
        SELECT *, coalesce(service, component, 'unknown') AS series
        FROM read_parquet({literal(logs)})""")
    return con


def fetch(con, sql: str, params=()) -> list[dict]:
    cursor = con.execute(sql, list(params))
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def split_sql(con, dataset: str, settings: dict, column: str) -> str:
    """SQL expression giving 'fit', 'calibrate' or 'test' for a window or record.

    A dataset may name reference files known to be healthy. Otherwise the split is
    chronological by record count.
    """
    named = settings.get("datasets", {}).get(dataset)
    if named:
        def quoted(names):
            return ", ".join("'" + n.replace("'", "''") + "'" for n in names)
        return (f"CASE WHEN source_file IN ({quoted(named['fit_files'])}) THEN 'fit' "
                f"WHEN source_file IN ({quoted(named['calibrate_files'])}) THEN 'calibrate' "
                "ELSE 'test' END")
    first = settings["fit_fraction"]
    second = first + settings["calibrate_fraction"]
    low, high = con.execute(
        f"SELECT quantile_disc(timestamp, {first}), quantile_disc(timestamp, {second}) "
        "FROM logs").fetchone()
    return (f"CASE WHEN {column} < TIMESTAMPTZ '{low.isoformat()}' THEN 'fit' "
            f"WHEN {column} < TIMESTAMPTZ '{high.isoformat()}' THEN 'calibrate' ELSE 'test' END")


def window_rows(con, minutes: int, settings: dict, split: str | None = None) -> list[dict]:
    """One row per non-empty (series, window), in series and time order."""
    bucket = f"time_bucket(to_minutes({int(minutes)}), timestamp)"
    # `split` may refer to source_file or to window_start, so it is applied after grouping.
    sql = f"""
        SELECT *, {split or "'test'"} AS split FROM (
            SELECT {bucket} AS window_start,
                   {bucket} + to_minutes({int(minutes)}) AS window_end,
                   series AS service,
                   min(source_file) AS source_file,
                   count(*) AS log_count,
                   count(*) FILTER (WHERE severity IN {ERRORS}) AS error_count,
                   count(*) FILTER (WHERE severity = 'WARNING') AS warn_count,
                   count(*) FILTER (WHERE severity IN ('CRITICAL', 'FATAL')) AS critical_count,
                   count(*) FILTER (WHERE regexp_matches(message, ?)) AS restart_count,
                   count(*) FILTER (WHERE latency_ms > ?) AS slow_count,
                   count(*) FILTER (WHERE regexp_matches(message, ?)) AS timeout_count,
                   count(*) FILTER (WHERE severity IN {ERRORS}) / count(*) AS error_rate,
                   quantile_cont(latency_ms, 0.5) AS p50_latency_ms,
                   quantile_cont(latency_ms, 0.95) AS p95_latency_ms,
                   count(DISTINCT template_id) AS template_count
            FROM logs GROUP BY ALL)
        ORDER BY service, window_start"""
    return fetch(con, sql, [settings["restart_regex"], settings["slow_latency_ms"],
                            settings["timeout_regex"]])


def metrics_table(con, settings: dict) -> pa.Table:
    """The WindowMetric contract, for every configured window size."""
    rows = []
    for minutes in settings["metrics_window_minutes"]:
        rows += window_rows(con, minutes, settings)
    return pa.Table.from_pylist([{n: r[n] for n in METRIC_SCHEMA.names} for r in rows],
                                schema=METRIC_SCHEMA)
