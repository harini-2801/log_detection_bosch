"""Descriptions of the query tools, in the format the LLM receives them.

This is Claude's tool format (name, description, input_schema). The input
schemas are plain JSON Schema, so another provider only needs a different wrapper.

Service names are deliberately not listed: they differ between OpenStack and BGL,
so the model is told to read them from get_dataset_overview.
"""


def _object(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


_SERVICE = {
    "type": "string",
    "description": "Exact service name, as returned by get_dataset_overview.",
}
_LEVEL = {
    "type": "string",
    "description": (
        "Exact log level, as listed by get_dataset_overview, e.g. ERROR or WARNING. "
        "Matches that level only: ERROR does not include CRITICAL or FATAL."
    ),
}
_START = {
    "type": "string",
    "description": (
        "Start of the time range, 'YYYY-MM-DD HH:MM:SS' with no timezone. "
        "Omit to start at the beginning of the data."
    ),
}
_END = {
    "type": "string",
    "description": (
        "End of the time range (exclusive), 'YYYY-MM-DD HH:MM:SS' with no timezone. "
        "Omit to run to the end of the data."
    ),
}


def _limit(default):
    return {
        "type": "integer",
        "minimum": 1,
        "maximum": 100,
        "description": f"Maximum rows to return (default {default}).",
    }


TOOL_DEFINITIONS = [
    {
        "name": "get_dataset_overview",
        "description": (
            "Summarise the whole log dataset: line count, time range, every service with "
            "its line and error counts, and counts per log level and event tag. Call this "
            "first, to learn the valid service names, levels and time range."
        ),
        "input_schema": _object({}),
    },
    {
        "name": "get_service_metrics",
        "description": (
            "Get time-windowed metrics for one service: log, error, warning, restart, "
            "slow-request and timeout counts, error rate and latency percentiles. Use it "
            "to find when something went wrong. 'summary' covers the whole time range; "
            "'windows' holds only the windows with the most errors (then the highest p95 "
            "latency), so do not treat it as the full timeline when 'truncated' is true. "
            "Latency is null for logs that do not record it."
        ),
        "input_schema": _object(
            {
                "service": _SERVICE,
                "start": _START,
                "end": _END,
                "window_minutes": {
                    "type": "integer",
                    "enum": [1, 5],
                    "description": "Window size in minutes (default 1).",
                },
                "limit": _limit(30),
            },
            required=["service"],
        ),
    },
    {
        "name": "get_top_templates",
        "description": (
            "List the most frequent log message patterns, each with its count, share, "
            "first and last time seen, and one real example line. Use it to see what "
            "kinds of messages dominate without reading individual lines. Counts are "
            "lines, not incidents: one stack trace spans many lines."
        ),
        "input_schema": _object({"service": _SERVICE, "level": _LEVEL, "limit": _limit(10)}),
    },
    {
        "name": "search_logs",
        "description": (
            "Return raw log lines in time order, filtered by any combination of service, "
            "level, time range and keyword. Use it to quote evidence, or to follow one "
            "request ID or instance ID. Only the earliest matches are returned; check "
            "'total_matches' and narrow the time range to see later ones."
        ),
        "input_schema": _object(
            {
                "service": _SERVICE,
                "level": _LEVEL,
                "start": _START,
                "end": _END,
                "keyword": {
                    "type": "string",
                    "description": (
                        "Case-insensitive literal text to find in the raw line. "
                        "Not a regular expression or wildcard."
                    ),
                },
                "limit": _limit(20),
            }
        ),
    },
]
