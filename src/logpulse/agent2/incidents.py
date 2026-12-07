"""Group signals that are close in time for one service, so a problem is reported once.

Agreement between detectors ranks an incident: it is evidence, not a probability.
"""

import hashlib
from datetime import timedelta

import pyarrow as pa

RANK = {"low": 1, "medium": 2, "high": 3}

INCIDENT_SCHEMA = pa.schema([
    ("incident_id", pa.string()), ("rank", pa.int64()), ("service", pa.string()),
    ("start", pa.timestamp("us", tz="UTC")), ("end", pa.timestamp("us", tz="UTC")),
    ("severity", pa.string()), ("detectors", pa.list_(pa.string())),
    ("detector_count", pa.int64()), ("signal_count", pa.int64()),
    ("anomaly_ids", pa.list_(pa.string())),
])


def group(signals: list[dict], gap_minutes: float) -> list[dict]:
    """Signals of one service join an incident if they start within the gap of its end."""
    gap = timedelta(minutes=gap_minutes)
    incidents = []
    current = None
    for s in sorted(signals, key=lambda s: (s["service"], s["window_start"], s["anomaly_id"])):
        if (current is None or s["service"] != current["service"]
                or s["window_start"] > current["end"] + gap):
            current = {"service": s["service"], "start": s["window_start"],
                       "end": s["window_end"], "signals": []}
            incidents.append(current)
        current["end"] = max(current["end"], s["window_end"])
        current["signals"].append(s)

    for item in incidents:
        members = item.pop("signals")
        item["detectors"] = sorted({s["detector_type"] for s in members})
        item["detector_count"] = len(item["detectors"])
        item["signal_count"] = len(members)
        item["severity"] = max((s["severity"] for s in members), key=RANK.__getitem__)
        item["anomaly_ids"] = [s["anomaly_id"] for s in members]
        key = f"{item['service']}|{item['start']}"
        item["incident_id"] = hashlib.sha1(key.encode()).hexdigest()[:12]

    incidents.sort(key=lambda i: (-i["detector_count"], -RANK[i["severity"]],
                                  -i["signal_count"], i["start"], i["service"]))
    for position, item in enumerate(incidents, 1):
        item["rank"] = position
    return incidents
