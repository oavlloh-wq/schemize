#!/usr/bin/env python3
"""schemize - infer a JSON Schema from example JSON values.

Writing JSON Schema by hand for LLM tool/function parameters or structured
outputs is tedious and error-prone. schemize looks at one or more example
values (the kind of data you already have lying around) and emits a clean
JSON Schema (draft 2020-12) you can paste straight into a tool definition.

Zero dependencies. Pure standard library. Fully offline and deterministic.

  from schemize import infer_schema
  infer_schema([{"id": 1, "tags": ["a"]}, {"id": 2, "tags": [], "note": "hi"}])

CLI:
  schemize examples.json --samples        # top-level array = list of examples
  cat record.json | schemize --title Record
  schemize a.json b.json c.json           # each file is one example
  schemize --selftest
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any, Dict, List, Optional

__version__ = "0.1.0"

DRAFT = "https://json-schema.org/draft/2020-12/schema"

# Order used when rendering a union "type" list.
_TYPE_ORDER = ["object", "array", "string", "number", "integer", "boolean", "null"]

# String-format detectors. All sampled strings of a field must match for the
# format to be applied. Order matters: more specific first.
_FORMATS = [
    ("date-time", re.compile(
        r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:?\d{2})?$")),
    ("date", re.compile(r"^\d{4}-\d{2}-\d{2}$")),
    ("time", re.compile(r"^\d{2}:\d{2}:\d{2}(\.\d+)?$")),
    ("uuid", re.compile(
        r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")),
    ("email", re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")),
    ("ipv4", re.compile(r"^(\d{1,3}\.){3}\d{1,3}$")),
    ("uri", re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^\s]+$")),
]

_MAX_STRINGS = 2000  # cap on string samples kept per node (memory bound)


def _jtype(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):  # before int: bool is a subclass of int
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise TypeError(f"unsupported JSON type: {type(value).__name__}")


def _new_node() -> Dict[str, Any]:
    return {
        "types": set(),       # observed JSON types
        "count": 0,           # number of values merged here
        "props": {},          # object: name -> child node
        "prop_count": {},     # object: name -> how many object-samples had it
        "obj_count": 0,       # number of object values observed
        "items": None,        # array: merged child node
        "strings": [],        # sampled string values (capped)
        "nstrings": 0,        # total strings seen (uncapped count)
    }


def _observe(node: Dict[str, Any], value: Any) -> None:
    node["count"] += 1
    t = _jtype(value)
    node["types"].add(t)
    if t == "object":
        node["obj_count"] += 1
        for k, v in value.items():
            child = node["props"].get(k)
            if child is None:
                child = node["props"][k] = _new_node()
            node["prop_count"][k] = node["prop_count"].get(k, 0) + 1
            _observe(child, v)
    elif t == "array":
        if node["items"] is None:
            node["items"] = _new_node()
        for item in value:
            _observe(node["items"], item)
    elif t == "string":
        node["nstrings"] += 1
        if len(node["strings"]) < _MAX_STRINGS:
            node["strings"].append(value)


def _detect_format(strings: List[str]) -> Optional[str]:
    real = [s for s in strings if s != ""]
    if not real:
        return None
    for name, pat in _FORMATS:
        if all(pat.match(s) for s in real):
            return name
    return None


def _finalize(node: Dict[str, Any], opts: Dict[str, Any]) -> Dict[str, Any]:
    types = set(node["types"])
    # integer is a subset of number; if both appear, just say number.
    if "number" in types and "integer" in types:
        types.discard("integer")

    schema: Dict[str, Any] = {}
    type_list = [t for t in _TYPE_ORDER if t in types]
    if not type_list:
        return {}  # no observations -> permissive empty schema
    schema["type"] = type_list[0] if len(type_list) == 1 else type_list

    if "object" in types:
        props = {}
        for name in sorted(node["props"]):
            props[name] = _finalize(node["props"][name], opts)
        if props:
            schema["properties"] = props
        required = sorted(
            name for name, c in node["prop_count"].items()
            if c == node["obj_count"] and node["obj_count"] > 0
        )
        if required:
            schema["required"] = required

    if "array" in types and node["items"] is not None:
        item_schema = _finalize(node["items"], opts)
        if item_schema:
            schema["items"] = item_schema

    if "string" in types:
        enum = _maybe_enum(node, opts)
        if enum is not None:
            schema["enum"] = enum
        elif opts.get("detect_format", True):
            fmt = _detect_format(node["strings"])
            if fmt:
                schema["format"] = fmt

    return schema


def _maybe_enum(node: Dict[str, Any], opts: Dict[str, Any]) -> Optional[List[str]]:
    threshold = opts.get("enum_threshold", 0)
    if threshold <= 0:
        return None
    # Only treat purely-string fields as enums.
    if node["types"] != {"string"}:
        return None
    if node["nstrings"] < threshold or node["nstrings"] > len(node["strings"]):
        # not enough samples, or we truncated -> don't guess an enum
        if node["nstrings"] > len(node["strings"]):
            return None
    if node["nstrings"] < threshold:
        return None
    distinct = sorted(set(node["strings"]))
    if 1 <= len(distinct) <= opts.get("enum_max", 12) and len(distinct) < node["nstrings"]:
        return distinct
    return None


def infer_schema(
    samples: Any,
    *,
    title: Optional[str] = None,
    detect_format: bool = True,
    enum_threshold: int = 0,
    enum_max: int = 12,
    as_samples: bool = True,
) -> Dict[str, Any]:
    """Infer a JSON Schema describing ``samples``.

    By default ``samples`` is treated as a list of example values. Pass a single
    value with ``as_samples=False`` to describe that one value directly.
    """
    if as_samples:
        if not isinstance(samples, list):
            raise TypeError("samples must be a list of examples (or pass as_samples=False)")
        values = samples
    else:
        values = [samples]

    opts = {
        "detect_format": detect_format,
        "enum_threshold": enum_threshold,
        "enum_max": enum_max,
    }
    root = _new_node()
    for v in values:
        _observe(root, v)

    schema: Dict[str, Any] = {"$schema": DRAFT}
    if title:
        schema["title"] = title
    schema.update(_finalize(root, opts))
    return schema


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _load_samples(args) -> List[Any]:
    if args.files:
        blobs = []
        for path in args.files:
            with open(path, "r", encoding="utf-8") as fh:
                blobs.append(json.load(fh))
    else:
        text = sys.stdin.read()
        if not text.strip():
            raise SystemExit("schemize: no input (give files or pipe JSON on stdin)")
        blobs = [json.loads(text)]

    if args.samples:
        samples: List[Any] = []
        for b in blobs:
            if not isinstance(b, list):
                raise SystemExit("schemize: --samples expects each input to be a JSON array")
            samples.extend(b)
        return samples
    # Each file (or the single stdin blob) is one example value.
    return blobs


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="schemize",
        description="Infer a JSON Schema from example JSON values.",
    )
    p.add_argument("files", nargs="*", help="JSON files; each is one example value")
    p.add_argument("--samples", action="store_true",
                   help="treat each input's top-level array as a list of examples")
    p.add_argument("--title", help="set the schema title")
    p.add_argument("--no-format", action="store_true",
                   help="disable string format detection (date-time, email, uuid, ...)")
    p.add_argument("--enum", type=int, default=0, metavar="N",
                   help="infer enums for string fields with >= N samples and few distinct values")
    p.add_argument("--enum-max", type=int, default=12, metavar="K",
                   help="max distinct values to treat as an enum (default 12)")
    p.add_argument("--indent", type=int, default=2, help="output indent (default 2)")
    p.add_argument("-o", "--output", help="write schema to this file instead of stdout")
    p.add_argument("--selftest", action="store_true", help="run built-in tests and exit")
    p.add_argument("--version", action="version", version=f"schemize {__version__}")
    args = p.parse_args(argv)

    if args.selftest:
        return _selftest()

    samples = _load_samples(args)
    schema = infer_schema(
        samples,
        title=args.title,
        detect_format=not args.no_format,
        enum_threshold=args.enum,
        enum_max=args.enum_max,
    )
    out = json.dumps(schema, indent=args.indent, ensure_ascii=False)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(out + "\n")
    else:
        print(out)
    return 0


# --------------------------------------------------------------------------- #
# Self-test (no key, no network)
# --------------------------------------------------------------------------- #
def _selftest() -> int:
    def check(cond, msg):
        if not cond:
            raise AssertionError(msg)

    # 1. Required vs optional, merged across samples.
    s = infer_schema([
        {"id": 1, "name": "Ada", "active": True},
        {"id": 2, "name": "Lin", "active": False, "note": "vip"},
    ])
    check(s["type"] == "object", "root should be object")
    check(s["properties"]["id"]["type"] == "integer", "id is integer")
    check(s["properties"]["note"]["type"] == "string", "note is string")
    check(s["required"] == ["active", "id", "name"], f"required wrong: {s['required']}")
    check("note" not in s["required"], "note must be optional")

    # 2. Nullable field -> type union including null.
    s = infer_schema([{"x": 1}, {"x": None}])
    check(set(s["properties"]["x"]["type"]) == {"integer", "null"}, "x should be int|null")

    # 3. integer + float collapses to number.
    s = infer_schema([{"v": 1}, {"v": 2.5}])
    check(s["properties"]["v"]["type"] == "number", "int+float -> number")

    # 4. Arrays merge item schemas; empty arrays are fine.
    s = infer_schema([{"tags": ["a", "b"]}, {"tags": []}])
    check(s["properties"]["tags"]["type"] == "array", "tags is array")
    check(s["properties"]["tags"]["items"]["type"] == "string", "tag items are strings")

    # 5. Nested objects recurse.
    s = infer_schema([{"user": {"id": 1, "email": "a@b.co"}}])
    u = s["properties"]["user"]
    check(u["type"] == "object", "nested user is object")
    check(u["properties"]["email"]["format"] == "email", "email format detected")

    # 6. Format detection.
    s = infer_schema([{"ts": "2026-06-22T10:00:00Z", "d": "2026-06-22"}])
    check(s["properties"]["ts"]["format"] == "date-time", "date-time format")
    check(s["properties"]["d"]["format"] == "date", "date format")
    s2 = infer_schema(
        [{"ts": "2026-06-22T10:00:00Z"}], detect_format=False)
    check("format" not in s2["properties"]["ts"], "format off respected")

    # 7. Enum inference (opt-in).
    rows = [{"status": st} for st in
            ["open", "closed", "open", "closed", "open", "open"]]
    s = infer_schema(rows, enum_threshold=4)
    check(s["properties"]["status"].get("enum") == ["closed", "open"],
          f"enum wrong: {s['properties']['status']}")
    # Below threshold -> no enum.
    s = infer_schema(rows, enum_threshold=100)
    check("enum" not in s["properties"]["status"], "enum threshold respected")

    # 8. Single value mode.
    s = infer_schema({"ok": True}, as_samples=False)
    check(s["properties"]["ok"]["type"] == "boolean", "single-value mode")

    # 9. Schema header present.
    check(s["$schema"] == DRAFT, "draft header present")

    # 10. Title.
    s = infer_schema([{"a": 1}], title="Thing")
    check(s["title"] == "Thing", "title set")

    print("schemize selftest: all checks passed ✓")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
