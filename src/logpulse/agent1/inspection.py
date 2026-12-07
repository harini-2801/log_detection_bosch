"""Profile a dataset and draw two disjoint samples from it."""

import hashlib
import random
import re
from collections import Counter

from .ingestion import FORMATS, list_files, read_file
from .parsing import Redactor

CANDIDATES = {
    "timestamp_iso": r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d",
    "timestamp_dashed_dotted": r"\d{4}-\d\d-\d\d-\d\d\.\d\d\.\d\d",
    "timestamp_epoch": r"\b1\d{9}\b",
    "severity": r"\b(TRACE|DEBUG|INFO|WARN|WARNING|ERROR|SEVERE|CRITICAL|FATAL|FAILURE)\b",
    "dotted_component": r"\b[a-z_]+(\.[a-z_]+){2,}\b",
    "request_id": r"\breq-[0-9a-f-]{36}\b",
    "uuid": r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
}


def sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _shape(text: str) -> str:
    return " ".join(re.sub(r"[A-Za-z]+", "a", re.sub(r"\d+", "9", text)).split()[:8])


def describe(design, redactor: Redactor | None = None) -> dict:
    """Everything in the profile that is derived from record content, after redaction."""
    redactor = redactor or Redactor()
    shown = [(record, text) for record in design
             if (text := redactor.text(record)) is not None]
    candidates = {}
    for name, pattern in CANDIDATES.items():
        hits = sum(1 for _, text in shown if re.search(pattern, text))
        if hits:
            candidates[name] = round(hits / len(shown), 3)
    keys = Counter(k for record, _ in shown if record.data for k in redactor.keys(record.data))
    return {
        "candidate_match_rates": candidates,
        "structured_keys": dict(keys.most_common(50)),
        "common_shapes": [{"shape": s, "count": n}
                          for s, n in Counter(_shape(t) for _, t in shown).most_common(5)],
        "samples": [text[:500] for _, text in shown[:20]],
    }


def inspect_dataset(path, sample_size: int = 4000, seed: int = 0,
                    redactor: Redactor | None = None):
    """Return (profile, design_sample, holdout_sample).

    The samples are a seeded random draw over all files. Only the design sample
    is shown to the adaptation component; the holdout is for validation.
    """
    files, skipped = list_files(path)
    rng, reservoir, seen, file_stats = random.Random(seed), [], 0, []
    for file in files:
        stats = Counter()
        for record in read_file(file):
            stats["records"] += 1
            stats["encoding_issues"] += record.encoding_issue
            if record.error:
                stats["malformed"] += 1
            elif not record.text.strip():
                stats["empty"] += 1
            else:
                seen += 1
                if len(reservoir) < sample_size:
                    reservoir.append(record)
                elif (slot := rng.randrange(seen)) < sample_size:
                    reservoir[slot] = record
        file_stats.append({"name": file.name, "format": FORMATS[file.suffix.lower()],
                           "bytes": file.stat().st_size, "records": stats["records"],
                           "empty": stats["empty"], "malformed": stats["malformed"],
                           "encoding_issues": stats["encoding_issues"]})
    rng.shuffle(reservoir)
    design, holdout = reservoir[::2], reservoir[1::2]

    profile = {
        "files": file_stats,
        "skipped_files": [f.name for f in skipped],
        "total_records": sum(f["records"] for f in file_stats),
        **describe(design, redactor),
    }
    return profile, design, holdout


def summary_markdown(dataset: str, profile: dict) -> str:
    lines = [f"# Dataset profile: {dataset}", "", f"Records: {profile['total_records']:,}", "",
             "| File | Format | Bytes | Records | Empty | Malformed | Encoding issues |",
             "|---|---|---|---|---|---|---|"]
    lines += [f"| {f['name']} | {f['format']} | {f['bytes']:,} | {f['records']:,} | {f['empty']} "
              f"| {f['malformed']} | {f['encoding_issues']} |" for f in profile["files"]]
    lines += ["", f"Skipped files: {', '.join(profile['skipped_files']) or 'none'}", "",
              "Candidate fields (share of sampled records): "
              f"{profile['candidate_match_rates']}", "", "## Samples", "```"]
    return "\n".join(lines + profile["samples"][:5] + ["```", ""])
