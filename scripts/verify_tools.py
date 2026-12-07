"""Cross-check the tools against counts taken directly from the raw log files.

    python scripts/verify_tools.py
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.agents.tools import PROCESSED_DIR, LogTools  # noqa: E402

failures = []


def check(name, tool_value, raw_value):
    ok = tool_value == raw_value
    print(f"{'PASS' if ok else 'FAIL'}  {name}: tool={tool_value} raw={raw_value}")
    if not ok:
        failures.append(name)


def raw_counts(paths, level_of, service_of):
    lines, levels, services = 0, Counter(), Counter()
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                level, service = level_of(line), service_of(line)
                if level is None:
                    continue
                lines += 1
                levels[level] += 1
                services[service] += 1
    return lines, levels, services


def openstack_level(line):
    match = re.match(r"\S+ \d{4}-\d\d-\d\d \S+ \d+ ([A-Z]+) ", line)
    return match[1] if match else None


def bgl_level(line):
    parts = line.split(" ", 9)
    if len(parts) < 9:
        return None
    level = parts[8].strip()
    return level if level in {"INFO", "WARNING", "SEVERE", "ERROR", "FATAL", "FAILURE"} else "UNKNOWN"


DATASETS = {
    "openstack": (sorted((ROOT / "data/raw/openstack").glob("openstack_*.log")),
                  openstack_level, lambda l: l.split(".log", 1)[0]),
    "bgl": ([ROOT / "data/raw/bgl/BGL.log"], bgl_level,
            lambda l: (l.split(" ", 9) + [""] * 8)[7] or "UNKNOWN"),
}

for name, (paths, level_of, service_of) in DATASETS.items():
    print(f"\n=== {name}")
    tools = LogTools(PROCESSED_DIR / name)
    lines, levels, services = raw_counts(paths, level_of, service_of)
    overview = tools.get_dataset_overview()
    check("total lines", overview["total_lines"], lines)
    check("null timestamps", overview["null_timestamps"], 0)
    check("level counts", overview["levels"], dict(levels))

    top = services.most_common(1)[0][0]
    for size in (1, 5):
        summary = tools.get_service_metrics(top, window_minutes=size)["summary"]
        check(f"{top} lines across {size}m windows", summary["log_count"], services[top])
    check(f"{top} search total", tools.search_logs(service=top)["total_matches"], services[top])
    check(f"{top} template total", tools.get_top_templates(top)["matching_lines"], services[top])

    print("\nOverview:", json.dumps(overview)[:1500])
    print("\nTop templates:")
    for row in tools.get_top_templates(limit=5)["templates"]:
        print(f"  {row['share']:>6.1%}  {row['template'][:110]}")

print("\nFAILED: " + ", ".join(failures) if failures else "\nAll checks passed.")
sys.exit(1 if failures else 0)
