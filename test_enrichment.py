import json

import httpx
import pytest
from fastapi import HTTPException

import enrichment
import service
import store

OWNER = ("person", "context", "admin", "test")


def call(path, **kwargs):
    return service.dispatch(OWNER, "GET" if path == "/status" else "POST", path, kwargs)


def db():
    return store.partition(*OWNER[:2])


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in (
        "SURREALDB_URL",
        "OCM_SUPABASE_MODE",
        "OCM_SUPABASE_URL",
        "MEMORY_MODEL",
        "MEMORY_EMBED_MODEL",
        "MEMORY_ENRICHMENT_MODE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "raw.db"))
    monkeypatch.setenv("MEMORY_ENRICHMENT_ASYNC", "true")
    monkeypatch.setenv("MEMORY_MODEL_URL", "http://chat.invalid/v1")
    monkeypatch.setenv("MEMORY_EMBED_URL", "http://embed.invalid/v1")
    calls = []

    def post(url, **kw):
        with db() as state:
            assert (state.get("sessions") and state.get("rows")) or state.get(
                "documents"
            )
        calls.append((url, kw["json"]))
        data = (
            {"data": [{"index": 0, "embedding": [1, 2]}]}
            if "embed" in url
            else {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "triples": [
                                        {
                                            "entity": {"name": "Jo", "type": "person"},
                                            "key": "color",
                                            "value": "blue",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            }
        )
        return httpx.Response(200, json=data, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    return calls


@pytest.mark.parametrize(
    "chat,embedding", [(False, False), (True, False), (False, True), (True, True)]
)
def test_combined(isolated, monkeypatch, chat, embedding):
    if chat:
        monkeypatch.setenv("MEMORY_MODEL", "a")
    if embedding:
        monkeypatch.setenv("MEMORY_EMBED_MODEL", "b")
    saved = call("/facts", text="Jo works at Acme")
    assert not isolated
    assert call("/facts", text="Jo works at Acme")["turnId"] == saved["turnId"]
    enrichment.drain(*OWNER[:2])
    with db() as state:
        assert len(state["sessions"][saved["sessionId"]]["turns"]) == 1
        assert any(r["kind"] == "relation" for r in state["rows"])
        assert any(r.get("value") == "blue" for r in state["rows"]) == chat
        assert bool(state.get("vectors")) == embedding
    count = len(isolated)
    enrichment.drain(*OWNER[:2])
    assert len(isolated) == count
    assert call("/query", query="Jo")["hits"]
    assert len(isolated) == count + int(embedding)
    if embedding:
        assert isolated[-1][1]["input"] == ["Jo"]


def test_consent_and_version(isolated, monkeypatch):
    call("/facts", text="historical")
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "b")
    enrichment.drain(*OWNER[:2])
    assert not isolated
    with pytest.raises(HTTPException):
        service.dispatch(
            ("person", "context", "reader", "test"), "POST", "/enrich", {"kind": "all"}
        )
    call("/enrich", kind="embedding")
    enrichment.drain(*OWNER[:2])
    assert len(isolated) == 1
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "c")
    enrichment.drain(*OWNER[:2])
    assert len(isolated) == 2
    monkeypatch.setenv("MEMORY_EMBED_URL", "http://other.invalid")
    enrichment.drain(*OWNER[:2])
    assert len(isolated) == 2
    assert call("/status")["embedding"]["counts"] == {"missing": 1}


def test_restart_retry_delete(isolated, monkeypatch):
    monkeypatch.setenv("MEMORY_MODEL", "a")
    monkeypatch.setenv("MEMORY_ENRICHMENT_RETRY", "1")
    call("/facts", text="private")

    def offline(*a, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "post", offline)
    enrichment.drain(*OWNER[:2])
    with db() as state:
        job = next(
            j for k, j in state["enrichment"].items() if k.startswith("extract:")
        )
        assert job["attempts"] == 1
        job.update(status="running", next=0)
    enrichment.drain(*OWNER[:2])
    assert call("/status")["extract"]["counts"] == {"failed": 1}
    assert call("/query", query="private")["hits"]
    call("/enrich", kind="extract")

    def delete(text):
        call("/forget", query="private", purge=True)
        return [
            {
                "entity": {"type": "person", "name": "Jo"},
                "key": "role",
                "value": "ghost",
            }
        ]

    monkeypatch.setattr("engine._model_extract", delete)
    enrichment.drain(*OWNER[:2])
    with db() as state:
        assert not state["rows"] and not state["enrichment"]


def test_sync_commit(isolated, monkeypatch):
    monkeypatch.setenv("MEMORY_MODEL", "a")
    monkeypatch.setenv("MEMORY_ENRICHMENT_ASYNC", "false")
    call("/facts", text="raw")
    assert call("/status")["extract"]["counts"] == {"done": 1}


def test_manual_and_derived_consent(isolated, monkeypatch):
    monkeypatch.setenv("MEMORY_MODEL", "a")
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "b")
    monkeypatch.setenv("MEMORY_ENRICHMENT_MODE", "manual")
    call("/facts", text="sensitive")
    monkeypatch.setenv("MEMORY_ENRICHMENT_MODE", "auto")
    call("/reflect", query="sensitive", persist=True)
    enrichment.drain(*OWNER[:2])
    assert not isolated
    monkeypatch.setenv("MEMORY_ENRICHMENT_MODE", "manual")
    call("/enrich", kind="all")
    enrichment.drain(*OWNER[:2])
    assert call("/status")["embedding"]["counts"].keys() == {"done"}
    count = len(isolated)
    call("/enrich", kind="all")
    enrichment.drain(*OWNER[:2])
    assert len(isolated) == count


def test_document_index_and_retire(isolated, monkeypatch):
    import jobs

    monkeypatch.setenv("MEMORY_MODEL", "a")
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "b")
    doc = call("/documents", file=b"marker")
    jobs.process_one(*OWNER[:2])
    enrichment.drain(*OWNER[:2])
    with db() as state:
        assert doc["id"] + ":0" in state["vectors"]
        assert any(row.get("value") == "blue" for row in state["rows"])
    call("/reflect", query="marker", persist=True)
    service.dispatch(OWNER, "DELETE", "/documents/" + doc["id"], {})
    enrichment.drain(*OWNER[:2])
    with db() as state:
        assert not state["vectors"] and not state["rows"]
