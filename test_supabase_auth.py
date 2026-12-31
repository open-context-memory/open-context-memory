"""Only synthetic identities on the dedicated loopback stack."""

import os
import secrets
import subprocess
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

import service
import store
import supabase_local


def membership(uid, grant=True):
    user = UUID(uid)
    sql = (
        f"insert into public.memory_memberships values ('{user}', 'lab')"
        if grant
        else f"delete from public.memory_memberships where user_id='{user}' and space='lab'"
    )
    subprocess.run(
        [
            "docker",
            "exec",
            "supabase_db_ocm-local-dev",
            "psql",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            sql,
        ],
        check=True,
        capture_output=True,
    )


def signup(client):
    result = client.post(
        "/auth/v1/signup",
        json={
            "email": f"{uuid4().hex}@example.com",
            "password": secrets.token_urlsafe(24),
        },
    )
    assert result.status_code == 200
    data = result.json()
    return data["user"]["id"], {
        "Authorization": "Bearer " + data["access_token"],
        "X-OCM-Space": "lab",
    }


def tool(app, headers, name, **args):
    return app.post(
        "/mcp",
        headers={**headers, "accept": "application/json, text/event-stream"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
    )


@pytest.mark.skipif(
    os.getenv("TEST_LOCAL_SUPABASE") != "1", reason="local Supabase required"
)
def test_auth_sessions(tmp_path):
    with patch.dict(
        os.environ, OCM_SUPABASE_MODE="native-auth", MEMORY_DB=str(tmp_path / "auth.db")
    ):
        os.environ.pop("OCM_SUPABASE_JWT_SECRET", None)
        supabase_local.configure()
        assert "OCM_SUPABASE_JWT_SECRET" not in os.environ
        with (
            httpx.Client(
                base_url="http://127.0.0.1:54321",
                headers={"apikey": os.environ["OCM_SUPABASE_ANON_KEY"]},
                trust_env=False,
            ) as db,
            TestClient(service.app) as app,
        ):
            uid, a = signup(db)
            other, b = signup(db)
            membership(uid)
            membership(other)
            try:
                check_sessions(db, app, uid, a, b)
            finally:
                membership(uid, False)
                membership(other, False)


def check_sessions(db, app, uid, a, b):
    api = "/api/v1/lab"
    records = "/rest/v1/memory_records"
    rpc = "/rest/v1/rpc/memory_commit"
    body = {"text": "cerulean", "infer": "none"}
    assert app.post(api + "/facts", headers=a, json=body).is_success
    assert tool(app, a, "recall", query="cerulean").json()["result"][
        "structuredContent"
    ]["hits"]
    assert not tool(app, b, "recall", query="cerulean").json()["result"][
        "structuredContent"
    ]["hits"]
    assert not tool(app, b, "remember", text="marigold").json()["result"]["isError"]
    result = app.post(api + "/query", headers=a, json={"query": "marigold"})
    assert result.is_success and "marigold" not in result.text
    assert app.get(api + "/me", headers=a).json()["principalId"] == uid
    assert app.get(api + "/keys", headers=a).status_code == 403
    assert app.get("/account/me", headers=a).status_code == 404
    key = "auth:" + uid + ":lab"
    verify_write_gate(db, a, key)
    # Exercise the stricter authenticated RPC independently of local compatibility mode.
    token = a["Authorization"].removeprefix("Bearer ")
    with store.partition(uid, "lab", session=token) as state:
        row_id = state["rows"][0]["id"]
        state["vectors"] = {row_id: {"version": "test", "vector": [1.0, 0.0]}}
        state["enrichment"] = {row_id: {"attempts": 1}}
    with store.partition(uid, "lab", session=token) as state:
        assert state["vectors"][row_id]["vector"] == [1.0, 0.0]
        assert state["enrichment"][row_id]["attempts"] == 1
        del state["vectors"], state["enrichment"]
    params = {"tenant": "eq." + key}
    assert db.get(records, headers=a, params=params).json()
    denied = {**a, "X-OCM-Space": "blocked"}
    assert app.post("/api/v1/blocked/facts", headers=a, json=body).status_code == 403
    assert app.get("/api/v1/blocked/me", headers=a).status_code == 403
    assert tool(app, denied, "remember", text="test").status_code == 403
    assert tool(app, denied, "recall", query="test").status_code == 403
    commit = {"expected": 0, "changes": [], "removals": []}
    assert db.post(rpc, headers=denied, json=commit).status_code == 403
    for h in (b, denied):
        assert db.get(records, headers=h, params=params).json() == []
        assert (
            db.post(
                records,
                headers=h,
                json={
                    "tenant": key,
                    "collection": "rows",
                    "item": "bad",
                    "position": 0,
                    "content": "{}",
                },
            ).status_code
            == 403
        )
        assert (
            db.post(
                "/rest/v1/memory_memberships",
                headers=h,
                json={"user_id": uid, "space": "blocked"},
            ).status_code
            == 403
        )
    for h in ({}, {"Authorization": "Bearer invalid"}):
        assert app.get(api + "/me", headers=h).status_code == 401
        assert tool(app, h, "recall", query="test").status_code == 401
        assert db.get(records, headers=h).status_code in (401, 403)
        assert db.post(rpc, headers=h, json=commit).status_code in (401, 403)
    membership(uid, False)
    assert app.get(api + "/me", headers=a).status_code == 403
    assert db.get(records, headers=a).json() == []
    assert db.post(rpc, headers=a, json=commit).status_code == 403
    membership(uid)
    assert app.get(api + "/me", headers=a).status_code == 200
    assert db.post("/auth/v1/logout", headers=a).is_success
    assert app.get(api + "/me", headers=a).status_code in (401, 403)
    assert tool(app, a, "remember", text="again").status_code in (401, 403)
    assert db.get(records, headers=a).json() == []
    assert db.post(rpc, headers=a, json=commit).status_code == 403


def verify_write_gate(db, headers, tenant):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    versions = "/rest/v1/memory_versions"
    records = "/rest/v1/memory_records"
    rpc = "/rest/v1/rpc/memory_commit"
    params = {"tenant": "eq." + tenant}

    def revision():
        return db.get(versions, headers=headers, params=params).json()[0]["revision"]

    before = revision()
    for path, fields in (
        (versions, {"revision": 77}),
        (
            records,
            {"collection": "probe", "item": "one", "position": 0, "content": "null"},
        ),
    ):
        assert (
            db.post(
                path, headers=headers, json={"tenant": tenant, **fields}
            ).status_code
            == 403
        )
        assert (
            db.patch(path, headers=headers, params=params, json=fields).status_code
            == 403
        )
        assert db.delete(path, headers=headers, params=params).status_code == 403
    assert revision() == before
    assert (
        db.post(
            "/rest/v1/memory_partitions",
            headers=headers,
            json={"partition_key": tenant, "revision": 1, "payload": "{}"},
        ).status_code
        == 403
    )

    bad = {"collection": "rows", "item": "a" * 64, "pos": 0, "content": "null"}
    for change in (
        bad,
        {**bad, "collection": "unknown"},
        {**bad, "collection": "vectors", "content": '["id", [0]]'},
        {**bad, "collection": "enrichment", "content": '["id", false]'},
        {**bad, "item": "invalid"},
        {**bad, "content": "{}", "tenant": "other"},
    ):
        response = db.post(
            rpc,
            headers=headers,
            json={"expected": before, "changes": [change], "removals": []},
        )
        assert response.status_code == 400
    assert revision() == before
    barrier = Barrier(2)

    def commit(item):
        barrier.wait(timeout=5)
        result = db.post(
            rpc,
            headers=headers,
            json={
                "expected": before,
                "changes": [
                    {
                        "collection": "rows",
                        "item": item,
                        "pos": 1000,
                        "content": '{"id":"test"}',
                    }
                ],
                "removals": [],
            },
        )
        assert result.status_code == 200
        return result.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        wins = list(pool.map(commit, ["a" * 64, "b" * 64]))
    assert sorted(wins) == [False, True]
    assert revision() == before + 1
    probe = {**params, "position": "eq.1000", "select": "item"}
    winner = ["a" * 64, "b" * 64][wins.index(True)]
    assert db.get(records, headers=headers, params=probe).json() == [{"item": winner}]
    assert (
        db.post(
            rpc,
            headers=headers,
            json={
                "expected": before + 1,
                "changes": [],
                "removals": [{"collection": "rows", "item": winner}],
            },
        ).json()
        is True
    )
    assert db.get(records, headers=headers, params=probe).json() == []
    assert revision() == before + 2
