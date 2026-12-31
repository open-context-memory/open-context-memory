"""Read a frozen v0.1 turn, then add and remove the new map collections."""

import os
from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4

import pytest

import service
import store
import supabase_local


def legacy_turn():
    # Captured from f059e27, shortened IDs and fixed timestamps.
    timestamp = "2025-01-01T00:00:00.000000+00:00"
    turn = {
        "id": "turn:t",
        "role": "user",
        "content": "bluebird 旧记录",
        "createdAt": timestamp,
    }
    session = {
        "id": "session:s",
        "sessionId": "session:s",
        "scopes": [],
        "metadata": {},
        "turns": [turn],
    }
    row = {
        "scopes": [],
        "labels": [],
        "createdAt": timestamp,
        "writtenAt": timestamp,
        "importance": 1.0,
        "source": {"kind": "turn", "id": "turn:t"},
        "sessionId": "session:s",
        "turnId": "turn:t",
        "id": "memory_chunk:r",
        "kind": "memory_chunk",
        "text": turn["content"],
        "memoryCategory": "knowledge",
        "role": "user",
    }
    return {"sessions": {"session:s": session}, "rows": [row], "judgements": []}


@pytest.mark.parametrize("backend", ["sqlite", "snapshot", "native"])
def test_upgrade_preserves_turn(tmp_path, backend):
    if backend != "sqlite" and os.getenv("TEST_LOCAL_SUPABASE") != "1":
        pytest.skip("requires loopback Supabase")
    with patch.dict(os.environ, MEMORY_DB=str(tmp_path / "legacy.db")):
        for key in (
            "OCM_SUPABASE_MODE",
            "OCM_SUPABASE_URL",
            "SURREALDB_URL",
            "MEMORY_MODEL",
            "MEMORY_EMBED_MODEL",
        ):
            os.environ.pop(key, None)
        if backend != "sqlite":
            os.environ["OCM_SUPABASE_MODE"] = backend
            supabase_local.configure()
        user = uuid4().hex
        legacy = legacy_turn()
        with store.partition(user, "lab") as state:
            state.update(deepcopy(legacy))
        with store.partition(user, "lab") as state:
            assert all(state[k] == v for k, v in legacy.items())
            state["vectors"] = {
                "memory_chunk:r": {"version": "test", "vector": [1.0, 0.0]}
            }
            state["enrichment"] = {"extract:turn:t": {"attempts": 1}}
        with store.partition(user, "lab") as state:
            assert state["vectors"]["memory_chunk:r"]["vector"] == [1.0, 0.0]
            assert state["enrichment"]["extract:turn:t"]["attempts"] == 1
            del state["vectors"], state["enrichment"]
        with store.partition(user, "lab") as state:
            assert all(state[k] == v for k, v in legacy.items())
            assert "vectors" not in state and "enrichment" not in state
        hits = service.dispatch(
            (user, "lab", "admin", "test"), "POST", "/query", {"query": "bluebird"}
        )["hits"]
        assert hits[0]["id"] == "memory_chunk:r"
        with store.partition(user, "other") as state:
            assert not state
