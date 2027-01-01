"""Schema extraction works offline, including untrusted sources and model completion."""

import pytest

import engine
import enrichment
import jobs
import schema_classifier as classifier
import service
import store

OWNER = ("account", "workspace", "admin", "test")


@pytest.fixture(autouse=True)
def local(monkeypatch, tmp_path):
    for key in (
        "SURREALDB_URL",
        "OCM_SUPABASE_MODE",
        "OCM_SUPABASE_URL",
        "MEMORY_JUDGE_PATTERN",
        "MEMORY_MODEL",
        "MEMORY_EMBED_MODEL",
        "MEMORY_ENRICHMENT_MODE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("MEMORY_ENRICHMENT_ASYNC", "true")
    monkeypatch.setenv("MEMORY_MODEL_URL", "https://chat.invalid/v1")


def post(path, **kwargs):
    return service.dispatch(OWNER, "POST", path, kwargs)


def records(**kwargs):
    return service.dispatch(OWNER, "GET", "/records", kwargs)["items"]


def test_offline_multiple_templates_and_corrections():
    text = (
        "我叫 Longkeyy，是一名软件架构师。我喜欢使用 Python，回复尽量用中文。"
        "目前正在开发 Open Context Memory，决定使用 SQLite 作为默认数据库，因为希望用户开箱即用。"
    )
    preview = post("/facts", text=text, infer="preview")
    assert len(preview["candidates"]) == 7
    assert not records()
    response = post("/facts", text=text)
    assert len(response["records"]) == 7
    assert all(r["source"]["id"] == response["turnId"] for r in records())
    post("/facts", text="以后编程语言优先考虑 Rust。")
    post("/facts", text="这个项目使用 Go。", subject="project/ocm")
    assert records(schema="fact", subject="project/ocm")[0]["data"] == {
        "key": "language",
        "value": "Go",
    }
    active = records(schema="preference", status="active")
    assert {x["data"]["value"] for x in active} == {"Rust", "zh-CN"}
    assert records(status="superseded")[0]["data"]["value"] == "Python"
    assert records(schema="decision")[0]["data"]["rationale"] == "希望用户开箱即用"


def test_english_style_and_language_are_independent():
    post("/facts", text="Alex prefers Chinese. Alex prefers short replies.")
    rows = records(schema="preference", subject="person/alex")
    assert {x["data"]["key"] for x in rows} == {"language", "style"}
    assert all(x["status"] == "pending" for x in rows)
    assert (
        len(classifier.classify("I prefer Chinese. I am a writer.", hint="profile"))
        == 1
    )
    assert (
        classifier.classify("I prefer Chinese.", subject="project/demo")[0]["subject"]
        == "project/demo"
    )
    assert not classifier.classify("Unknown", hint="custom")


def test_typed_evidence_and_instructions():
    for text in (
        "Yesterday I updated the index.",
        "当前任务：测试流水线",
        "必须始终检查来源",
    ):
        post("/facts", text=text)
    assert records(schema="episode") and records(schema="working_memory")
    rule = records(schema="instruction")[0]
    assert rule["status"] == "pending"
    with store.partition(*OWNER[:2]) as state:
        inv = enrichment.inventory(state)
        assert rule["id"] not in inv["embedding"]
        assert all("schema" not in r for r in inv["extract"].values())


def mock_model(monkeypatch):
    monkeypatch.setenv("MEMORY_MODEL", "enabled")
    monkeypatch.setattr(
        engine,
        "_model_extract",
        lambda text: [
            {
                "entity": {"name": "Jo", "type": "person"},
                "key": "preference",
                "value": "short replies",
            },
            {
                "entity": {"name": "Jo", "type": "person"},
                "key": "location",
                "value": "London",
            },
        ],
    )


def test_model_evidence_dedup_and_legacy(monkeypatch):
    mock_model(monkeypatch)
    out = post("/facts", text="Jo likes brevity")
    old = post("/facts", text="Historical")
    with store.partition(*OWNER[:2]) as state:
        for row in state["rows"]:
            if row["turnId"] == old["turnId"]:
                row.pop("schemaEligible", None)
    enrichment.drain(*OWNER[:2])
    target = records(schema="fact")
    assert len(target) == 1 and target[0]["data"]["value"] == "London"
    assert target[0]["source"]["id"] == out["turnId"]
    assert target[0]["source"]["inferred"] and target[0]["source"]["evidence"]
    assert all(row["status"] == "pending" for row in records(schema="preference"))
    count = len(records())
    monkeypatch.setenv("MEMORY_MODEL", "new")
    enrichment.drain(*OWNER[:2])
    assert len(records()) == count
    post("/forget", record_id=target[0]["id"])
    monkeypatch.setenv("MEMORY_MODEL", "again")
    enrichment.drain(*OWNER[:2])
    assert not records(schema="fact")


def test_model_document_allowlist(monkeypatch):
    mock_model(monkeypatch)
    doc = post("/documents", file=b"Jo details", schemas=["fact"])
    jobs.process_one(*OWNER[:2])
    enrichment.drain(*OWNER[:2])
    found = records()
    assert len(found) == 1 and found[0]["schema"] == "fact"
    assert found[0]["status"] == "pending"
    assert found[0]["source"]["id"] == doc["id"]
    assert found[0]["source"]["evidence"] == [doc["id"] + ":0"]
