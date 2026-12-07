"""Record-level features only: one output row per log record, no windows or scores."""

from pathlib import Path

from .storage import connect, literal

FEATURE_SQL = """
    SELECT source_file, source_line,            -- join key back to the normalised record
           severity,
           component,
           template_id,
           coalesce(severity IN ('ERROR', 'CRITICAL', 'FATAL'), false) AS is_error,
           coalesce(severity = 'WARNING', false) AS is_warning,
           coalesce(severity IN ('CRITICAL', 'FATAL'), false) AS is_critical,
           request_id IS NOT NULL AS has_request_id,
           instance_id IS NOT NULL AS has_instance_id,
           length(message) AS message_length
    FROM read_parquet({logs})"""


def build_features(logs: Path, out: Path):
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(".tmp")
    con = connect()
    con.execute(f"COPY ({FEATURE_SQL.format(logs=literal(logs))}) "
                f"TO {literal(temporary)} (FORMAT parquet)")
    con.close()
    temporary.replace(out)
