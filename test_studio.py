import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import accounts
import auth
import memory_browser
import store

ROOT = "/account/memories"
RECORDS = ROOT + "/records"
SCHEMAS = ROOT + "/schemas"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "studio.db"))
    for key in ("SURREALDB_URL", "OCM_SUPABASE_URL", "OCM_SUPABASE_MODE"):
        monkeypatch.delenv(key, raising=False)
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(memory_browser.router)
    with TestClient(app, headers={"X-OCM": "1"}) as browser:
        yield browser


def register(client, name="alice"):
    response = client.post(
        "/account/register",
        json={
            "email": name + "@example.org",
            "password": "Test12345",
            "confirm": "Test12345",
        },
    )
    response.raise_for_status()
    return response.json()["key"]


def test_personal_schema_isolation(client):
    assert client.get(SCHEMAS).status_code == 401
    key = register(client)
    assert len(client.get(SCHEMAS).json()["schemas"]) == 8
    definition = {
        "name": "ticket",
        "version": 1,
        "fields": {"name": {"type": "string", "required": True}},
    }
    assert client.post(SCHEMAS, json={"definition": definition}).is_success
    body = {"schema": "ticket", "data": {"name": "OCM-31"}}
    response = client.post(RECORDS, json=body).json()["record"]
    assert response["status"] == "active"
    path = RECORDS + "/" + response["id"]
    assert client.get(path).json()["record"] == response
    assert client.get(ROOT).json()["items"] == []
    assert client.get(ROOT + "/" + response["id"]).status_code == 404
    assert client.post(RECORDS, json={**body, "status": "active"}).status_code == 400
    assert client.post(RECORDS, json={**body, "scopes": ["unknown"]}).status_code == 403
    uid = auth.resolve(key)[0]
    register(client, "bob")
    assert len(client.get(SCHEMAS).json()["schemas"]) == 8
    assert client.get(RECORDS, params={"uid": uid}).json()["items"] == []
    assert client.get(path).status_code == 404
    assert client.delete(path).status_code == 404


def test_instruction_confirmation_requires_owner(client):
    key = register(client)
    instruction = {
        "schema": "instruction",
        "data": {"key": "coding", "rule": "Run tests"},
    }
    record = client.post(RECORDS, json=instruction).json()["record"]
    assert record["status"] == "pending"
    path = RECORDS + "/" + record["id"]
    approve = {"action": "approve"}
    assert (
        client.post(
            path, json=approve, headers={"Sec-Fetch-Site": "cross-site"}
        ).status_code
        == 403
    )
    assert client.post(path, json=approve, headers={"X-OCM": "0"}).status_code == 403
    assert client.post(path, json=approve).json()["record"]["status"] == "active"
    assert (
        client.post(path, json={"action": "disable"}).json()["record"]["status"]
        == "disabled"
    )
    assert (
        client.post(path, json={"action": "enable"}).json()["record"]["status"]
        == "active"
    )
    uid = auth.resolve(key)[0]
    with auth._connect(True) as db:
        db.put("principals", user_id=uid, context_id="default", role="reader")
    assert client.get(path).is_success
    assert client.post(path, json={"action": "disable"}).status_code == 403
    assert client.delete(path).status_code == 403
    assert client.post(SCHEMAS, json={}).status_code == 403
    assert client.post(RECORDS, json=instruction).status_code == 403
    client.post("/account/logout")
    assert (
        client.post(
            path, json=approve, headers={"Authorization": "Bearer " + key}
        ).status_code
        == 401
    )


def test_edit_and_forget_record(client):
    register(client)
    data = {"domain": "communication", "key": "language", "value": "en"}
    record = client.post(RECORDS, json={"schema": "preference", "data": data}).json()[
        "record"
    ]
    result = client.post(
        RECORDS + "/" + record["id"],
        json={"action": "edit", "data": data | {"value": "zh"}},
    ).json()["record"]
    path = RECORDS + "/" + result["id"]
    assert client.get(path).json()["history"][0]["id"] == record["id"]
    matches = client.get(
        RECORDS, params={"schema": "preference", "status": "active", "limit": 1}
    ).json()
    assert matches["items"] == [result]
    assert client.delete(path).json()["deleted"] >= 1
    assert client.get(path).status_code == 404


def test_scopes_match_registered_owner(client):
    key = register(client)
    uid = auth.resolve(key)[0]
    with store.partition(uid, "default") as state:
        state["scopes"] = {"/": True, "project/ocm": True, "project/old": False}
    assert client.get(SCHEMAS).json()["scopes"] == ["project/ocm"]
    record = {
        "schema": "fact",
        "subject": "project/ocm",
        "scopes": ["project/ocm"],
        "data": {"key": "database", "value": "SQLite"},
    }
    assert client.post(RECORDS, json=record).json()["record"]["scopes"] == [
        ["project/ocm"]
    ]
    assert (
        client.post(RECORDS, json={**record, "scopes": ["project/old"]}).status_code
        == 403
    )
    register(client, "bob")
    assert client.get(SCHEMAS).json()["scopes"] == []
    assert client.post(RECORDS, json=record).status_code == 403


def test_graph_one_hop_both_directions_before_paging(client):
    register(client)
    for left, right in (("a", "b"), ("b", "c"), ("c", "d")):
        result = client.post(
            RECORDS,
            json={
                "schema": "relationship",
                "subject": "person/" + left,
                "data": {"predicate": "knows", "target": "person/" + right},
            },
        )
        result.raise_for_status()
    params = {"entity": "person/b", "limit": 1}
    graph = client.get(ROOT + "/graph", params=params).json()
    assert graph["nodes"] == ["person/a", "person/b", "person/c", "person/d"]
    assert graph["page"]["totalSize"] == 2
    second = client.get(
        ROOT + "/graph", params=params | {"cursor": graph["page"]["nextCursor"]}
    ).json()
    assert {item["subject"] for item in graph["items"] + second["items"]} == {
        "person/a",
        "person/b",
    }
    register(client, "bob")
    assert client.get(ROOT + "/graph").json()["nodes"] == []
