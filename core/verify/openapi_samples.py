"""Schema-valid sample request bodies from a generated app's own OpenAPI document (KAN-266, shared since KAN-281).

Used by the acceptance suite (scripts/acceptance/suite_checks.py) and by s07's admin round-trip probe: endpoint
names are model-generated, so callers match paths against the app's OpenAPI instead of hard-coding them, and a
create is sent with required fields only, so it fails for real reasons, not a 422 on a made-up body.
"""
from __future__ import annotations

import re
from typing import Any, List, Optional


def find_ops(spec: dict, regex: str, method: str, with_params: bool = False) -> List[str]:
    """Paths whose name matches `regex` and that offer `method`; collection paths (no {param}) first, shortest first."""
    rx = re.compile(regex, re.I)
    paths = [p for p, ops in (spec.get("paths") or {}).items()
             if rx.search(p) and method.lower() in ops and (with_params or "{" not in p)]
    return sorted(paths, key=lambda p: (len(p), p))


def resolve_schema(schema: Any, spec: dict, depth: int = 0) -> dict:
    """The schema behind $ref / anyOf / oneOf / allOf (null options dropped), {} when there is none."""
    if not isinstance(schema, dict) or depth > 8:
        return {}
    if "$ref" in schema:
        node: Any = spec
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        return resolve_schema(node, spec, depth + 1)
    for key in ("anyOf", "oneOf", "allOf"):
        if schema.get(key):
            opts = [o for o in schema[key] if o.get("type") != "null"] or schema[key]
            return resolve_schema(opts[0], spec, depth + 1)
    return schema


def make_value(schema: Any, spec: dict, name: str = "", depth: int = 0) -> Any:
    """A schema-valid sample value (required fields only for objects), so a POST fails for real reasons, not 422."""
    s = resolve_schema(schema, spec)
    if "enum" in s:
        return s["enum"][0]
    t, fmt, lname = s.get("type"), s.get("format", ""), name.lower()
    if t == "string":
        if fmt == "email" or "email" in lname:
            return "acceptance@example.com"
        if fmt in ("date-time", "datetime"):
            return "2030-01-01T10:00:00"
        if fmt == "date" or lname.endswith("date"):
            return "2030-01-01"
        if fmt == "time":
            return "10:00:00"
        if "phone" in lname:
            return "+15550100"
        if "password" in lname:
            return "Acceptance-Check-2030!"
        return "Acceptance check"
    if t == "integer":
        return max(int(s.get("minimum", 1)), 1)
    if t == "number":
        return max(float(s.get("minimum", 1.0)), 1.0)
    if t == "boolean":
        return True
    if t == "array":
        return [make_value(s.get("items", {}), spec, name, depth + 1)] if depth < 4 else []
    if t == "object" or "properties" in s:
        props, req = s.get("properties", {}), s.get("required", [])
        return {k: make_value(v, spec, k, depth + 1) for k, v in props.items() if k in req}
    return "Acceptance check"


def body_for(spec: dict, path: str, method: str, overrides: Optional[dict] = None) -> Any:
    op = (spec.get("paths", {}).get(path, {}) or {}).get(method.lower(), {})
    content = ((op.get("requestBody") or {}).get("content") or {})
    schema = (content.get("application/json") or next(iter(content.values()), {})).get("schema", {})
    body = make_value(schema, spec)
    if isinstance(body, dict):
        body.update(overrides or {})
    return body
