"""One generic parser, driven entirely by a declarative configuration."""

import json
import re
from dataclasses import dataclass

from .ingestion import RawRecord

MAX_LINE = 20_000  # longer text records are rejected rather than run through a regex


@dataclass
class Extraction:
    values: dict       # canonical field -> source string, or None
    attributes: dict   # other source fields
    raw_message: str


class Parser:
    def __init__(self, config: dict):
        self.input_type = config["input_type"]
        self.patterns = [re.compile(p) for p in config.get("patterns", [])]
        self.extractors = [(e["from"], re.compile(e["regex"])) for e in config.get("extractors", [])]
        self.fields = config["fields"]
        self.withhold = set(config.get("withhold", []))

    def _match(self, text: str):
        return next((m for p in self.patterns if (m := p.fullmatch(text))), None)

    def _is_withheld(self, key: str) -> bool:
        return any(key == name or key.startswith(f"{name}.") for name in self.withhold)

    def exposes(self, record: RawRecord, mask: re.Pattern) -> bool:
        """True if a matched text record would keep any text that `mask` marks as hidden."""
        match = self._match(record.text) if self.input_type == "text" else None
        if match is None:
            return False
        kept = [match.span(n) for n in self.withhold if match.groupdict().get(n) is not None]
        return any(not any(a <= start and end <= b for a, b in kept)
                   for start, end in _mask_spans(mask, record.text))

    def parse(self, record: RawRecord):
        """Return (Extraction, None), or (None, reason) if the record cannot be parsed."""
        if record.error:
            return None, record.error
        if not record.text.strip():
            return None, "empty record"
        raw_message = record.text
        if self.input_type == "text":
            if len(record.text) > MAX_LINE:
                return None, "record too long"
            match = self._match(record.text)
            if match is None:
                return None, "no pattern matched"
            source = match.groupdict()
            spans = [match.span(n) for n in self.withhold if source.get(n) is not None]
            for start, end in sorted(spans, reverse=True):
                raw_message = raw_message[:start] + raw_message[end:]
            if spans:
                raw_message = raw_message.strip()
        else:
            if record.data is None:
                return None, "not a structured record"
            source = _flatten(record.data)
            if self.withhold:
                source = {k: v for k, v in source.items() if not self._is_withheld(k)}
                raw_message = json.dumps(source, ensure_ascii=False)

        for origin, pattern in self.extractors:
            found = pattern.search(str(source.get(origin) or ""))
            for name in pattern.groupindex:
                if found and found[name] is not None:
                    source[name] = found[name]

        values = {name: _text(source.get(key)) for name, key in self.fields.items()}
        used = set(self.fields.values()) | self.withhold
        attributes = {k: v for k, v in source.items() if k not in used and v not in (None, "")}
        return Extraction(values, attributes, raw_message), None


def _mask_spans(mask: re.Pattern, text: str):
    """Hidden spans: the first group of each match, or the whole match if it has no group."""
    group = 1 if mask.groups else 0
    return [m.span(group) for m in mask.finditer(text) if m.group(group)]


class Redactor:
    """Decides how a raw record may appear in reports, diagnostics and AI provider input."""

    def __init__(self, config: dict | None = None, mask: str | None = None):
        self.parser = Parser(config) if config and config.get("withhold") else None
        self.mask = re.compile(mask) if mask else None

    def text(self, record: RawRecord) -> str | None:
        """The safe form of the record, or None if the hidden part cannot be located."""
        text = record.text
        if self.parser:
            extraction, _ = self.parser.parse(record)
            if extraction is None:
                return None
            text = extraction.raw_message
        if self.mask:
            spans = _mask_spans(self.mask, text)
            if not spans:
                return None
            for start, end in reversed(spans):
                text = text[:start] + "<WITHHELD>" + text[end:]
        return text

    def keys(self, data: dict) -> list[str]:
        return [str(k) for k in data
                if not (self.parser and self.parser._is_withheld(str(k)))]


def _text(value):
    if value is None or value == "":
        return None
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _flatten(data: dict, prefix: str = "") -> dict:
    flat = {}
    for key, value in data.items():
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat
