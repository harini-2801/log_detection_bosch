"""STAND-IN data builder so Member 4's tools can run on real logs today.

This is NOT Member 1's parser (no Drain3; templates come from simple masking)
and NOT Member 2's metrics. Replace its output with theirs when they land.

    python scripts/build_dev_data.py openstack
    python scripts/build_dev_data.py bgl
"""

import hashlib
import re
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.schemas.contracts import ERROR_LEVELS, WARN_LEVELS  # noqa: E402

SCHEMA = pa.schema([
    ("timestamp", pa.timestamp("us")), ("service", pa.string()), ("level", pa.string()),
    ("correlation_id", pa.string()), ("resource_id", pa.string()),
    ("latency_ms", pa.float64()), ("event_tag", pa.string()), ("template_id", pa.string()),
    ("template", pa.string()), ("message", pa.string()), ("raw_line", pa.string()),
])

OPENSTACK_LINE = re.compile(
    r"^(?P<file>\S+) (?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+) (?P<pid>\d+) "
    r"(?P<level>[A-Z]+) (?P<component>\S+)(?: \[(?P<context>[^\]]*)\])?(?: (?P<message>.*))?$")
REQUEST_ID = re.compile(r"req-[0-9a-f-]{36}")
INSTANCE_ID = re.compile(r"\[instance: ([0-9a-f-]{36})\]")
HTTP_TIME = re.compile(r"\btime: (\d+\.\d+)")
TIMEOUT = re.compile(r"timed out|time-?out|connection (refused|reset)", re.I)
RESTART = re.compile(r"\b(reboot|restart|spawned successfully)", re.I)
MASKS = [
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<UUID>"),
    (re.compile(r"\b(\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"\b(0x[0-9a-fA-F]+|[0-9a-f]{32})\b"), "<HEX>"),
    (re.compile(r"\d+(\.\d+)?"), "<NUM>"),
]
BGL_LEVELS = {"INFO", "WARNING", "SEVERE", "ERROR", "FATAL", "FAILURE"}
SLOW_MS = 1000.0


def record(ts, service, level, message, raw_line, correlation_id=None,
           resource_id=None, latency_ms=None):
    template = message
    for pattern, token in MASKS:
        template = pattern.sub(token, template)
    if level in ERROR_LEVELS:
        tag = "error"
    elif TIMEOUT.search(message):
        tag = "timeout"
    elif RESTART.search(message):
        tag = "restart"
    elif latency_ms is not None and latency_ms > SLOW_MS:
        tag = "slow"
    elif level in WARN_LEVELS:
        tag = "warn"
    else:
        tag = "normal"
    template_id = "T" + hashlib.md5(template.encode()).hexdigest()[:8]
    return (ts, service, level, correlation_id, resource_id, latency_ms, tag,
            template_id, template, message, raw_line)


def parse_openstack(line):
    match = OPENSTACK_LINE.match(line)
    if not match:
        return None
    message = match["message"] or ""  # some ERROR lines end after the component
    request = REQUEST_ID.search(match["context"] or "")
    instance = INSTANCE_ID.search(message)
    latency = HTTP_TIME.search(message)
    return record(
        datetime.fromisoformat(match["ts"]),
        match["file"].split(".log")[0],  # nova-api, nova-compute, ...
        match["level"], message, line,
        correlation_id=request.group(0) if request else None,
        resource_id=instance.group(1) if instance else match["pid"],
        latency_ms=float(latency.group(1)) * 1000 if latency else None)


def parse_bgl(line):
    # label epoch date node time node type component level message
    parts = line.split(" ", 9)
    if len(parts) < 9:
        return None
    try:
        ts = datetime.strptime(parts[4], "%Y-%m-%d-%H.%M.%S.%f")
    except ValueError:
        return None
    level = parts[8] if parts[8] in BGL_LEVELS else "UNKNOWN"
    # parts[0] is the ground-truth anomaly label. Drop it, or the agent could read the answer.
    return record(ts, parts[7] or "UNKNOWN", level, parts[9] if len(parts) > 9 else "",
                  line.split(" ", 1)[1], resource_id=parts[3])


def write_logs(sources, parse, out_path, chunk=200_000):
    written = skipped = 0
    rows = []
    with pq.ParquetWriter(out_path, SCHEMA) as writer:
        def flush():
            columns = list(zip(*rows))
            writer.write_table(pa.table(
                [pa.array(c, type=f.type) for c, f in zip(columns, SCHEMA)], schema=SCHEMA))
            rows.clear()

        for source in sources:
            with open(source, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    parsed = parse(line.rstrip("\r\n"))
                    if parsed is None:
                        skipped += 1
                        continue
                    rows.append(parsed)
                    written += 1
                    if len(rows) >= chunk:
                        flush()
        if rows:
            flush()
    print(f"logs: {written} parsed, {skipped} skipped")


def write_metrics(logs_path, out_path):
    con = duckdb.connect()
    con.read_parquet(str(logs_path)).create_view("logs")
    errors = ", ".join(f"'{level}'" for level in ERROR_LEVELS)
    warns = ", ".join(f"'{level}'" for level in WARN_LEVELS)
    selects = [f"""
        SELECT time_bucket(INTERVAL {m} MINUTE, timestamp) AS window_start,
               time_bucket(INTERVAL {m} MINUTE, timestamp) + INTERVAL {m} MINUTE AS window_end,
               service,
               count(*) AS log_count,
               count(*) FILTER (WHERE level IN ({errors})) AS error_count,
               count(*) FILTER (WHERE level IN ({warns})) AS warn_count,
               count(*) FILTER (WHERE event_tag = 'restart') AS restart_count,
               count(*) FILTER (WHERE event_tag = 'slow') AS slow_count,
               count(*) FILTER (WHERE event_tag = 'timeout') AS timeout_count,
               count(*) FILTER (WHERE level IN ({errors})) / count(*) AS error_rate,
               quantile_cont(latency_ms, 0.5) AS p50_latency_ms,
               quantile_cont(latency_ms, 0.95) AS p95_latency_ms
        FROM logs GROUP BY ALL""" for m in (1, 5)]
    table = con.sql(" UNION ALL ".join(selects) + " ORDER BY window_start, service").arrow()
    if isinstance(table, pa.RecordBatchReader):
        table = table.read_all()
    pq.write_table(table, out_path)
    print(f"metrics: {table.num_rows} windows (1 and 5 minute)")


def main():
    dataset = sys.argv[1] if len(sys.argv) > 1 else "openstack"
    raw = ROOT / "data" / "raw" / dataset
    if dataset == "openstack":
        sources, parse = sorted(raw.glob("openstack_*.log")), parse_openstack
    elif dataset == "bgl":
        sources, parse = [raw / "BGL.log"], parse_bgl
    else:
        sys.exit("dataset must be 'openstack' or 'bgl'")
    if not sources or not all(s.exists() for s in sources):
        sys.exit(f"raw logs not found in {raw}")

    out = ROOT / "data" / "processed" / dataset
    out.mkdir(parents=True, exist_ok=True)
    write_logs(sources, parse, out / "logs.parquet")
    write_metrics(out / "logs.parquet", out / "metrics.parquet")


if __name__ == "__main__":
    main()
