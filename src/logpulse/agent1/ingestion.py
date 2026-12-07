"""Stream raw records from .log, .txt, .csv, .json and .jsonl files. Never writes."""

import csv
import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

FORMATS = {".log": "text", ".txt": "text", ".csv": "csv", ".json": "json", ".jsonl": "jsonl"}
# Ground-truth and documentation files often sit beside the logs; they are not log data.
EXCLUDE = ("*label*", "readme*")


@dataclass
class RawRecord:
    source_file: str
    source_line: int
    text: str                     # original content of this record
    data: Optional[dict] = None   # parsed object for structured formats
    error: Optional[str] = None   # why the record could not be read
    encoding_issue: bool = False


def list_files(path) -> tuple[list[Path], list[Path]]:
    """Return (files to ingest, files skipped)."""
    path = Path(path)
    if path.is_file():
        if path.suffix.lower() not in FORMATS:
            raise ValueError(f"unsupported file type: {path.name}")
        return [path], []
    if not path.is_dir():
        raise FileNotFoundError(f"input not found: {path}")
    used, skipped = [], []
    for file in sorted(p for p in path.iterdir() if p.is_file()):
        excluded = any(fnmatch.fnmatch(file.name.lower(), pat) for pat in EXCLUDE)
        (used if file.suffix.lower() in FORMATS and not excluded else skipped).append(file)
    if not used:
        raise ValueError(f"no supported log files in {path}")
    return used, skipped


def _lines(path: Path) -> Iterator[tuple[int, str, bool]]:
    with open(path, "rb") as handle:
        for number, raw in enumerate(handle, 1):
            if number == 1:
                raw = raw.removeprefix(b"\xef\xbb\xbf")
            raw = raw.rstrip(b"\r\n")
            try:
                yield number, raw.decode("utf-8"), False
            except UnicodeDecodeError:
                yield number, raw.decode("utf-8", errors="replace"), True


def _object_record(name, number, text, value, bad_encoding=False) -> RawRecord:
    if not isinstance(value, dict):
        return RawRecord(name, number, text, error="not a JSON object", encoding_issue=bad_encoding)
    return RawRecord(name, number, text, data=value, encoding_issue=bad_encoding)


def read_file(path: Path) -> Iterator[RawRecord]:
    kind, name = FORMATS[path.suffix.lower()], path.name
    if kind == "text":
        for number, text, bad in _lines(path):
            yield RawRecord(name, number, text, encoding_issue=bad)
    elif kind == "jsonl":
        for number, text, bad in _lines(path):
            try:
                yield _object_record(name, number, text, json.loads(text), bad)
            except json.JSONDecodeError as exc:
                yield RawRecord(name, number, text, error=f"invalid JSON: {exc.msg}",
                                encoding_issue=bad)
    elif kind == "csv":
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                text = json.dumps({str(k): v for k, v in row.items()}, ensure_ascii=False)
                error = "wrong number of columns" if None in row or None in row.values() else None
                yield RawRecord(name, reader.line_num, text,
                                data=None if error else row, error=error)
    else:  # json: one array of objects. Loaded whole, so use .jsonl for very large data.
        try:
            items = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        except json.JSONDecodeError as exc:
            yield RawRecord(name, exc.lineno, "", error=f"invalid JSON file: {exc.msg}")
            return
        for index, item in enumerate(items if isinstance(items, list) else [items], 1):
            yield _object_record(name, index, json.dumps(item, ensure_ascii=False), item)


def read_records(path) -> Iterator[RawRecord]:
    for file in list_files(path)[0]:
        yield from read_file(file)
