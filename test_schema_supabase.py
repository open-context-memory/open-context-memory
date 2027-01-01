"""Memory Schema compatibility for native Supabase records and local session RPCs."""

import os
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

import schema_registry
import service
import store
import supabase_local
from test_supabase_auth import membership, signup

TEMPLATE = {
    "name": "ticket",
    "version": 1,
    "fields": {"number": {"type": "integer", "required": True}},
    "identity": ["number"],
}


def test_native_versioned_schema_collection():
    state = {"rows": [], "sessions": {}}
    original = store._records(state)
    schema_registry.install(state, TEMPLATE)
    schema_registry.install(state, dict(TEMPLATE, version=2))
    saved = store._records(state)
    assert {key for key in saved if key not in original} == {
        key for key in saved if key[0] == "schemas"
    }
    assert saved["schemas", ""] == (-1, '["map"]')
    assert store._restore(saved) == state


@pytest.mark.skipif(
    os.getenv("TEST_LOCAL_SUPABASE") != "1", reason="local Supabase required"
)
def test_session_schema_map_roundtrip_and_rpc_guard(tmp_path):
    with patch.dict(
        os.environ, OCM_SUPABASE_MODE="native-auth", MEMORY_DB=str(tmp_path / "auth.db")
    ):
        supabase_local.configure()
        with (
            httpx.Client(
                base_url="http://127.0.0.1:54321",
                headers={"apikey": os.environ["OCM_SUPABASE_ANON_KEY"]},
                trust_env=False,
            ) as db,
            TestClient(service.app) as app,
        ):
            uid, headers = signup(db)
            membership(uid)
            try:
                _exercise_schemas(db, app, uid, headers)
            finally:
                membership(uid, False)


def _exercise_schemas(db, app, uid, headers):
    # Session clients may use preinstalled schemas. The API declines admin operations.
    api = "/api/v1/lab"
    assert (
        app.post(
            api + "/schemas", headers=headers, json={"definition": TEMPLATE}
        ).status_code
        == 403
    )
    token = headers["Authorization"].removeprefix("Bearer ")
    with store.partition(uid, "lab", session=token) as state:
        first = schema_registry.install(state, TEMPLATE)
        latest = schema_registry.install(state, dict(TEMPLATE, version=2))
    with store.partition(uid, "lab", session=token) as state:
        assert schema_registry.get(state, "ticket", 1) == first
        assert schema_registry.get(state, "ticket") == latest
    result = app.get(api + "/schemas/ticket", headers=headers)
    assert result.json() == {"schema": latest}
    response = app.post(
        api + "/records",
        headers=headers,
        json={"schema": "ticket", "data": {"number": 42}},
    )
    assert response.json()["record"]["schemaVersion"] == 2
    records = "/rest/v1/memory_records"
    rpc = "/rest/v1/rpc/memory_commit"
    blocked = {**headers, "X-OCM-Space": "blocked"}
    params = {"collection": "eq.schemas"}
    assert db.get(records, headers=blocked, params=params).json() == []
    assert len(db.get(records, headers=headers, params=params).json()) == 2
    before = db.get("/rest/v1/memory_versions", headers=headers).json()[0]["revision"]
    marker = {"collection": "schemas", "pos": -1, "item": "", "content": '["list"]'}
    for change in (marker, dict(marker, pos=0, item="b" * 64, content='["ticket",[]]')):
        body = {"expected": before, "changes": [change], "removals": []}
        assert db.post(rpc, headers=headers, json=body).status_code == 400
    assert (
        db.get("/rest/v1/memory_versions", headers=headers).json()[0]["revision"]
        == before
    )
    with store.partition(uid, "lab", session=token) as state:
        del state["schemas"]
    assert db.get(records, headers=headers, params=params).json() == []
