import pytest
from fastapi import HTTPException

import engine
import enrichment
import transport


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("MEMORY_MODEL", "MEMORY_EMBED_MODEL", "MEMORY_JUDGE_PATTERN"):
        monkeypatch.delenv(name, raising=False)


def tool(state, name="remember", **arguments):
    transport.VALIDATORS[name].validate(arguments)
    method, path = transport.route(name, arguments)
    return engine.handle(state, method, path, arguments)


def person(**kwargs):
    return {"type": "person", "name": "Ada", **kwargs}


def test_graph_aliases_provenance_and_history():
    state = {}
    result = tool(
        state,
        source="meeting-12",
        entities=[
            person(id="a1", aliases=["A"], attributes={"role": "CTO"}),
            {"type": "org", "name": "ACME"},
        ],
        relations=[{"from": "a1", "label": "works_at", "to": "ACME"}],
    )
    (relation,) = result["extraction"]["relations"]
    assert relation["source"] == {
        "kind": "turn",
        "id": result["turnId"],
        "reference": "meeting-12",
    }
    assert (relation["entity"], relation["target"]) == ("person/a1", "org/acme")
    tool(
        state,
        infer="triples",
        triples=[{"entity": person(name="A"), "key": "role", "value": "CEO"}],
    )
    profile = tool(state, "inspect", ref="entity:person/A")
    assert profile["entity"]["name"] == "Ada"
    assert profile["attributes"][0]["value"] == "CEO"
    history = engine.handle(state, "GET", "/entities/person/a1/history", {})["history"]
    assert history[0]["supersedes"] == history[1]["id"]
    assert (
        engine.handle(state, "POST", "/lookup", {"query": "A"})["resolution"]["subject"]
        == "person/a1"
    )


def test_disambiguation_and_scopes():
    state = {}
    tool(state, entities=[person(id="one"), person(id="two")], scope="team")
    result = engine.handle(state, "POST", "/lookup", {"query": "Ada"})
    assert result["resolution"]["ambiguous"]
    assert result["resolution"]["subject"] is None
    assert not result["entities"]["items"]
    with pytest.raises(HTTPException, match="Ambiguous"):
        tool(state, entities=[person()], scope="team")
    result = tool(state, entities=[person()], scope="other")
    assert result["extraction"]["entities"][0]["entity"] == "person/ada"
    with pytest.raises(HTTPException, match="ambiguous"):
        tool(
            state,
            entities=[person(id="one"), person(id="two")],
            relations=[{"from": "Ada", "to": "two", "label": "knows"}],
        )


def test_conflict_resolution_keeps_evidence():
    state = {}
    result = tool(
        state,
        infer="triples",
        triples=[
            {"entity": person(), "key": "role", "value": v} for v in ["CTO", "CFO"]
        ],
    )
    (conflict,) = result["extraction"]["uncertainties"]
    assert conflict["evidence"] == [a["id"] for a in result["extraction"]["attributes"]]
    res = engine.handle(
        state,
        "POST",
        f"/uncertainty/{conflict['id']}/resolve",
        {"acceptedValue": "CEO"},
    )
    assert res["extraction"]["attributes"][0]["source"]["evidence"] == [conflict["id"]]
    assert conflict["resolved"]


def test_consolidation_is_idempotent_and_cascades(monkeypatch):
    state = {}
    tool(state, entities=[person(attributes={"role": "Engineer", "team": "Compiler"})])
    monkeypatch.setattr(engine, "complete", lambda *args: pytest.fail("history sent"))
    (preview,) = tool(state, "reflect", operation="consolidate")["decisions"]
    assert "id" not in preview
    monkeypatch.setattr(enrichment, "allowed", lambda *args: True)

    def unavailable(*args):
        raise HTTPException(502)

    monkeypatch.setattr(engine, "complete", unavailable)
    (result,) = tool(state, "reflect", operation="consolidate", persist=True)[
        "decisions"
    ]
    assert len(result["source"]["evidence"]) == 2
    assert result["text"] == preview["text"]
    assert not tool(state, "reflect", operation="consolidate", persist=True)[
        "decisions"
    ]
    persisted = next(r for r in state["rows"] if r["id"] == result["id"])
    assert persisted["source"] == result["source"]
    tool(state, "forget", query="Compiler")
    assert persisted.get("forgottenAt")


def test_no_cross_scope_summary():
    state = {}
    for scope in ("one", "two"):
        tool(state, entities=[person(attributes={"team": scope})], scope=scope)
    with pytest.raises(HTTPException, match="one scope"):
        tool(state, "reflect", query="Ada", persist=True)
    tool(state, "reflect", query="Ada", persist=True, lens="one")
    assert state["rows"][-1]["scopes"] == [["one"]]


def test_ambiguous_rule_keeps_original_without_false_assignment():
    state = {}
    tool(state, entities=[person(id="one"), person(id="two")])
    result = tool(state, text="Ada is CTO.")
    assert result["extraction"]["uncertainties"][0]["candidates"] == [
        "person/one",
        "person/two",
    ]
    assert not result["extraction"]["attributes"]
    assert state["rows"][-1]["id"] == result["chunkId"]
    assert state["rows"][-1]["text"] == "Ada is CTO."
