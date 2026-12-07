"""Turn extracted strings into canonical records. Missing values stay missing."""

import json
import math
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .parsing import Extraction

SEVERITIES = ("TRACE", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "FATAL")


class Normalizer:
    def __init__(self, config: dict):
        self.format = config["timestamp"]["format"]
        self.zone = ZoneInfo(config["timestamp"]["timezone"])
        self.epoch_hint = config["timestamp"].get("epoch_hint")
        self.severity_map = {k.upper(): v for k, v in config.get("severity_map", {}).items()}
        self.latency_scale = {"s": 1000.0, "ms": 1.0}.get(config.get("latency_unit"))
        self.fields = config["fields"]

    def timestamp(self, value: str, epoch_hint=None) -> tuple[datetime, bool]:
        """Return (aware UTC datetime, ambiguous), or raise ValueError.

        A local time repeated when clocks go back is settled by `epoch_hint`. Without a
        usable hint the earlier instant is taken and `ambiguous` is True.
        """
        try:
            if self.format == "epoch_seconds":
                return datetime.fromtimestamp(float(value), timezone.utc), False
            parsed = (datetime.fromisoformat(value) if self.format == "iso8601"
                      else datetime.strptime(value, self.format))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc), False
            local = parsed.replace(tzinfo=self.zone)
            first = local.astimezone(timezone.utc)
            second = local.replace(fold=1).astimezone(timezone.utc)
        except (OverflowError, OSError) as exc:
            raise ValueError(str(exc)) from exc
        if second <= first:  # not a repeated time
            return first, False
        try:
            target = float(epoch_hint)
        except (TypeError, ValueError):
            return first, True
        return min((first, second), key=lambda t: abs(t.timestamp() - target)), False

    def severity(self, value):
        if value is None:
            return None
        key = value.strip().upper()
        return self.severity_map.get(key, key if key in SEVERITIES else None)

    def normalize(self, extraction: Extraction, source_file: str, source_line: int):
        """Return (record, None), or (None, reason). A valid timestamp is required."""
        values = extraction.values
        if not values.get("timestamp"):
            return None, "missing timestamp"
        attributes = dict(extraction.attributes)
        try:
            stamp, ambiguous = self.timestamp(values["timestamp"], attributes.get(self.epoch_hint))
        except ValueError:
            return None, f"invalid timestamp: {values['timestamp'][:60]!r}"
        if ambiguous:
            attributes["ambiguous_time"] = True

        severity = self.severity(values.get("severity"))
        raw_severity = values.get("severity")
        if raw_severity and raw_severity != severity:
            attributes["severity_raw"] = raw_severity

        latency = None
        if values.get("latency") and self.latency_scale:
            try:
                latency = float(values["latency"]) * self.latency_scale
                latency = latency if math.isfinite(latency) and latency >= 0 else None
            except ValueError:
                attributes["latency_raw"] = values["latency"]

        message = values.get("message") or ""
        incomplete = (not message or ambiguous
                      or ("severity" in self.fields and not severity)
                      or ("component" in self.fields and not values.get("component")))
        return {
            "timestamp": stamp,
            "severity": severity,
            "service": values.get("service"),
            "component": values.get("component"),
            "message": message,
            "source_file": source_file,
            "source_line": source_line,
            "raw_message": extraction.raw_message,
            "request_id": values.get("request_id"),
            "instance_id": values.get("instance_id"),
            "latency_ms": latency,
            "template_id": None,
            "template": None,
            "parse_status": "partial" if incomplete else "parsed",
            "attributes": (json.dumps(attributes, ensure_ascii=False, default=str)
                           if attributes else None),
        }, None
