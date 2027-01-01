"""Typed records live in the same versioned partition as their evidence."""

import hashlib
import json
import math
from copy import deepcopy

from fastapi import HTTPException

import engine
import schema_registry as registry
from common import clauses, page


def _check(condition, message, code=422):
    if not condition:
        raise HTTPException(code, message)


def _json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _subject(value):
    _check(
        isinstance(value, str)
        and 0 < len(value) <= 256
        and value.strip()
        and not any(ord(c) < 32 for c in value),
        "Invalid subject",
    )
    parts = value.strip().split("/")
    _check(
        len(parts) <= 2
        and all(s.strip() and s.strip() not in (".", "..") for s in parts),
        "Expected type/id",
    )
    if len(parts) == 1:
        parts.insert(0, "person" if parts[0] == "self" else "entity")
    return engine.ref({"type": parts[0], "name": parts[1]})


def status(row, now=None):
    if row.get("validUntil", "~") <= (now or engine.stamp()) and row["status"] in (
        "active",
        "disabled",
        "pending",
        "conflict",
    ):
        return "expired"
    return row["status"]


def _rows(state):
    return (
        r for r in state.get("rows", []) if r.get("schema") and not r.get("forgottenAt")
    )


def _retire_derived(state, roots, *, dry=False):
    removed = set(roots)
    changed = set(roots)
    now = engine.stamp()
    while True:
        extra = [
            r
            for r in state.get("rows", [])
            if r["id"] not in removed
            and removed.intersection(r["source"].get("evidence", []))
        ]
        if not extra:
            break
        for r in extra:
            if not r.get("forgottenAt"):
                changed.add(r["id"])
                if not dry:
                    r["forgottenAt"] = now
            removed.add(r["id"])
    return changed


def _activate(state, row):
    for old in _rows(state):
        if (
            old["id"] != row["id"]
            and old["slot"] == row["slot"]
            and old["status"] in ("active", "disabled")
        ):
            old["status"] = "superseded"
            row["supersedes"] = old["id"]
            _retire_derived(state, [old["id"]])
    row["status"] = "active"


def write(state, p, *, source=None, trusted=False, inferred=False, explicit=True):
    definition = registry.get(state, p.get("schema"), p.get("schema_version"))
    name = definition["name"]
    data = registry.validate(definition, p.get("data"))
    entity = _subject(p.get("subject", "person/self"))
    scopes = clauses(p.get("scopes", p.get("scope")))
    scopes = [list(group) for group in sorted({tuple(sorted(set(g))) for g in scopes})]
    if scopes == [["/"]]:
        scopes = []
    labels = p.get("labels", [])
    _check(
        isinstance(labels, list)
        and all(
            isinstance(x, str) and "=" in x and not x.startswith("_") for x in labels
        ),
        "Invalid labels",
    )
    if name == "relationship":
        data["target"] = _subject(data["target"])
    now = engine.stamp()
    ts = engine.stamp(p.get("observed_at")) if p.get("observed_at") else now
    _check(ts <= now, "A future observation cannot replace current memory")
    confidence = p.get("confidence", 1.0) if inferred else 1.0
    _check(
        type(confidence) in (int, float)
        and math.isfinite(confidence)
        and 0 <= confidence <= 1,
        "Invalid confidence",
    )
    identifier = engine.uid("record")
    keys = definition["identity"]
    identity = {k: data[k] for k in keys}
    if definition["merge"] == "append":
        identity = identifier
    elif definition["merge"] == "set" and not keys:
        identity = data
    slot = hashlib.sha256(_json([name, entity, scopes, identity]).encode()).hexdigest()
    if source is None:
        source = {"kind": "manual" if trusted else "api"}
        if "source" in p:
            source["reference"] = engine.required(p, "source")
    source = deepcopy(source)
    row = {
        "id": identifier,
        "schema": name,
        "schemaVersion": definition["version"],
        "subject": entity,
        "entity": entity,
        "kind": "attribute",
        "key": "schema:" + slot,
        "value": data,
        "slot": slot,
        "data": data,
        "status": "active",
        "scopes": scopes,
        "labels": labels,
        "importance": 1.0,
        "confidence": confidence,
        "source": source,
        "createdAt": ts,
        "writtenAt": now,
        "memoryCategory": {
            "profile": "identity",
            "preference": "identity",
            "working_memory": "context",
        }.get(name, "knowledge"),
        "text": f"{entity} {name} {_json(data)}",
    }
    if source.get("kind") == "turn":
        row["turnId"] = source["id"]
        if source.get("sessionId"):
            row["sessionId"] = source["sessionId"]
        row["enhanced"] = True
    if source.get("kind") == "document":
        row["documentId"] = source["id"]
    if name in ("episode", "relationship"):
        del row["value"], row["key"]
        if name == "episode":
            row.update(
                kind="action",
                verb=data["event"],
                occurredAt=engine.stamp(data.get("occurred_at", ts)),
            )
        else:
            row.update(kind="relation", target=data["target"], label=data["predicate"])
    if definition["ttl_days"]:
        row["validUntil"] = engine.stamp(ts, definition["ttl_days"])
    if (
        name == "instruction"
        or definition["confirmation"] == "always"
        or (
            inferred
            and (
                confidence < 0.75
                or (definition["confirmation"] == "inferred" and not explicit)
            )
        )
    ):
        row["status"] = "pending"
    if inferred and source.get("kind") == "document":
        row["status"] = "pending"
    same = [r for r in _rows(state) if r["slot"] == slot]
    current = next(
        (r for r in reversed(same) if status(r, now) in ("active", "disabled")), None
    )
    if inferred:
        for old in reversed(same):
            if old["source"] == source and _json(old["data"]) == _json(data):
                return old
    if current:
        if (
            current["schemaVersion"] == row["schemaVersion"]
            and _json(current["data"]) == _json(data)
            and not p.get("_editing")
        ):
            return current
        if (
            ts <= current["createdAt"]
            or current["status"] == "disabled"
            or definition["merge"] == "set"
            or (inferred and (not explicit or source.get("kind") == "document"))
        ):
            row.update(status="conflict", conflictsWith=current["id"])
        elif row["status"] == "pending":
            row["replaces"] = current["id"]
    if row["status"] == "active" and status(row, now) != "expired":
        _activate(state, row)
    state.setdefault("rows", []).append(row)
    return row


def ingest_candidates(state, candidates, *, source, scopes, observed_at, labels):
    result = []
    for candidate in candidates:
        try:
            row = write(
                state,
                dict(
                    candidate,
                    scopes=scopes,
                    labels=labels or [],
                    observed_at=observed_at,
                ),
                source=source,
                inferred=True,
                explicit=candidate.get("explicit") is True
                and source.get("kind") == "turn",
            )
        except HTTPException:
            # An invalid inferred candidate cannot discard the user's original.
            continue
        result.append(row)
    return result


def matches(row, p):
    if p.get("schema") and row.get("schema") != p["schema"]:
        return False
    if p.get("subject") and row.get("subject") != _subject(p["subject"]):
        return False
    where = p.get("where", {})
    _check(isinstance(where, dict), "Expected field filters")
    return all(
        k in row.get("data", {}) and _json(row["data"][k]) == _json(v)
        for k, v in where.items()
    )


def _public(row):
    return {
        k: v
        for k, v in row.items()
        if k not in ("slot", "value", "key", "importance", "entity")
    } | {"status": status(row)}


def forget(state, targets, dry=False):
    ids = {r["id"] for r in targets}
    if not dry:
        now = engine.stamp()
        for r in targets:
            r["forgottenAt"] = now
        state["requests"] = {}
    ids = _retire_derived(state, ids, dry=dry)
    return {"deleted": len(ids)}


def _backfill(state, p):
    """Classify selected legacy evidence locally. Never scan the entire history implicitly."""
    from schema_classifier import classify

    ids = p.get("ids")
    _check(
        isinstance(ids, list)
        and 1 <= len(ids) <= 50
        and all(isinstance(i, str) for i in ids),
        "Select 1 to 50 source IDs",
    )
    dry = p.get("dryRun", True)
    available = {
        row["id"]: row
        for row in engine.snapshot(state.get("rows", []), p)
        if not row.get("schema")
        and row["kind"] in ("memory_chunk", "attribute", "relation", "action")
    }
    _check(set(ids) <= available.keys(), "Unknown source", 404)
    results = []
    for ident in dict.fromkeys(ids):
        row = available[ident]
        if row["kind"] == "memory_chunk":
            candidates = classify(row["text"])
        else:
            if row["kind"] == "attribute":
                name = "profile" if row.get("memoryCategory") == "identity" else "fact"
                fields = {"key": row["key"], "value": row["value"]}
            elif row["kind"] == "relation":
                name = "relationship"
                fields = {"predicate": row["label"], "target": row["target"]}
            else:
                name = "episode"
                fields = {"event": row["verb"], "occurred_at": row["occurredAt"]}
            candidates = [{"subject": row["entity"], "schema": name, "data": fields}]
        source = {"kind": "backfill", "evidence": [ident]}
        if row.get("documentId"):
            source["documents"] = [row["documentId"]]
        for item in candidates:
            item.update(confidence=0.65, explicit=False)
            if dry:
                results.append(dict(item, source=source))
            else:
                # Replaying a backfill must not restore deleted or rejected records.
                if any(
                    old.get("schema") == item["schema"]
                    and old["source"] == source
                    and old["data"] == item["data"]
                    for old in state.get("rows", [])
                ):
                    continue
                results.extend(
                    _public(r)
                    for r in ingest_candidates(
                        state,
                        [item],
                        source=source,
                        scopes=row["scopes"],
                        observed_at=row["createdAt"],
                        labels=row.get("labels", []),
                    )
                )
    return {"dryRun": dry, "items": results}


def handle(state, method, path, p, *, trusted=False, manager=False):
    parts = path.strip("/").split("/")
    if path == "/records/backfill" and method == "POST":
        _check(manager, "Admin key required", 403)
        return _backfill(state, p)
    if parts[0] == "schemas":
        if method == "GET":
            if len(parts) == 1:
                return {"schemas": registry.catalog(state)}
            _check(len(parts) == 2, "Unknown schema path", 404)
            version = p.get("version")
            if isinstance(version, str) and version.isdecimal():
                version = int(version)
            return {"schema": registry.get(state, parts[1], version)}
        _check(method == "POST" and len(parts) == 1, "Invalid schema operation", 405)
        return {"schema": registry.install(state, p.get("definition"))}
    _check(parts[0] == "records" and len(parts) <= 2, "Unknown route", 404)
    if len(parts) == 1:
        if method == "POST":
            _check(
                not set(p)
                - {
                    "schema",
                    "schema_version",
                    "data",
                    "subject",
                    "source",
                    "scopes",
                    "scope",
                    "labels",
                    "observed_at",
                },
                "Unknown record field",
            )
            return {"record": _public(write(state, p, trusted=trusted))}
        _check(method == "GET", "Invalid operation", 405)
        query = p.get("q", "").casefold()
        rows = [
            _public(r)
            for r in _rows(state)
            if engine.eligible(r, p)
            and matches(r, p)
            and (not p.get("status") or status(r) == p["status"])
            and query in r["text"].casefold()
        ]
        items, meta = page(
            sorted(rows, key=lambda r: r["writtenAt"], reverse=True),
            dict(p, count=True),
        )
        return {"items": items, "page": meta}
    row = next(
        (r for r in _rows(state) if r["id"] == parts[1] and engine.eligible(r, p)), None
    )
    _check(row, "Unknown record", 404)
    if method == "GET":
        history = [
            _public(r)
            for r in _rows(state)
            if r["slot"] == row["slot"] and r["id"] != row["id"]
        ]
        return {"record": _public(row), "history": history[::-1]}
    if method == "DELETE":
        return forget(state, [row])
    _check(method == "POST", "Invalid operation", 405)
    action = p.get("action")
    current = status(row)
    if row["schema"] == "instruction":
        _check(trusted, "Only the signed-in owner can change instructions", 403)
    if action in ("approve", "reject"):
        _check(
            trusted or manager,
            "Owner approval required",
            403,
        )
        _check(current in ("pending", "conflict"), "Record not awaiting review", 409)
        if action == "approve":
            live = next(
                (
                    r["id"]
                    for r in _rows(state)
                    if r["slot"] == row["slot"] and status(r) in ("active", "disabled")
                ),
                None,
            )
            expected = p.get(
                "expected_current_id", row.get("conflictsWith", row.get("replaces"))
            )
            _check(live == expected, "当前值已变化，请刷新后核对记录再确认", 409)
            _activate(state, row)
            row["confirmedAt"] = engine.stamp()
        else:
            row["status"] = "rejected"
    elif action == "disable":
        _check(current == "active", "Not active", 409)
        row["status"] = "disabled"
        _retire_derived(state, [row["id"]])
    elif action == "enable":
        _check(current == "disabled", "Not disabled", 409)
        _activate(state, row)
    elif action == "edit":
        _check(current == "active", "Only active records can be edited", 409)
        definition = registry.get(state, row["schema"], row["schemaVersion"])
        data = registry.validate(definition, p.get("data"))
        _check(
            all(
                _json(data[k]) == _json(row["data"][k]) for k in definition["identity"]
            ),
            "Identity fields are immutable",
        )
        updated = write(
            state,
            {
                "schema": row["schema"],
                "schema_version": row["schemaVersion"],
                "data": data,
                "subject": row["subject"],
                "scopes": row["scopes"],
                "labels": row["labels"],
                "_editing": True,
            },
            trusted=trusted,
        )
        if updated["slot"] != row["slot"]:
            # Editing an append-only event creates a revision of this event.
            updated["slot"] = row["slot"]
            if "key" in updated:
                updated["key"] = row["key"]
            if updated["status"] == "active":
                _activate(state, updated)
        row = updated
    else:
        raise HTTPException(422, "Unknown record action")
    return {"record": _public(row)}
