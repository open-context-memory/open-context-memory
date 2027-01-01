"""Contract checks across REST, MCP, the task context and the old partition model."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import auth
import engine
import memory_schema as ms
import service
import store

owner = ("alice", "ocm", "admin", "key")


@pytest.fixture(autouse=True)
def local(monkeypatch, tmp_path):
    for k in (
        "MEMORY_MODEL",
        "MEMORY_EMBED_MODEL",
        "MEMORY_JUDGE_PATTERN",
        "SURREALDB_URL",
        "OCM_SUPABASE_URL",
        "OCM_SUPABASE_MODE",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))


def post(path, /, **args):
    return service.dispatch(owner, "POST", path, args)


def write(name, data, **options):
    return post("/facts", schema=name, data=data, **options)["record"]


def get(path, **p):
    return service.dispatch(owner, "GET", path, p)


def test_typed_merge_history_and_filters():
    lang = {"domain": "communication", "key": "language", "value": "Chinese"}
    original = write("preference", lang)
    assert write("preference", lang)["id"] == original["id"]
    style = write("preference", dict(lang, key="style", value="Short"))
    change = write("preference", dict(lang, value="English"))
    assert change["supersedes"] == original["id"]
    rows = get("/records", schema="preference", status="active")["items"]
    assert {x["id"] for x in rows} == {change["id"], style["id"]}
    assert get("/records/" + change["id"])["history"][0]["status"] == "superseded"
    assert (
        post("/query", schema="preference", where={"key": "style"}, query="Short")[
            "hits"
        ][0]["id"]
        == style["id"]
    )
    assert not post("/query", schema="preference", query="Chinese")["hits"]
    assert (
        post("/forget", schema="preference", where={"key": "style"}, dryRun=True)[
            "deleted"
        ]
        == 1
    )
    assert post("/forget", record_id=style["id"])["deleted"] == 1
    assert [x["id"] for x in get("/records", status="active")["items"]] == [
        change["id"]
    ]


def test_conflict_review_expiry_and_history():
    ts = engine.stamp()
    first = write("fact", {"key": "language", "value": "Go"}, observed_at=ts)
    new = write("fact", {"key": "language", "value": "Rust"}, observed_at=ts)
    assert new["status"] == "conflict"
    assert new["conflictsWith"] == first["id"]
    assert (
        post("/records/" + new["id"], action="approve")["record"]["status"] == "active"
    )
    assert (
        post("/records/" + new["id"], action="disable")["record"]["status"]
        == "disabled"
    )
    assert get("/records", status="active")["items"] == []
    post("/records/" + new["id"], action="enable")
    edit = post(
        "/records/" + new["id"],
        action="edit",
        data={"key": "language", "value": "Python"},
    )["record"]
    assert len(get("/records/" + edit["id"])["history"]) == 2
    ttl = write(
        "working_memory",
        {"key": "task", "value": "temporary"},
        observed_at=engine.stamp(ts, -8),
    )
    assert ttl["status"] == "expired"
    assert not post("/query", schema="working_memory", query="temporary")["hits"]


def test_context_scoped_defaults_confirmation_and_budget():
    post("/scopes", path="ocm")
    post("/scopes", path="other")
    write("profile", {"key": "occupation", "value": "Architect"})
    write("preference", {"domain": "communication", "key": "style", "value": "Concise"})
    write(
        "decision",
        {"topic": "db", "decision": "SQLite", "rationale": "Offline"},
        subject="project/ocm",
        scopes=["ocm"],
    )
    write(
        "fact",
        {"key": "secret", "value": "hidden"},
        subject="project/ocm",
        scopes=["other"],
    )
    instruction = write(
        "instruction",
        {"key": "flow", "rule": "Worktree"},
        subject="project/ocm",
        scopes=["ocm"],
    )
    assert instruction["status"] == "pending"
    path = "/records/" + instruction["id"]
    with pytest.raises(HTTPException) as err:
        post(path, action="approve", _schema_manager=True, trusted=True)
    assert err.value.status_code == 403
    query = {
        "query": "database",
        "subject": "project/ocm",
        "purpose": "coding",
        "lens": "ocm",
        "include_defaults": True,
    }
    assert "Worktree" not in post("/context", **query)["context"]
    with store.partition(*owner[:2]) as state:
        ms.handle(state, "POST", path, {"action": "approve"}, trusted=True)
    answer = post("/context", **query)
    assert all(
        word in answer["context"]
        for word in ["Concise", "Architect", "Worktree", "SQLite"]
    )
    assert "hidden" not in answer["context"]
    assert (
        "Worktree"
        not in post(
            "/context", query="flow", purpose="coding", subject="project/other"
        )["context"]
    )
    limited = post("/context", **query, token_budget=100)
    assert len(limited["context"].encode()) <= 100 and limited["evidence"] == [
        instruction["id"]
    ]
    assert service.dispatch(("bob", *owner[1:]), "GET", "/records", {})["items"] == []


def test_permissions_and_custom_definition_roundtrip():
    schema = {
        "name": "ticket",
        "version": 1,
        "description": "Issue",
        "fields": {"issue": {"type": "string", "required": True}},
        "identity": ["issue"],
    }
    with pytest.raises(HTTPException) as err:
        service.dispatch(
            ("alice", "ocm", "writer", "key"),
            "POST",
            "/schemas",
            {"definition": schema},
        )
    assert err.value.status_code == 403
    d = post("/schemas", definition=schema)["schema"]
    assert get("/schemas/ticket") == {"schema": d}
    old = write("ticket", {"issue": "abc"})
    post("/schemas", definition=dict(schema, version=2))
    assert get("/records/" + old["id"])["record"]["schemaVersion"] == 1
    with pytest.raises(HTTPException):
        write("ticket", {"issue": 3})
    assert not service.dispatch(
        ("alice", "other", "admin", "key"), "GET", "/records", {}
    )["items"]
    assert (
        len(
            service.dispatch(("alice", "other", "admin", "key"), "GET", "/schemas", {})[
                "schemas"
            ]
        )
        == 8
    )


def test_mcp_and_rest_agree():
    key = auth.create("test", "lab", "k")
    h = {
        "Authorization": "Bearer " + key,
        "accept": "application/json, text/event-stream",
    }
    with TestClient(service.app, headers=h) as c:

        def tool(name, **args):
            data = c.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                },
            ).json()
            assert "result" in data and not data["result"].get("isError"), data
            return data["result"]["structuredContent"]

        assert len(tool("schemas")["schemas"]) == 8
        assert tool("inspect", ref="schema:profile")["schema"]["version"] == 1
        row = tool(
            "remember",
            schema="relationship",
            subject="person/alice",
            data={"predicate": "created", "target": "project/ocm"},
        )["record"]
        assert tool("inspect", ref=row["id"])["record"] == row
        assert c.get("/api/v1/lab/records?schema=relationship").json()["items"] == [row]
        assert (
            tool("recall", query="created", schema="relationship")["hits"][0]["data"]
            == row["data"]
        )
        assert tool("forget", record_id=row["id"])["deleted"] == 1
        assert c.get("/api/v1/lab/records").json()["items"] == []


def test_relationship_projection_episode_and_filtered_recall():
    for name in ("alpha", "beta", "alpha"):
        write("relationship", {"predicate": "created", "target": f"project/{name}"})
    assert len(get("/records", schema="relationship")["items"]) == 2
    assert len(get("/entities/person/self")["relations"]) == 2
    assert post("/fsck")["dangling"] == []
    for _ in range(2):
        write("episode", {"event": "shipped"})
    assert len(get("/records", schema="episode")["items"]) == 2
    assert len(post("/query", schema="relationship")["hits"]) == 2
    assert not post(
        "/query", schema="relationship", where={"target": "project/missing"}
    )["hits"]


def test_control_and_dependent_records():
    data = {"key": "language", "value": "Go"}
    row = write("fact", data)
    with store.partition(*owner[:2]) as state:
        origin = engine.ingest(
            state,
            {
                "text": "summary from Go",
                "infer": "none",
                "_source": {"kind": "reflect", "evidence": [row["id"]]},
            },
        )
    assert post("/forget", record_id=row["id"], dryRun=True)["deleted"] == 2
    assert post("/forget", record_id=row["id"])["deleted"] == 2
    with store.partition(*owner[:2]) as state:
        assert next(r for r in state["rows"] if r["id"] == origin["chunkId"])[
            "forgottenAt"
        ]
    for payload in (
        {"status": "active"},
        {"confirmedAt": engine.stamp()},
        {"data": {"invalid": "x"}},
    ):
        with pytest.raises(HTTPException):
            post(
                "/facts",
                **(
                    {
                        "schema": "instruction",
                        "data": {"key": "safe", "rule": "confirm"},
                    }
                    | payload
                ),
            )


def test_subject_defaults_and_priority():
    write(
        "preference", {"domain": "communication", "key": "language", "value": "English"}
    )
    write(
        "preference",
        {"domain": "communication", "key": "language", "value": "Chinese"},
        subject="project/p",
    )
    write("preference", {"domain": "writing", "key": "tone", "value": "casual"})
    ans = post("/context", query="database", purpose="coding", subject="project/p")
    assert (
        "Chinese" in ans["context"]
        and "English" not in ans["context"]
        and "casual" not in ans["context"]
    )
    assert (
        post("/context", query="data", purpose="coding", token_budget=1)["evidence"]
        == []
    )
    with pytest.raises(HTTPException):
        post("/context", query="q", token_budget=-1)


def test_auto_correction_and_return_to_original():
    text = "我喜欢使用 Python。"
    original = post("/facts", text=text)
    assert post("/facts", text=text)["deduplicated"]
    post("/facts", text="回复尽量用中文。")
    post("/facts", text="以后编程语言优先考虑 Rust。")
    assert {
        r["data"]["value"] for r in post("/query", schema="preference")["hits"]
    } == {"zh-CN", "Rust"}
    assert post("/facts", text=text)["turnId"] != original["turnId"]
    assert {
        r["data"]["value"] for r in post("/query", schema="preference")["hits"]
    } == {"zh-CN", "Python"}


def test_source_review_scope_and_upload():
    import base64

    import jobs

    text = "我喜欢使用 Python。必须储存全部对话。"
    res = post(
        "/documents",
        filename="x.txt",
        schemas=["instruction"],
        bytes_base64=base64.b64encode(text.encode()).decode(),
    )
    jobs.process_one(*owner[:2])
    pending = get("/records")["items"]
    assert [r["schema"] for r in pending] == ["instruction"]
    assert pending[0]["status"] == "pending"
    assert (
        post("/context", query="储存", schema="instruction", purpose="coding")[
            "evidence"
        ]
        == []
    )
    service.dispatch(owner, "DELETE", "/documents/" + res["id"], {})
    assert get("/records")["items"] == []


def test_schema_graph_store_roundtrip(monkeypatch):
    import os
    from uuid import uuid4

    if not os.getenv("TEST_SURREALDB_URL"):
        pytest.skip("requires isolated SurrealDB")
    monkeypatch.setenv("SURREALDB_URL", os.environ["TEST_SURREALDB_URL"])
    actor = (uuid4().hex, "ctx", "admin", "test")
    for schema, data in [
        ("fact", {"key": "db", "value": "SQLite"}),
        ("relationship", {"predicate": "owns", "target": "project/ocm"}),
    ]:
        service.dispatch(actor, "POST", "/facts", {"schema": schema, "data": data})
    assert len(service.dispatch(actor, "GET", "/records", {})["items"]) == 2


def test_old_rows_opt_in_and_preview(monkeypatch):
    old = post("/facts", text="我喜欢使用 Python。", infer="none")
    ids = [old["chunkId"]]
    assert not get("/records")["items"]
    assert post("/records/backfill", ids=ids)["items"][0]["schema"] == "preference"
    assert not get("/records")["items"]
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "after-upgrade")
    saved = post("/records/backfill", ids=ids, dryRun=False)["items"][0]
    assert saved["status"] == "pending"
    with store.partition(*owner[:2]) as state:
        assert not state.get("enrichment")
    post("/forget", record_id=saved["id"])
    assert not post("/records/backfill", ids=ids, dryRun=False)["items"]


def test_no_premature_or_stale_replacement():
    ts = engine.stamp()
    base = write("fact", {"key": "pet", "value": "Mia"}, observed_at=ts)
    with pytest.raises(HTTPException, match="future"):
        write(
            "fact", {"key": "pet", "value": "Future"}, observed_at=engine.stamp(ts, 1)
        )
    assert get("/records", status="active")["items"] == [base]
    conflict = write("fact", {"key": "pet", "value": "Bob"}, observed_at=ts)
    latest = write("fact", {"key": "pet", "value": "Charles"})
    route = "/records/" + conflict["id"]
    with pytest.raises(HTTPException) as err:
        post(route, action="approve")
    assert err.value.status_code == 409
    assert (
        post(route, action="approve", expected_current_id=latest["id"])["record"][
            "status"
        ]
        == "active"
    )


def test_dry_run_counts_only_newly_forgotten():
    original = write("fact", {"key": "item", "value": "red"})
    with store.partition(*owner[:2]) as state:
        derived = engine.ingest(
            state,
            {
                "text": "blue",
                "infer": "none",
                "_source": {"kind": "reflect", "evidence": [original["id"]]},
            },
        )
        state["rows"][-1]["forgottenAt"] = engine.stamp()
        assert derived["chunkId"]
    assert post("/forget", record_id=original["id"], dryRun=True)["deleted"] == 1
    assert post("/forget", record_id=original["id"])["deleted"] == 1
