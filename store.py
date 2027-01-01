"""One revisioned JSON snapshot per (user, Context), committed by compare-and-swap.

MEMORY_DB defaults to memory.db. Set SURREALDB_URL (origin), SURREALDB_USER,
SURREALDB_PASS, SURREALDB_NS and SURREALDB_DB (both default to memory) to
use a pre-created SCHEMALESS memory_partition table for snapshots.
"""

import base64
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager

import httpx
import jwt
from fastapi import HTTPException


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _conflict():
    raise HTTPException(409, "Concurrent memory write, retry request")


def _unavailable():
    raise HTTPException(503, "Memory store unavailable")


def _sqlite(key, filename, write=None):
    try:
        with closing(sqlite3.connect(filename, timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS memory_partitions (
                partition_key TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL
            )""")
            if write is None:
                return db.execute(
                    "SELECT revision, payload FROM memory_partitions WHERE partition_key=?",
                    (key,),
                ).fetchone()
            revision, payload = write[:2]
            if revision:
                result = db.execute(
                    """UPDATE memory_partitions SET revision=revision+1, payload=?
                    WHERE partition_key=? AND revision=?""",
                    (payload, key, revision),
                )
            else:
                result = db.execute(
                    """INSERT INTO memory_partitions VALUES (?, 1, ?)
                    ON CONFLICT(partition_key) DO NOTHING""",
                    (key, payload),
                )
            if result.rowcount != 1:
                _conflict()
    except sqlite3.Error:
        _unavailable()


def _projection(key, rows):
    nodes = {}
    graph = {"attributes": [], "relations": []}
    for row in rows:
        if row.get("schema") and row.get("status") != "active":
            continue
        kind = row.get("kind")
        if kind not in ("entity", "attribute", "relation") or row.get("forgottenAt"):
            continue
        scopes = row.get("scopes", [])
        data = {k: v for k, v in row.items() if k != "id"}
        data.update(tenant=key, rowId=row["id"])
        for field in ["entity", "target"] if kind == "relation" else ["entity"]:
            ref = row[field]
            node = hashlib.sha256(_encode([key, scopes, ref]).encode()).hexdigest()
            data[field] = node
            nodes.setdefault(
                node,
                {
                    "tenant": key,
                    "entity": node,
                    "ref": ref,
                    "scopes": scopes,
                    "name": ref.split("/")[-1],
                },
            )
            if kind == "entity":
                nodes[node].update(data, ref=ref)
        if kind != "entity":
            graph[kind + "s"].append(data)
    graph["nodes"] = list(nodes.values())
    encoded = base64.b64encode(_encode(graph).encode()).decode()
    return f"""
        LET $graph = encoding::json::decode(<string>encoding::base64::decode('{encoded}'));
        DELETE memory_relation WHERE tenant='{key}';
        DELETE memory_attribute WHERE tenant='{key}';
        DELETE memory_entity WHERE tenant='{key}';
        FOR $node IN $graph.nodes {{
            CREATE type::record('memory_entity', $node.entity) CONTENT $node;
        }};
        FOR $attr IN $graph.attributes {{
            CREATE memory_attribute CONTENT object::extend($attr, {{entity: type::record('memory_entity', $attr.entity)}});
        }};
        FOR $edge IN $graph.relations {{
            LET $src = type::record('memory_entity', $edge.entity);
            LET $dst = type::record('memory_entity', $edge.target);
            RELATE $src->memory_relation->$dst CONTENT $edge;
        }};
    """


def _surreal(key, url, write=None):
    # Only hex, integers and base64 enter the statement. User-supplied identifiers
    # and JSON must never be interpolated directly into SurrealQL.
    record = "memory_partition:p_" + key
    if write is None:
        sql = f"SELECT rev, payload FROM {record};"
    else:
        revision, payload = write[:2]
        data = base64.b64encode(payload.encode()).decode()
        verb = "UPDATE" if revision else "CREATE"
        predicate = f" WHERE rev={revision}" if revision else ""
        projection = _projection(key, write[2]) if write[2] is not None else ""
        sql = f"""
            BEGIN TRANSACTION;
            LET $saved = ({verb} {record} SET rev={revision + 1}, payload='{data}'{predicate} RETURN rev);
            IF array::len($saved)=0 {{ THROW "stale_partition" }};
            {projection}
            COMMIT TRANSACTION;
        """
    results = surreal_query(url, sql, write=bool(write))
    try:
        if write:
            return
        result = results[0]
        rows = result["result"]
        if not isinstance(rows, list):
            _unavailable()
        if not rows:
            return None
        return int(rows[0]["rev"]), base64.b64decode(
            rows[0]["payload"], validate=True
        ).decode()
    except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError):
        _unavailable()


def _headers(key, address, claim):
    # Local CLI stack only. Never send signed tokens to an arbitrary origin.
    if address != "http://127.0.0.1:54321":
        _unavailable()
    secret = os.getenv("OCM_SUPABASE_JWT_SECRET")
    api_key = os.getenv("OCM_SUPABASE_ANON_KEY")
    if not secret or not api_key:
        _unavailable()
    token = jwt.encode(
        {
            "role": "authenticated",
            "iss": "ocm-local-native"
            if claim == "ocm_native"
            else "ocm-local-snapshot",
            claim: key,
            "exp": int(time.time()) + 60,
        },
        secret,
        algorithm="HS256",
    )
    return {"apikey": api_key, "Authorization": "Bearer " + token}


def _supabase(key, address, write=None):
    params = {"partition_key": "eq." + key, "select": "revision,payload"}
    method, body = "GET", None
    if write:
        revision, payload = write[:2]
        method = "PATCH" if revision else "POST"
        body = {"revision": revision + 1, "payload": payload}
        params["select"] = "revision"
        if revision:
            params["revision"] = f"eq.{revision}"
        else:
            del params["partition_key"]
            body["partition_key"] = key
    try:
        response = httpx.request(
            method,
            address + "/rest/v1/memory_partitions",
            headers={
                **_headers(key, address, "ocm_partition"),
                "Prefer": "return=representation",
            },
            params=params,
            json=body,
            timeout=30,
            trust_env=False,
        )
        if write and response.status_code == 409:
            _conflict()
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list) or len(rows) > 1:
            _unavailable()
        if not rows:
            if write:
                _conflict()
            return None
        rev = rows[0]["revision"]
        if type(rev) is not int or rev < 1:
            _unavailable()
        if write:
            if rev != revision + 1:
                _unavailable()
            return
        payload = rows[0]["payload"]
        if not isinstance(json.loads(payload), dict):
            _unavailable()
        return rev, payload
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise HTTPException(503, "Memory store unavailable") from None


def _records(state):
    """Use stable IDs for entities and preserve sequence and mapping order."""
    records = {}
    for name, value in state.items():
        if isinstance(value, dict):
            items = value.items()
            kind = "map"
        elif isinstance(value, list):
            items = enumerate(value)
            kind = "list"
        else:
            records[name, ""] = (-1, _encode(["scalar", value]))
            continue
        records[name, ""] = (-1, _encode([kind]))
        for pos, (index, entry) in enumerate(items):
            ident = index
            if kind == "map":
                entry = [index, entry]
            elif isinstance(entry, dict) and "id" in entry:
                ident = ["id", entry["id"]]
            item = hashlib.sha256(_encode(ident).encode()).hexdigest()
            if (name, item) in records:
                item += ":" + str(pos)
            records[name, item] = (pos, _encode(entry))
    return records


def _restore(records):
    state = {}
    for (name, item), (pos, content) in sorted(records.items(), key=lambda r: r[1][0]):
        value = json.loads(content)
        if not item:
            state[name] = (
                {} if value[0] == "map" else [] if value[0] == "list" else value[1]
            )
        elif isinstance(state[name], dict):
            state[name][value[0]] = value[1]
        else:
            state[name].append(value)
    return state


def session_mode():
    return os.getenv("OCM_SUPABASE_MODE") == "native-auth"


def _session_origin():
    address = os.getenv("OCM_SUPABASE_URL")
    if address == "http://127.0.0.1:54321":
        return address
    if session_mode() and re.fullmatch(
        r"https://[a-z0-9]{20}\.supabase\.co", address or ""
    ):
        return address
    _unavailable()


def _session_headers(token, space):
    local = _session_origin().startswith("http://")
    api_key = os.getenv(
        "OCM_SUPABASE_ANON_KEY" if local else "OCM_SUPABASE_PUBLISHABLE_KEY"
    )
    if not api_key or (not local and not api_key.startswith("sb_publishable_")):
        _unavailable()
    if not token or not token.isascii() or not token.isprintable():
        raise HTTPException(401, "Invalid session")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", space):
        raise HTTPException(403, "Invalid space")
    return {"apikey": api_key, "Authorization": "Bearer " + token, "x-ocm-space": space}


def session_user(token, space):
    headers = _session_headers(token, space)
    with httpx.Client(
        base_url=_session_origin() + "/rest/v1/",
        headers=headers,
        trust_env=False,
        timeout=10,
    ) as client:
        tenant = _native_request(client, "rpc/memory_tenant", body={})
    if (
        not isinstance(tenant, str)
        or not tenant.startswith("auth:")
        or not tenant.endswith(":" + space)
    ):
        raise HTTPException(403, "Space access denied")
    return tenant.split(":")[1]


def _native_request(client, path, params=None, body=None):
    try:
        response = client.request(
            "GET" if body is None else "POST", path, params=params, json=body
        )
        if response.status_code in (401, 403):
            raise HTTPException(response.status_code, "Session or space denied")
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Memory store unavailable") from None


def _read_records(client, key):
    def version():
        rows = _native_request(
            client, "memory_versions", {"tenant": "eq." + key, "select": "revision"}
        )
        if rows == []:
            return 0
        revision = rows[0]["revision"]
        if type(revision) is not int or revision < 1:
            _unavailable()
        return revision

    try:
        revision = version()
        records = {}
        if revision:
            while True:
                page = _native_request(
                    client,
                    "memory_records",
                    {
                        "tenant": "eq." + key,
                        "select": "collection,item,position,content",
                        "order": "collection.asc,item.asc",
                        "limit": 500,
                        "offset": len(records),
                    },
                )
                if not isinstance(page, list):
                    _unavailable()
                if not page:
                    break
                for row in page:
                    identity = row["collection"], row["item"]
                    if identity in records:
                        _conflict()
                    records[identity] = row["position"], row["content"]
            if version() != revision:
                _conflict()
        return revision, records, _restore(records)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise HTTPException(503, "Memory store unavailable") from None


@contextmanager
def _native(key, headers=None):
    address = _session_origin() if headers else os.getenv("OCM_SUPABASE_URL")

    def connect():
        return httpx.Client(
            base_url=address + "/rest/v1/",
            headers=headers or _headers(key, address, "ocm_native"),
            trust_env=False,
            timeout=30,
        )

    if not address:
        _unavailable()
    with connect() as client:
        revision, before, state = _read_records(client, key)
    yield state
    after = _records(state)
    if before == after:
        return
    body = {
        "expected": revision,
        "changes": [
            {"collection": k[0], "item": k[1], "pos": v[0], "content": v[1]}
            for k, v in after.items()
            if before.get(k) != v
        ],
        "removals": [
            {"collection": name, "item": item}
            for name, item in before.keys() - after.keys()
        ],
    }
    with connect() as client:
        result = _native_request(client, "rpc/memory_commit", body=body)
        if result is False:
            _conflict()
        if result is not True:
            _unavailable()


@contextmanager
def partition(user_id, context_id, *, session=None):
    if session_mode():
        with _native(
            f"auth:{user_id}:{context_id}", _session_headers(session, context_id)
        ) as state:
            yield state
        return
    key = hashlib.sha256(_encode([user_id, context_id]).encode()).hexdigest()
    mode = os.getenv("OCM_SUPABASE_MODE")
    if mode == "native":
        with _native(key) as state:
            yield state
        return
    if mode is not None and (mode != "snapshot" or not os.getenv("OCM_SUPABASE_URL")):
        _unavailable()
    url = os.getenv("SURREALDB_URL")
    backend, address = (
        (_surreal, url) if url else (_sqlite, os.getenv("MEMORY_DB", "memory.db"))
    )
    if "OCM_SUPABASE_URL" in os.environ:
        backend, address = _supabase, os.environ["OCM_SUPABASE_URL"]
        url = None
    revision, before = backend(key, address) or (0, "{}")
    state = json.loads(before)
    graph_before = _encode(state.get("rows", [])) if url else None
    yield state
    after = _encode(state)
    if before != after:
        rows = state.get("rows", [])
        changed = url and _encode(rows) != graph_before
        backend(key, address, (revision, after, rows if changed else None))


def surreal_query(url, sql, write=False):
    try:
        response = httpx.post(
            url.rstrip("/") + "/sql",
            headers={
                "Accept": "application/json",
                "Content-Type": "text/plain",
                "surreal-ns": os.getenv("SURREALDB_NS", "memory"),
                "surreal-db": os.getenv("SURREALDB_DB", "memory"),
            },
            auth=(os.environ["SURREALDB_USER"], os.environ["SURREALDB_PASS"]),
            content=sql,
            timeout=30,
            trust_env=False,
        )
        response.raise_for_status()
        results = response.json()
        if not results:
            _unavailable()
        failures = [r for r in results if r["status"] != "OK"]
        if failures:
            if write and any(
                r.get("kind") in {"AlreadyExists", "Conflict"}
                or (r.get("kind") == "Thrown" and "stale_partition" in r["result"])
                for r in failures
            ):
                _conflict()
            _unavailable()
        return results
    except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError):
        _unavailable()
