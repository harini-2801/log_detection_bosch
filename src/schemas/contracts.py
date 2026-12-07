"""Shared data contracts, transcribed from the LogPulse implementation plan (section 1).

PROVISIONAL: Member 5 owns this file. The plan lists field names only, so the
types and optional/required choices here need the team's agreement.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel

ERROR_LEVELS = ("ERROR", "CRITICAL", "FATAL", "SEVERE", "FAILURE")  # last three are BGL
WARN_LEVELS = ("WARN", "WARNING")

EventTag = Literal["error", "warn", "restart", "slow", "timeout", "normal"]


class NormalizedLogRecord(BaseModel):
    timestamp: datetime
    service: str
    level: str
    correlation_id: Optional[str] = None
    resource_id: Optional[str] = None
    latency_ms: Optional[float] = None
    event_tag: EventTag
    template_id: str
    template: str
    message: str
    raw_line: str


class WindowMetric(BaseModel):
    window_start: datetime
    window_end: datetime
    service: str
    log_count: int
    error_count: int
    warn_count: int
    restart_count: int
    slow_count: int
    timeout_count: int
    error_rate: float
    p50_latency_ms: Optional[float] = None
    p95_latency_ms: Optional[float] = None


class AnomalySignal(BaseModel):
    anomaly_id: str
    window_start: datetime
    window_end: datetime
    service: str
    detector_type: Literal["zscore", "isoforest", "rare_template"]
    severity: str
    score: float
    baseline_value: float
    observed_value: float
    template_ids: list[str]
    evidence_snippets: list[str]


class Day1InsightSummary(BaseModel):
    dataset_overview: dict
    top_affected_services: list[str]
    top_anomalies: list[AnomalySignal]
    early_warning_signals: list[dict]
    handoff_notes_for_day2: list[str]
