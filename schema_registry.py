"""Versioned, partition-local memory templates. Definitions contain data only."""

import json
import re
from copy import deepcopy
from datetime import datetime

from fastapi import HTTPException


def _builtin(
    name,
    description,
    fields,
    identity,
    *,
    merge="upsert",
    priority=50,
    confirmation="never",
    ttl_days=None,
):
    return {
        "name": name,
        "version": 1,
        "description": description,
        "builtin": True,
        "fields": {
            key.rstrip("?"): {"type": kind, "required": not key.endswith("?")}
            for key, kind in fields.items()
        },
        "identity": identity,
        "merge": merge,
        "ttl_days": ttl_days,
        "confirmation": confirmation,
        "priority": priority,
    }


_PAIR = {"key": "string", "value": "any"}
_BUILTINS = {
    d["name"]: d
    for d in (
        _builtin(
            "profile", "个人档案", _PAIR, ["key"], priority=70, confirmation="inferred"
        ),
        _builtin(
            "preference",
            "偏好",
            {"domain": "string", **_PAIR},
            ["domain", "key"],
            priority=80,
            confirmation="inferred",
        ),
        _builtin("fact", "事实", _PAIR, ["key"]),
        _builtin(
            "relationship",
            "实体关系",
            {"predicate": "string", "target": "string"},
            ["predicate", "target"],
            merge="set",
        ),
        _builtin(
            "episode",
            "事件",
            {"event": "string", "occurred_at?": "string"},
            [],
            merge="append",
            priority=35,
        ),
        _builtin(
            "decision",
            "决策",
            {
                "topic": "string",
                "decision": "string",
                "rationale?": "any",
                "alternatives?": "array",
                "status?": "string",
            },
            ["topic"],
            priority=75,
            confirmation="inferred",
        ),
        _builtin(
            "instruction",
            "行为规则",
            {"key": "string", "rule": "string"},
            ["key"],
            priority=100,
            confirmation="always",
        ),
        _builtin("working_memory", "工作记忆", _PAIR, ["key"], priority=65, ttl_days=7),
    )
}

_TYPES = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "any": (str, int, float, bool, list, dict),
}
_RESERVED = {
    "prototype",
    "constructor",
    "subject",
    "scopes",
    "scope",
    "schema",
    "schemaVersion",
}


def _check(condition, detail, status=422):
    if not condition:
        raise HTTPException(status, detail)


def _json(value):
    # Comparing JSON also avoids treating true and 1 as the same enum member.
    return json.dumps(
        value,
        sort_keys=True,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _json_tree(value, depth=0):
    # Bound nesting before copying records, including objects inside arrays.
    _check(depth <= 12, "Too many nested levels")
    if isinstance(value, dict):
        for key, child in value.items():
            _check(isinstance(key, str), "Expected JSON object keys")
            _json_tree(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _json_tree(child, depth + 1)
    else:
        _check(
            value is None or type(value) in (str, int, float, bool),
            "Expected JSON values",
        )


def _bounded(value, limit):
    try:
        size = len(_json(value).encode("utf-8"))
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(422, "Expected finite JSON values") from None
    _check(size <= limit, "Schema or record too large", 413)
    _json_tree(value)


def _name(name):
    _check(
        isinstance(name, str)
        and re.fullmatch("[a-z][a-z0-9_-]{0,63}", name)
        and name not in ("constructor", "prototype"),
        "Invalid schema name",
    )


def _version(version):
    _check(
        type(version) is int and 1 <= version <= 2_147_483_647,
        "Expected positive integer schema version",
    )


def catalog(state):
    """Export definitions only, never field values from memory records."""
    definitions = list(_BUILTINS.values())
    for name, versions in sorted(state.get("schemas", {}).items()):
        definitions.extend(versions[k] for k in sorted(versions, key=int))
    return deepcopy(definitions)


def get(state, name, version=None):
    _name(name)
    if version is not None:
        _version(version)
    versions = (
        {"1": _BUILTINS[name]}
        if name in _BUILTINS
        else state.get("schemas", {}).get(name, {})
    )
    key = str(version) if version is not None else max(versions, key=int, default=None)
    _check(key in versions, "Schema or version not found", 404)
    return deepcopy(versions[key])


def _check_type(key, kind, value):
    _check(type(value) in _TYPES[kind], f"Invalid type for {key}: expected {kind}")
    if isinstance(value, str):
        _check(value.strip(), f"Blank field: {key}")


def install(state, definition):
    """Import a single definition atomically. An identical re-import is a no-op."""
    _check(isinstance(definition, dict), "Expected a schema definition")
    _bounded(definition, 16_384)
    name, version = definition.get("name"), definition.get("version")
    _name(name)
    _version(version)
    _check(
        name not in _BUILTINS and definition.get("builtin", False) is False,
        "Built-in schemas are read-only",
        409,
    )
    _check(definition.keys() <= _BUILTINS["fact"].keys(), "Unsupported schema option")
    d = {
        "description": "",
        "builtin": False,
        "priority": 50,
        "confirmation": "inferred",
        "merge": "upsert" if definition.get("identity") else "append",
        "identity": [],
        "ttl_days": None,
        **deepcopy(definition),
    }
    _check(
        isinstance(d["description"], str) and len(d["description"]) <= 1024,
        "Invalid schema description",
    )
    _check(d["merge"] in ("upsert", "set", "append"), "Invalid merge policy")
    _check(
        d["confirmation"] in ("always", "inferred", "never"),
        "Invalid confirmation policy",
    )
    _check(type(d["priority"]) is int and 0 <= d["priority"] <= 100, "Invalid priority")
    ttl = d["ttl_days"]
    _check(ttl is None or type(ttl) is int and 1 <= ttl <= 36500, "Invalid ttl_days")
    fields = d.get("fields")
    _check(isinstance(fields, dict) and 1 <= len(fields) <= 64, "Expected 1–64 fields")
    for key, rule in fields.items():
        _check(
            isinstance(key, str)
            and re.fullmatch("[a-zA-Z][a-zA-Z0-9_-]{0,63}", key)
            and key not in _RESERVED,
            "Invalid or reserved field name",
        )
        _check(
            isinstance(rule, dict) and rule.keys() <= {"type", "required", "enum"},
            "Unsupported field definition",
        )
        kind = rule.get("type")
        _check(isinstance(kind, str) and kind in _TYPES, "Unsupported field type")
        _check(
            type(rule.setdefault("required", False)) is bool, "Invalid required flag"
        )
        if "enum" in rule:
            choices = rule["enum"]
            _check(
                isinstance(choices, list) and 1 <= len(choices) <= 100, "Invalid enum"
            )
            for choice in choices:
                _check_type(key, kind, choice)
            _check(
                len(set(map(_json, choices))) == len(choices), "Duplicate enum member"
            )
    keys = d["identity"]
    _check(
        isinstance(keys, list)
        and all(
            isinstance(k, str) and k in fields and fields[k]["required"] for k in keys
        )
        and len(set(keys)) == len(keys),
        "Identity requires unique required fields",
    )
    _check(d["merge"] == "append" or keys, "Upsert and set require identity fields")
    _bounded(d, 16_384)
    schemas = state.get("schemas", {})
    versions = schemas.get(name, {})
    if str(version) in versions:
        _check(
            _json(versions[str(version)]) == _json(d),
            "Schema version already exists",
            409,
        )
        return d
    _check(
        version > max(map(int, versions), default=0),
        "Expected a newer schema version",
        409,
    )
    _check(
        sum(map(len, schemas.values())) < 128, "Too many custom schema versions", 413
    )
    state.setdefault("schemas", {}).setdefault(name, {})[str(version)] = d
    return deepcopy(d)


def validate(definition, data):
    """Validate an instance of a registered definition without coercing field types."""
    _check(isinstance(data, dict) and data, "Expected nonempty schema data")
    _bounded(data, 65_536)
    fields = definition["fields"]
    _check(data.keys() <= fields.keys(), "Unknown schema field")
    for key, rule in fields.items():
        if key not in data:
            _check(not rule["required"], f"Missing required field: {key}")
            continue
        value = data[key]
        _check_type(key, rule["type"], value)
        if "enum" in rule:
            _check(_json(value) in map(_json, rule["enum"]), f"Unknown value for {key}")
    name = definition["name"]
    if name == "relationship":
        parts = data["target"].split("/")
        _check(
            len(parts) == 2 and all(p.strip() for p in parts), "Expected target type/id"
        )
    if name == "episode" and "occurred_at" in data:
        try:
            instant = datetime.fromisoformat(data["occurred_at"])
        except ValueError:
            raise HTTPException(422, "Invalid occurred_at") from None
        _check(instant.tzinfo is not None, "Expected timestamp with timezone")
    if name == "decision":
        for key in ("rationale", "alternatives"):
            values = data.get(key, [])
            if isinstance(values, str):
                values = [values]
            _check(
                isinstance(values, list)
                and all(isinstance(v, str) and v.strip() for v in values),
                f"Expected text for {key}",
            )
    return deepcopy(data)
