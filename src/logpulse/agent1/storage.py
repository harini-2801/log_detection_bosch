"""Parquet files are the stored data; DuckDB holds views over them for querying."""

from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

SCHEMA = pa.schema([
    ("timestamp", pa.timestamp("us", tz="UTC")), ("severity", pa.string()),
    ("service", pa.string()), ("component", pa.string()), ("message", pa.string()),
    ("source_file", pa.string()), ("source_line", pa.int64()), ("raw_message", pa.string()),
    ("request_id", pa.string()), ("instance_id", pa.string()), ("latency_ms", pa.float64()),
    ("template_id", pa.string()), ("template", pa.string()), ("parse_status", pa.string()),
    ("attributes", pa.string()),
])


class BatchWriter:
    def __init__(self, path: Path, batch_size: int = 100_000):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.writer = pq.ParquetWriter(path, SCHEMA)
        self.batch_size, self.rows, self.count = batch_size, [], 0

    def add(self, record: dict):
        self.rows.append(record)
        self.count += 1
        if len(self.rows) >= self.batch_size:
            self._flush()

    def _flush(self):
        if self.rows:
            self.writer.write_table(pa.Table.from_pylist(self.rows, schema=SCHEMA))
            self.rows = []

    def close(self):
        self._flush()
        self.writer.close()


def connect(database: str = ":memory:") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(database)
    con.execute("SET TimeZone = 'UTC'")
    return con


def literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def publish_logs(parsed: Path, templates: dict, out: Path):
    """Attach the final template text and write the processed log file atomically."""
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(".tmp")
    con = connect()
    con.register("t", pa.table({"id": pa.array(list(templates), pa.string()),
                                "text": pa.array(list(templates.values()), pa.string())}))
    con.execute(f"""COPY (SELECT l.* REPLACE (t.text AS template)
                          FROM read_parquet({literal(parsed)}) l
                          LEFT JOIN t ON l.template_id = t.id)
                    TO {literal(temporary)} (FORMAT parquet)""")
    con.close()
    temporary.replace(out)


def register_views(database: Path, dataset: str, logs: Path, features: Path):
    """Expose a dataset as <dataset>.logs and <dataset>.features."""
    database.parent.mkdir(parents=True, exist_ok=True)
    con = connect(str(database))
    con.execute(f'CREATE SCHEMA IF NOT EXISTS "{dataset}"')
    for name, path in (("logs", logs), ("features", features)):
        con.execute(f'CREATE OR REPLACE VIEW "{dataset}".{name} AS '
                    f"SELECT * FROM read_parquet({literal(path.resolve())})")
    con.close()
