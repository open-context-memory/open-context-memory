"""No external credentials, requests or implicit history backfill."""

import json

import httpx
import pytest
from fastapi import HTTPException

import engine
import models


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    for key in (
        "MEMORY_MODEL",
        "MEMORY_MODEL_URL",
        "MEMORY_MODEL_KEY",
        "MEMORY_EMBED_MODEL",
        "MEMORY_EMBED_URL",
        "MEMORY_EMBED_KEY",
        "MEMORY_RERANK",
        "MEMORY_ENRICHMENT_MODE",
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    calls = []

    def post(url, *, headers, json, **kw):
        calls.append((url, headers, json))
        payload = (
            {"data": [{"index": 0, "embedding": [3, 4]}]}
            if url.endswith("/embeddings")
            else {"choices": [{"message": {"content": "ok"}}]}
        )
        return httpx.Response(200, request=httpx.Request("POST", url), json=payload)

    monkeypatch.setattr(httpx, "post", post)
    return calls


@pytest.mark.parametrize(
    "chat,embedding", [(False, False), (True, False), (False, True), (True, True)]
)
def test_independent_endpoints(monkeypatch, setup, chat, embedding):
    monkeypatch.setenv("MEMORY_MODEL_URL", "https://chat.invalid/v1")
    monkeypatch.setenv("MEMORY_MODEL_KEY", "chat-only")
    monkeypatch.setenv("MEMORY_EMBED_URL", "https://embed.invalid/v1/")
    monkeypatch.setenv("MEMORY_EMBED_KEY", "embed-only")
    if chat:
        monkeypatch.setenv("MEMORY_MODEL", "llm")
        assert engine.complete("system", "test") == "ok"
        url, headers, payload = setup[-1]
        assert url == "https://chat.invalid/v1/chat/completions"
        assert headers == {"Authorization": "Bearer chat-only"}
        assert payload["model"] == "llm"
    if embedding:
        monkeypatch.setenv("MEMORY_EMBED_MODEL", "embed")
        assert models.embed("test") == [3, 4]
        url, headers, payload = setup[-1]
        assert url == "https://embed.invalid/v1/embeddings"
        assert headers == {"Authorization": "Bearer embed-only"}
        assert payload == {"model": "embed", "input": ["test"]}
    assert bool(models.version("extract")) == chat
    assert bool(models.version("embedding")) == embedding
    assert len(setup) == chat + embedding


def test_key_inheritance_requires_same_endpoint(monkeypatch, setup):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://host.invalid/openai")
    monkeypatch.setenv("OPENAI_API_KEY", "default")
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "e")
    monkeypatch.setenv("MEMORY_MODEL", "c")
    models.embed("a")
    assert setup[-1][1] == {"Authorization": "Bearer default"}
    monkeypatch.setenv("MEMORY_MODEL_URL", "https://host.invalid/other")
    engine.complete("s", "a")
    assert setup[-1][1] == {}
    monkeypatch.setenv("MEMORY_MODEL_KEY", "custom")
    models.embed("b")
    assert setup[-1][1] == {"Authorization": "Bearer custom"}
    previous = models.version("embedding")
    monkeypatch.setenv("MEMORY_EMBED_URL", "https://host.invalid/third")
    models.embed("c")
    assert setup[-1][1] == {}
    assert previous != models.version("embedding")
    monkeypatch.setenv("MEMORY_ENRICHMENT_MODE", "offline")
    assert models.version("embedding") == models.version("extract") == ""
    with pytest.raises(HTTPException):
        models.embed("d")
    assert len(setup) == 4


def row(i, text):
    return {
        "id": str(i),
        "text": text,
        "kind": "memory_chunk",
        "importance": 1,
        "createdAt": engine.stamp(),
    }


def test_vector_reuse_and_duplicate_visibility(monkeypatch, setup):
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "v1")
    monkeypatch.setenv("MEMORY_EMBED_URL", "https://host.invalid/v1")
    rows = [row(1, "private"), row(2, "other"), row(3, "public")]
    rows[2]["scopes"] = [["public"]]
    state = {"rows": rows}
    for r in rows:
        models.index(state, r, [3, 4])
    state = json.loads(json.dumps(state))
    query = {"query": "synonym", "mode": "vector"}
    hits = engine.recall(state, query, rows)["hits"]
    assert [hit["id"] for hit in hits] == ["1", "3"]
    assert [call[2]["input"] for call in setup] == [["synonym"]]
    assert (
        len(engine.recall(state, dict(query, includeDuplicates=True), rows)["hits"])
        == 3
    )
    assert engine.recall(state, query, rows[1:])["hits"][0]["text"] == "other"
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "v2")
    assert not engine.recall(state, query, rows)["hits"]
    assert len(setup) == 3


@pytest.mark.parametrize("bad", [None, [], [True], [0], ["NaN"], [1e309]])
def test_invalid_vector_and_outage(monkeypatch, bad):
    monkeypatch.setenv("MEMORY_EMBED_MODEL", "e")
    monkeypatch.setenv("MEMORY_EMBED_URL", "https://host.invalid/v1")
    rows = [row(1, "local result")]
    state = {"rows": rows}
    models.index(state, rows[0], [1, 2])

    def post(url, **kw):
        if bad is None:
            raise httpx.ConnectError("offline")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            content=json.dumps({"data": [{"index": 0, "embedding": bad}]}),
        )

    monkeypatch.setattr(httpx, "post", post)
    assert engine.recall(state, {"query": "local"}, rows)["hits"]
    with pytest.raises(HTTPException) as exc:
        models.embed("query")
    assert exc.value.status_code == 502


def test_local_rerank(monkeypatch):
    rows = [row(1, "one three two"), row(2, "one two three")]
    state = {"rows": rows}
    assert engine.recall(state, {"query": "one two"}, rows)["hits"][0]["id"] == "1"
    monkeypatch.setenv("MEMORY_RERANK", "true")
    assert engine.recall(state, {"query": "one two"}, rows)["hits"][0]["id"] == "2"
