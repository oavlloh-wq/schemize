# schemize

[![PyPI](https://img.shields.io/badge/pypi-schemize-blue.svg)](https://pypi.org/project/schemize/)
[![Python](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](pyproject.toml)

**Infer a JSON Schema from example JSON values.** Point it at the data you
already have — a sample tool output, an API response, a few rows — and get a
clean JSON Schema (draft 2020-12) you can paste straight into an LLM tool /
function definition or a structured-output spec.

Writing JSON Schema by hand for tool parameters is tedious and easy to get
wrong (forgetting `required`, missing nullable fields, wrong array item types).
`schemize` reads your examples and gets the boring parts right.

- **Zero dependencies.** Pure standard library.
- **Fully offline & deterministic.** No API key, no network. Same input → same schema.
- **Merges multiple examples.** Fields present in *every* sample become `required`;
  fields seen in some become optional. Mixed types become unions (incl. `null`).
- **Smart-but-quiet inference.** Detects `date-time` / `date` / `email` / `uuid` /
  `uri` / `ipv4` formats. Enum inference is opt-in so it never guesses noisily.

## Why

Agents and structured-output calls need a JSON Schema for their tool params.
You usually already have an example of the data. `schemize` turns the example
into the schema instead of you transcribing it field by field.

`schemize` *generates* schemas from data; if you want to *lint* an existing
schema, *repair* malformed tool-call args, or *parse* partial streaming JSON,
those are different tools.

## Demo

```console
$ echo '[{"id":1,"name":"Ada","email":"a@b.co","roles":["admin"]},
         {"id":2,"name":"Lin","email":"l@x.io","roles":[],"note":"vip"}]' \
    | schemize --samples --title User
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "User",
  "type": "object",
  "properties": {
    "email": { "type": "string", "format": "email" },
    "id":    { "type": "integer" },
    "name":  { "type": "string" },
    "note":  { "type": "string" },
    "roles": { "type": "array", "items": { "type": "string" } }
  },
  "required": ["email", "id", "name", "roles"]
}
```

`note` only appeared in one sample, so it is **not** required. `roles` was empty
in one sample but a string list in the other — `schemize` still infers the item
type.

## Install

```bash
pip install schemize
```

Or just grab the single file — it has no dependencies:

```bash
curl -O https://raw.githubusercontent.com/oavlloh-wq/schemize/main/schemize.py
python schemize.py --selftest
```

## Usage

```bash
# Each file is one example value:
schemize record.json

# A top-level array is a list of examples (the common case):
schemize examples.json --samples

# Multiple files, each an example, merged into one schema:
schemize a.json b.json c.json

# From stdin:
cat response.json | schemize --title ApiResponse

# Opt-in enum detection: string fields with >= 5 samples and few distinct values
schemize rows.json --samples --enum 5
```

Options: `--samples`, `--title`, `--no-format`, `--enum N`, `--enum-max K`,
`--indent N`, `-o FILE`.

### Library

```python
from schemize import infer_schema

schema = infer_schema(
    [{"id": 1, "ts": "2026-06-22T10:00:00Z"},
     {"id": 2, "ts": "2026-06-22T11:30:00Z", "note": None}],
    title="Event",
)
# -> ts gets {"type": "string", "format": "date-time"}
#    note is optional and typed as null
#    id is required
```

To describe a single value rather than a list of examples:

```python
infer_schema({"ok": True}, as_samples=False)
```

## How merging works

| Situation | Result |
|---|---|
| Key in *every* sample | listed in `required` |
| Key in *some* samples | optional (in `properties`, not `required`) |
| `int` in one sample, `float` in another | `"number"` |
| value is `null` in some samples | `null` added to the type union |
| array items of mixed type | item schema is a union |
| all sampled strings match a known format | `"format"` added |

## Selftest

```bash
schemize --selftest
# schemize selftest: all checks passed ✓
```

## License

MIT
