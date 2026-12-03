"""Deterministic subset of Draft 2020-12 covering all shipped contracts.

Remote references are deliberately unsupported; this is not a general metaschema validator.
"""
from __future__ import annotations
import json
import math
import re
from datetime import datetime
from urllib.parse import urlparse


class ContractError(ValueError):
    pass


def validate(instance, schema, root=None, path="$"):
    root = schema if root is None else root
    def fail(message):
        raise ContractError(path + ": " + message)
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/"):
            fail("Only local references supported")
        node = root
        for part in ref[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        validate(instance, node, root, path)
    checks = {
        "null": lambda x: x is None, "boolean": lambda x: isinstance(x, bool),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x),
        "string": lambda x: isinstance(x, str), "object": lambda x: isinstance(x, dict), "array": lambda x: isinstance(x, list),
    }
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(checks[t](instance) for t in types):
            fail("Invalid type")
    def equal(a, b):
        return a == b and (not isinstance(a, bool) or isinstance(b, bool)) and (not isinstance(b, bool) or isinstance(a, bool))
    if "const" in schema and not equal(instance, schema["const"]):
        fail("Constant mismatch")
    if "enum" in schema and not any(equal(instance, x) for x in schema["enum"]):
        fail("Unknown enum value")
    for keyword in ("allOf", "anyOf", "oneOf"):
        if keyword in schema:
            matches = 0
            for sub in schema[keyword]:
                try:
                    validate(instance, sub, root, path)
                    matches += 1
                except ContractError:
                    pass
            if (keyword == "allOf" and matches != len(schema[keyword])) or (keyword == "anyOf" and not matches) or (keyword == "oneOf" and matches != 1):
                fail(keyword + " failed")
    if "if" in schema:
        try:
            validate(instance, schema["if"], root, path)
            branch = "then"
        except ContractError:
            branch = "else"
        if branch in schema:
            validate(instance, schema[branch], root, path)
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                fail("Missing " + key)
        props = schema.get("properties", {})
        for key, value in instance.items():
            sub = props.get(key, schema.get("additionalProperties", True))
            if sub is False:
                fail("Unexpected " + key)
            if isinstance(sub, dict):
                validate(value, sub, root, path + "." + key)
    if isinstance(instance, list):
        if len(instance) < schema.get("minItems", 0) or len(instance) > schema.get("maxItems", float("inf")):
            fail("Array length")
        if schema.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in instance}) != len(instance):
            fail("Duplicate array items")
        for i, value in enumerate(instance):
            validate(value, schema.get("items", {}), root, path + "[%d]" % i)
    if isinstance(instance, str):
        if len(instance) < schema.get("minLength", 0) or len(instance) > schema.get("maxLength", float("inf")):
            fail("String length")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            fail("Pattern mismatch")
        if schema.get("format") == "date-time":
            try:
                parsed = datetime.fromisoformat(instance.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    fail("Timezone required")
            except ValueError:
                fail("Invalid timestamp")
        if schema.get("format") == "uri" and not urlparse(instance).scheme:
            fail("Invalid URI")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if instance < schema.get("minimum", -float("inf")) or instance > schema.get("maximum", float("inf")):
            fail("Numeric bounds")
    if path == "$" and schema.get("title") == "ScoreCard":
        dims = instance["dimensions"]
        count = sum(dims[k] >= 3 for k in ("lighting", "composition", "art_style"))
        if instance["total_score"] != sum(dims.values()) or instance["key_dimension_gate"]["count_ge_3"] != count or instance["key_dimension_gate"]["passed"] != (count >= 2):
            fail("Inconsistent score arithmetic")
        if instance["decision"] == "pass" and not (instance["inspected_full_res"] and sum(dims.values()) >= 18 and count >= 2 and not instance["hard_reject_flags"]):
            fail("Pass gate violated")
    if path == "$" and schema.get("title") == "CandidateRecord":
        author = instance["author"]
        if not author["verified_from_source"] and any(author[k] for k in ("name", "handle", "profile_url")):
            fail("Unverified attribution must be blank")
    if path == "$" and schema.get("title") == "EvolutionEvent":
        from .evolution_engine import GuardrailValidator
        if instance["mutation"]["mode"] == "auto_applied" and not GuardrailValidator().is_safe(instance):
            fail("Unsafe evolution mutation")
    return instance
