"""Compare Agent 1's sample output with Loghub's reference parse of the same lines.

    python -m logpulse.cli run --input OpenStack_2k.log.txt --dataset openstack_sample \
        --config configs/parsers/approved/openstack.json
    python scripts/evaluate_reference.py
"""

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "OpenStack_2k.log_structured.csv"
OUTPUT = ROOT / "data" / "processed" / "openstack_sample" / "logs.parquet"


def main():
    with open(REFERENCE, encoding="utf-8", newline="") as handle:
        expected = {int(row["LineId"]): row for row in csv.DictReader(handle)}
    actual = {row["source_line"]: row for row in pq.read_table(OUTPUT).to_pylist()}

    correct = defaultdict(int)
    ours, theirs = defaultdict(set), defaultdict(set)
    for line, want in expected.items():
        got = actual.get(line)
        if got is None:
            continue
        extra = json.loads(got["attributes"] or "{}")
        stamp = datetime.fromisoformat(f"{want['Date']} {want['Time']}").replace(tzinfo=timezone.utc)
        correct["timestamp"] += got["timestamp"] == stamp
        correct["severity"] += got["severity"] == want["Level"]
        correct["service"] += want["Logrecord"].startswith(got["service"] + ".log")
        correct["component"] += got["component"] == want["Component"]
        correct["process id"] += extra.get("pid") == want["Pid"]
        correct["request context"] += extra.get("context") == want["ADDR"]
        correct["message"] += got["message"] == want["Content"]
        ours[got["template_id"]].add(line)
        theirs[want["EventId"]].add(line)

    total = len(expected)
    print(f"records: reference={total} parsed={len(actual)}")
    for field, n in correct.items():
        print(f"{field:16} {n}/{total} ({n / total:.2%})")
    # Grouping accuracy: a line counts only if its whole group matches the reference group.
    reference_groups = {frozenset(g) for g in theirs.values()}
    grouped = sum(len(g) for g in ours.values() if frozenset(g) in reference_groups)
    print(f"templates: reference={len(theirs)} drain3={len(ours)} "
          f"grouping accuracy={grouped / total:.2%}")
    if min(correct.values()) < total:
        sys.exit(1)


if __name__ == "__main__":
    main()
