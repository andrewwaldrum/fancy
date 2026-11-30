"""File formats for ff: bytes <-> values that Store can break down.

A file's value is one of:

    list[str]   text, as lines (line endings kept)          format "text"
    bytes       anything that isn't UTF-8 text              format "binary"
    Parsed      structured data parsed from the file        "json", "csv", ...

Parsed is the marker that tells a parsed file apart from a directory: in a
tree Store a directory is a dict Store, while a Parsed file is a Node of
kind "fancy.formats:Parsed" whose `data` field holds the parsed value (sharded
into Stores like everything else, so it diffs down to the leaves).

Parsing is lossless or it doesn't happen: a codec offers candidate styles
(indent, separators, ...) and the first one that renders back to exactly
the original text is kept in `style`. If none does (comments, odd spacing,
1.50 vs 1.5), the file is stored as text instead.

To add a format, add a Codec to CODECS and its extensions to EXTENSIONS.

Requires Python 3.10+.
"""

import csv
import io
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

Style = dict[str, Any]


@dataclass(frozen=True)
class Parsed:
    format: str
    data: Any
    style: Style = field(default_factory=dict)


@dataclass(frozen=True)
class Codec:
    """parse: text -> (data, candidate styles); raises ValueError if it can't.
    render: (data, style) -> text."""

    parse: Callable[[str], tuple[Any, Iterable[Style]]]
    render: Callable[[Any, Style], str]


# ===================================================================
# JSON
# ===================================================================


def reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def load_json(text: str) -> Any:
    return json.loads(text, parse_constant=reject_constant)


def leading_space(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def json_indent(text: str) -> str | None:
    """The indent unit, read from the second line ("  ", "\\t", ...), or None
    for single-line JSON."""
    lines = text.split("\n", 2)
    return (leading_space(lines[1]) or None) if len(lines) > 1 else None


def dump_json(data: Any, style: Style) -> str:
    return json.dumps(
        data,
        indent=style["indent"],
        separators=tuple(style["separators"]),
        ensure_ascii=style["ensure_ascii"],
    )


def json_styles(indent: str | None, newline: bool) -> list[Style]:
    separators = [[",", ": "]] if indent else [[", ", ": "], [",", ":"]]
    return [
        {
            "indent": indent,
            "separators": sep,
            "ensure_ascii": ascii_only,
            "newline": newline,
        }
        for sep in separators
        for ascii_only in (False, True)
    ]


def parse_json(text: str) -> tuple[Any, list[Style]]:
    return load_json(text), json_styles(json_indent(text), text.endswith("\n"))


def render_json(data: Any, style: Style) -> str:
    return dump_json(data, style) + ("\n" if style["newline"] else "")


# --- JSON Lines: one compact JSON value per line ---
def parse_jsonl(text: str) -> tuple[list, list[Style]]:
    lines = text.splitlines()
    if not lines:
        raise ValueError("empty")
    return [load_json(line) for line in lines], json_styles(None, text.endswith("\n"))


def render_jsonl(data: list, style: Style) -> str:
    return "\n".join(dump_json(item, style) for item in data) + (
        "\n" if style["newline"] else ""
    )


# ===================================================================
# CSV / TSV: a list of rows, each a list of strings
# ===================================================================


def csv_parser(delimiter: str) -> Callable[[str], tuple[list, list[Style]]]:
    def parse(text: str) -> tuple[list, list[Style]]:
        rows = list(
            csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        )
        if not rows:
            raise ValueError("empty")
        terminator = "\r\n" if "\r\n" in text else "\n"
        return rows, [{"delimiter": delimiter, "lineterminator": terminator}]

    return parse


def render_csv(rows: list, style: Style) -> str:
    out = io.StringIO()
    csv.writer(
        out, delimiter=style["delimiter"], lineterminator=style["lineterminator"]
    ).writerows(rows)
    return out.getvalue()


# ===================================================================
# Registry
# ===================================================================

CODECS: dict[str, Codec] = {
    "json": Codec(parse_json, render_json),
    "jsonl": Codec(parse_jsonl, render_jsonl),
    "csv": Codec(csv_parser(","), render_csv),
    "tsv": Codec(csv_parser("\t"), render_csv),
}

EXTENSIONS: dict[str, str] = {
    ".json": "json",
    ".geojson": "json",
    ".ipynb": "json",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".csv": "csv",
    ".tsv": "tsv",
}

FORMATS = ("text", "binary", *CODECS)


def extension(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name.lstrip(".") else ""


def format_for_extension(path: str) -> str:
    return EXTENSIONS.get(extension(path), "text")


# ===================================================================
# Decode / encode
# ===================================================================


def decode_text(data: bytes) -> list[str] | bytes:
    try:
        return data.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return data


def parse_as(fmt: str, data: bytes) -> Parsed | None:
    """`data` parsed as `fmt`, only if it renders back to the same bytes."""
    codec = CODECS[fmt]
    try:
        text = data.decode("utf-8")
        value, styles = codec.parse(text)
    except (UnicodeDecodeError, ValueError, csv.Error, RecursionError):
        return None
    return next(
        (Parsed(fmt, value, s) for s in styles if codec.render(value, s) == text), None
    )


def decode(data: bytes, fmt: str = "text") -> Any:
    """A file's value: parsed if `fmt` names a codec and parsing is lossless,
    else text lines, else bytes."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r} (known: {', '.join(FORMATS)})")
    if fmt == "binary":
        return data
    return (parse_as(fmt, data) if fmt in CODECS else None) or decode_text(data)


def encode(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, Parsed):
        return CODECS[value.format].render(value.data, value.style).encode("utf-8")
    return "".join(value).encode("utf-8")


def format_of(value: Any) -> str:
    if isinstance(value, Parsed):
        return value.format
    return "binary" if isinstance(value, bytes) else "text"


def text_of(value: Any) -> list[str] | None:
    """A file's lines for a text diff, or None for binary."""
    return (
        None
        if value is None or isinstance(value, bytes)
        else decode_text(encode(value))
    )
