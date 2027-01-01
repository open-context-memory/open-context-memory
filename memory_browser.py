"""Cookie-authenticated personal memory browser and schema editor."""

from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request

import accounts
import auth
import engine
import store
from common import clauses, page

router = APIRouter(prefix="/account/memories", dependencies=[Depends(accounts.guard)])
KINDS = {"attribute", "relation", "action", "entity", "memory_chunk", "uncertainty"}


def _owner(request: Request):
    with auth._connect() as db:
        uid = accounts._uid(db, request)
        _, allowed = accounts._browser_key(db, uid)
        required = {"memory:read"}
        if request.method == "DELETE":
            required.add("memory:forget")
        elif request.method == "POST":
            required.add("memory:write")
        if not required <= allowed:
            raise HTTPException(403, "当前账号无此权限")
        return uid


def _summary(state, row):
    src = row["source"]
    origin = src["kind"]
    if origin == "document":
        doc = state.get("documents", {}).get(src["id"])
        label = "文档 · " + doc["title"] if doc else "文档已移除"
    elif origin == "turn":
        label = "会话 · " + row["sessionId"]
    else:
        label = {
            "reflect": "反思",
            "resolution": "冲突裁定",
            "consolidation": "整合",
            "elaboration": "推演",
        }.get(origin, origin)
    return {
        k: row[k] for k in ("id", "kind", "text", "createdAt", "memoryCategory")
    } | {"source": label}


def _original(state, row):
    src = row["source"]
    if src["kind"] == "turn":
        session = state.get("sessions", {}).get(row["sessionId"], {})
        return next(
            (t["content"] for t in session.get("turns", []) if t["id"] == src["id"]),
            None,
        )
    if src["kind"] == "document":
        doc = state.get("documents", {}).get(src["id"])
        pos = src.get("chunk")
        if (
            doc
            and not doc.get("forgottenAt")
            and doc.get("version") == src.get("version")
            and isinstance(pos, int)
            and 0 <= pos < len(doc["chunks"])
        ):
            return doc["chunks"][pos]
        return None
    if src["kind"] == "resolution" and isinstance(src.get("claim"), str):
        return src["claim"]
    return None


def _locate(rows, identifier):
    for row in rows:
        if row["id"] == identifier and not row.get("schema"):
            return row
    raise HTTPException(404, "未找到记忆")


def _older(state, row):
    if row["kind"] not in ("attribute", "entity"):
        return []
    # Keep the ingest order for facts observed at the same instant, just as snapshot does.
    result = []
    for r in sorted(state["rows"], key=lambda r: r["createdAt"]):
        if r["id"] == row["id"]:
            break
        if (
            not r.get("schema")
            and r["kind"] == row["kind"]
            and r["entity"] == row["entity"]
            and r.get("key") == row.get("key")
            and r["scopes"] == row["scopes"]
            and not r.get("forgottenAt")
        ):
            result.append(r)
    return result[::-1]


@router.get("")
def memories(
    uid: str = Depends(_owner),
    q: str = "",
    kind: str = "",
    limit: int = 50,
    cursor: str = "",
):
    if kind and kind not in KINDS:
        raise HTTPException(400, "未知记忆类型")
    query = q.strip().casefold()
    with store.partition(uid, accounts.CONTEXT) as state:
        matches = []
        for row in engine.snapshot(state.get("rows", []), {}):
            if row.get("schema") or (kind and row["kind"] != kind):
                continue
            item = _summary(state, row)
            if query and not any(
                query in field.casefold()
                for field in (
                    row["text"],
                    row.get("entity", ""),
                    row.get("target", ""),
                    item["source"],
                )
            ):
                continue
            matches.append(item)
        items, meta = page(
            matches,
            {"kind": kind, "q": query, "limit": limit, "cursor": cursor, "count": True},
        )
        return {"items": items, "page": meta}


def _studio(uid, method, path, data):
    import enrichment
    import memory_schema

    with store.partition(uid, accounts.CONTEXT) as state:
        for group in clauses(data.get("scopes")):
            if any(s != "/" and not state.get("scopes", {}).get(s) for s in group):
                raise HTTPException(403, "请先注册作用域")
        # Only the cookie-authenticated owner with write access can approve.
        result = memory_schema.handle(
            state, method, path, data, trusted=method == "POST"
        )
        if method == "GET" and path == "/schemas":
            result["scopes"] = sorted(
                name
                for name, active in state.get("scopes", {}).items()
                if active and name != "/"
            )
        if method != "GET":
            state["requests"] = {}
            enrichment.schedule(state)
        return result


@router.get("/schemas")
def schemas(uid: str = Depends(_owner)):
    return _studio(uid, "GET", "/schemas", {})


@router.post("/schemas")
def install(body: dict, uid: str = Depends(_owner)):
    return _studio(uid, "POST", "/schemas", {"definition": body.get("definition")})


@router.get("/records")
def records(request: Request, uid: str = Depends(_owner)):
    params = {
        key: value
        for key, value in request.query_params.items()
        if key in {"schema", "subject", "status", "q", "limit", "cursor"}
    }
    return _studio(uid, "GET", "/records", params)


@router.get("/graph")
def graph(
    uid: str = Depends(_owner),
    entity: str = "",
    q: str = "",
    limit: int = 25,
    cursor: str = "",
):
    """Include both incoming and outgoing edges, before paging or text filtering."""
    import memory_schema

    with store.partition(uid, accounts.CONTEXT) as state:
        edges = [
            row
            for row in state.get("rows", [])
            if row.get("schema") == "relationship"
            and not row.get("forgottenAt")
            and memory_schema.status(row) == "active"
        ]
        nodes = sorted(
            {name for row in edges for name in (row["subject"], row["data"]["target"])}
        )
        if entity:
            edges = [
                row
                for row in edges
                if entity in (row["subject"], row["data"]["target"])
            ]
        params = {"q": q, "cursor": cursor, "limit": limit, "entity": entity}
        result = memory_schema.handle({"rows": edges}, "GET", "/records", params)
        return {**result, "nodes": nodes}


@router.post("/records")
def create_record(body: dict, uid: str = Depends(_owner)):
    if body.keys() - {"schema", "schema_version", "subject", "data", "scopes"}:
        raise HTTPException(400, "不支持的记忆字段")
    return _studio(uid, "POST", "/records", body)


@router.get("/records/{identifier}")
def record(identifier: str, uid: str = Depends(_owner)):
    return _studio(uid, "GET", "/records/" + identifier, {})


@router.post("/records/{identifier}")
def review(identifier: str, body: dict, uid: str = Depends(_owner)):
    if body.keys() - {"action", "data", "expected_current_id"}:
        raise HTTPException(400, "不支持的操作字段")
    return _studio(uid, "POST", "/records/" + identifier, body)


@router.delete("/records/{identifier}")
def forget_record(identifier: str, uid: str = Depends(_owner)):
    return _studio(uid, "DELETE", "/records/" + identifier, {})


@router.get("/{identifier}")
def memory(identifier: str, uid: str = Depends(_owner)):
    with store.partition(uid, accounts.CONTEXT) as state:
        rows = engine.snapshot(state.get("rows", []), {})
        row = _locate(rows, identifier)
        related = {row.get("entity"), row.get("target")} - {None}
        relations = [
            {"from": r["entity"], "label": r["label"], "to": r["target"]}
            for r in rows
            if not r.get("schema")
            and r["kind"] == "relation"
            and r["scopes"] == row["scopes"]
            and (r["entity"] in related or r["target"] in related)
        ]
        history = [
            {k: r[k] for k in ("id", "text", "createdAt")} for r in _older(state, row)
        ]
        return _summary(state, row) | {
            "original": _original(state, row),
            "history": history,
            "relations": relations,
        }


@router.delete("/{identifier}")
def retire(identifier: str, uid: str = Depends(_owner)):
    with store.partition(uid, accounts.CONTEXT) as state:
        records = state.get("rows", [])
        target = _locate(engine.snapshot(records, {}), identifier)
        dependents = defaultdict(list)
        for r in records:
            for evidence in r["source"].get("evidence", []):
                dependents[evidence].append(r["id"])
        pending = [identifier, *[r["id"] for r in _older(state, target)]]
        if target["kind"] == "attribute":
            pending.extend(
                r["id"]
                for r in records
                if r["kind"] == "uncertainty"
                and r.get("entity") == target["entity"]
                and r.get("key") == target["key"]
                and r["scopes"] == target["scopes"]
                and r["createdAt"] <= target["createdAt"]
            )
        removed = set()
        while pending:
            current = pending.pop()
            if current not in removed:
                removed.add(current)
                pending.extend(dependents[current])
        now = engine.stamp()
        count = 0
        for r in records:
            if r["id"] in removed and not r.get("forgottenAt"):
                r["forgottenAt"] = now
                count += 1
        # Stored responses to earlier idempotent requests may contain the old row.
        state["requests"] = {}
        import enrichment

        enrichment.schedule(state)
        return {"deleted": count}
