"""Check Agent 1's stored outputs against the raw files, without using its parser.

    python scripts/verify_outputs.py openstack bgl
"""

import re
import sys
from collections import Counter
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
BGL_SEVERITY = {"INFO": "INFO", "WARNING": "WARNING", "SEVERE": "ERROR", "ERROR": "ERROR",
                "FATAL": "FATAL", "FAILURE": "FATAL"}


def openstack_severity(line):
    match = re.match(r"\S+ \d{4}-\d\d-\d\d \S+ \d+ ([A-Z]+) ", line)
    return match[1] if match else "none"


def bgl_severity(line):
    parts = line.rstrip("\r\n").split(" ", 9)
    if len(parts) > 8 and re.fullmatch("[A-Z_]+", parts[6]):
        return BGL_SEVERITY.get(parts[8], "none")
    return "none"


DATASETS = {"openstack": ("openstack_*.log", openstack_severity), "bgl": ("BGL.log", bgl_severity)}


def main():
    failures = []

    def check(name, actual, expected):
        ok = actual == expected
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {actual}" + ("" if ok else f" != {expected}"))
        if not ok:
            failures.append(name)

    for dataset in sys.argv[1:] or list(DATASETS):
        pattern, severity_of = DATASETS[dataset]
        print(f"=== {dataset}")
        raw = Counter()
        for path in sorted((ROOT / "data/raw" / dataset).glob(pattern)):
            with open(path, encoding="utf-8", errors="replace") as handle:
                raw.update(severity_of(line) for line in handle)

        logs = (ROOT / "data/processed" / dataset / "logs.parquet").as_posix()
        features = (ROOT / "data/features" / dataset / "features.parquet").as_posix()
        rejected = ROOT / "data/interim" / dataset / "rejected.jsonl"
        con = duckdb.connect()

        def one(sql):
            return con.execute(sql).fetchone()[0]

        rows = one(f"SELECT count(*) FROM '{logs}'")
        with open(rejected, encoding="utf-8") as handle:
            check("stored + rejected = raw records", rows + sum(1 for _ in handle), sum(raw.values()))
        check("null timestamps", one(f"SELECT count(*) FROM '{logs}' WHERE timestamp IS NULL"), 0)
        stored = dict(con.execute(
            f"SELECT coalesce(severity, 'none'), count(*) FROM '{logs}' GROUP BY 1").fetchall())
        check("severity counts", stored, dict(raw))
        check("duplicate record keys", one(
            f"SELECT count(*) - count(DISTINCT (source_file, source_line)) FROM '{logs}'"), 0)
        check("feature rows", one(f"SELECT count(*) FROM '{features}'"), rows)
        check("messages without a template", one(
            f"SELECT count(*) FROM '{logs}' WHERE message <> '' AND template IS NULL"), 0)

        if dataset == "bgl":
            epoch = "json_extract_string(attributes, '$.epoch')"
            check("records over 2s from their epoch column", one(
                f"SELECT count(*) FROM '{logs}' "
                f"WHERE abs(epoch(timestamp) - CAST({epoch} AS BIGINT)) > 2"), 0)
            # With the label removed, the stored line must begin with the epoch column.
            check("raw_message values still carrying the label", one(
                f"SELECT count(*) FROM '{logs}' WHERE split_part(raw_message, ' ', 1) <> {epoch}"), 0)
        print("templates:", one(f"SELECT count(DISTINCT template_id) FROM '{logs}'"),
              "| partial records:", one(
                  f"SELECT count(*) FROM '{logs}' WHERE parse_status = 'partial'"))
        con.close()

    print("FAILED: " + ", ".join(failures) if failures else "All checks passed.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
