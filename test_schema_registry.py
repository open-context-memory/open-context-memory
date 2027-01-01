import json

import pytest
from fastapi import HTTPException

import schema_registry as registry

EXAMPLE = {
    "name": "ticket",
    "version": 1,
    "fields": {
        "number": {"type": "integer", "required": True},
        "state": {"type": "string", "enum": ["open", "closed"]},
        "active": {"type": "boolean"},
        "tags": {"type": "array"},
        "metadata": {"type": "object"},
        "estimate": {"type": "number"},
    },
    "identity": ["number"],
    "merge": "upsert",
}


def test_builtin_semantics_and_immutable_exports():
    state = {}
    definitions = {d["name"]: d for d in registry.catalog(state)}
    assert set(definitions) == {
        "profile",
        "preference",
        "decision",
        "fact",
        "episode",
        "working_memory",
        "instruction",
        "relationship",
    }
    assert all(d["builtin"] and d["version"] == 1 for d in definitions.values())
    assert definitions["working_memory"]["ttl_days"] == 7
    assert definitions["episode"]["merge"] == "append"
    assert definitions["relationship"]["merge"] == "set"
    assert definitions["preference"]["identity"] == ["domain", "key"]
    assert definitions["instruction"]["confirmation"] == "always"
    definitions["instruction"]["confirmation"] = "never"
    with pytest.raises(HTTPException) as error:
        registry.install(
            state, definitions["instruction"] | {"version": 2, "builtin": False}
        )
    assert error.value.status_code == 409
    assert registry.get(state, "instruction")["confirmation"] == "always"
    assert not state


def test_roundtrip_preserves_old_versions_and_partition_isolation():
    state = {"rows": [{"text": "private note"}]}
    v1 = registry.install(state, EXAMPLE)
    assert "required" not in EXAMPLE["fields"]["tags"]
    v1["fields"]["state"]["enum"].append("pending")
    assert registry.get(state, "ticket")["fields"]["state"]["enum"] == [
        "open",
        "closed",
    ]
    original = registry.get(state, "ticket")
    v10 = registry.install(state, v1 | {"version": 10})
    restored = json.loads(json.dumps(state))
    assert registry.get(restored, "ticket") == v10
    assert registry.install(restored, EXAMPLE) == original
    assert registry.get(restored, "ticket", 1) == original
    assert registry.catalog(restored)[-2:] == [original, v10]
    assert "private note" not in json.dumps(registry.catalog(restored))
    with pytest.raises(HTTPException) as error:
        registry.get({}, "ticket")
    assert error.value.status_code == 404
    target = {}
    assert registry.install(target, json.loads(json.dumps(v10))) == v10
    assert len(registry.catalog(target)) == 9
    for conflict in (v1, v1 | {"version": 3}):
        with pytest.raises(HTTPException) as error:
            registry.install(restored, conflict)
        assert error.value.status_code == 409
    assert state == restored


def test_exact_types_and_detached_data():
    definition = registry.install({}, EXAMPLE)
    data = {
        "number": 3,
        "state": "open",
        "active": False,
        "estimate": 2.5,
        "tags": ["a"],
        "metadata": {"key": "value"},
    }
    checked = registry.validate(definition, data)
    assert checked == data
    checked["tags"].append("b")
    assert data["tags"] == ["a"]
    for bad in (
        {"number": True},
        {"number": "3"},
        {"active": 0},
        {"estimate": True},
        {"metadata": []},
        {"state": "pending"},
        {"extra": "unknown"},
        {"estimate": float("nan")},
    ):
        with pytest.raises(HTTPException) as error:
            registry.validate(definition, data | bad)
        assert error.value.status_code == 422
    with pytest.raises(HTTPException, match="number"):
        registry.validate(definition, {"state": "open"})
    with pytest.raises(HTTPException) as error:
        registry.validate(definition, {"number": 1, "tags": ["x" * 65536]})
    assert error.value.status_code == 413


@pytest.mark.parametrize(
    "change",
    [
        {"version": True},
        {"version": 0},
        {"name": "../x"},
        {"name": "constructor"},
        {"ttl_days": -1},
        {"priority": 101},
        {"confirmation": "magic"},
        {"merge": "eval"},
        {"identity": []},
        {"identity": ["state"]},
        {"identity": ["number", "number"]},
        {"$ref": "https://example.org/test"},
        {"fields": {"x": {"$ref": "file:///tmp/x"}}},
        {"fields": {"__proto__": {"type": "any"}}},
        {"fields": {"x": {"type": "script"}}},
        {"fields": {"x": {"type": "string", "enum": [1]}}},
        {"fields": {"x": {"type": "string", "enum": ["a", "a"]}}},
        {"fields": {"x": {"type": "string", "script": "run"}}},
        {"fields": {"x": {"type": []}}},
        {"description": "z" * 16385},
    ],
)
def test_invalid_definition_never_mutates_partition(change):
    state = {}
    with pytest.raises(HTTPException):
        registry.install(state, EXAMPLE | change)
    assert state == {}


def test_builtin_values():
    for name, data in [
        ("preference", {"domain": "communication", "key": "language", "value": "中文"}),
        ("relationship", {"predicate": "works_at", "target": "org/acme"}),
        ("episode", {"event": "v1", "occurred_at": "2026-01-01T10:00:00+08:00"}),
        (
            "decision",
            {"topic": "storage", "decision": "SQLite", "rationale": ["offline"]},
        ),
    ]:
        assert registry.validate(registry.get({}, name), data) == data
    for name, data in [
        ("preference", {"domain": " ", "key": "language", "value": "中文"}),
        ("relationship", {"predicate": "works_at", "target": "acme"}),
        ("episode", {"event": "v1", "occurred_at": "2026-01-01"}),
        ("decision", {"topic": "storage", "decision": "SQLite", "alternatives": [1]}),
    ]:
        with pytest.raises(HTTPException):
            registry.validate(registry.get({}, name), data)
