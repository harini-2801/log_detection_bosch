"""Read-only access to what Agent 1 already wrote. No parsing or processing happens here."""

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
