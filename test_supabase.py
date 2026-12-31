import os
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

import store


def test_fail_closed(monkeypatch):
    monkeypatch.setenv("OCM_SUPABASE_URL", "https://invalid.example")
    with pytest.raises(HTTPException) as exc, store.partition("x", "y"):
        pytest.fail("unexpected fallback")
    assert exc.value.status_code == 503


@pytest.mark.skipif(
    os.getenv("TEST_LOCAL_SUPABASE") != "1", reason="requires local CLI"
)
def test_local_rls_and_sync():
    # Restore environment even if the CLI or test fails.
    from unittest.mock import patch

    import supabase_local

    with patch.dict(os.environ):
        supabase_local.configure()
        verify_sync()


def verify_sync():
    import service

    actor = uuid4().hex
    identity = (actor, "test", "admin", "test")
    body = {"text": "bluebird", "infer": "none"}

    def write():
        return service.dispatch(identity, "POST", "/facts", body.copy(), "once")

    saved = write()
    assert write() == saved
    with (
        pytest.raises(HTTPException) as conflict,
        store.partition(actor, "test") as stale,
    ):
        deleted = service.dispatch(
            identity, "POST", "/forget", {"query": "bluebird", "purge": True}
        )
        assert deleted["deleted"] > 0
        stale["changed"] = True
    assert conflict.value.status_code == 409
    with store.partition(actor, "test") as state:
        assert not state["rows"]
    with store.partition(actor, "other") as state:
        assert not state

    url = os.environ["OCM_SUPABASE_URL"] + "/rest/v1/memory_partitions"
    headers = {"apikey": os.environ["OCM_SUPABASE_ANON_KEY"]}
    with httpx.Client(trust_env=False) as client:
        assert client.get(url, headers=headers).status_code in (401, 403)
        headers["Authorization"] = "Bearer " + store.jwt.encode(
            {"role": "authenticated", "ocm_partition": uuid4().hex},
            os.environ["OCM_SUPABASE_JWT_SECRET"],
            algorithm="HS256",
        )
        response = client.get(url, headers=headers)
        assert response.status_code == 200 and response.json() == []
        assert (
            client.post(
                url,
                headers=headers,
                json={"partition_key": uuid4().hex, "revision": 1, "payload": "{}"},
            ).status_code
            == 403
        )


def test_native_roundtrip_and_fail_closed(monkeypatch):
    data = {
        "sessions": {"中文": {"turns": []}},
        "rows": [{"id": "x"}, {"id": "x"}],
        "scopes": {},
        "judgements": [],
        "other": None,
    }
    assert store._restore(store._records(data)) == data
    monkeypatch.delenv("OCM_SUPABASE_URL", raising=False)
    for mode in ("native", "typo", "snapshot"):
        monkeypatch.setenv("OCM_SUPABASE_MODE", mode)
        with pytest.raises(HTTPException) as exc, store.partition("a", "b"):
            pytest.fail("unexpected fallback")
        assert exc.value.status_code == 503


@pytest.mark.skipif(
    os.getenv("TEST_LOCAL_SUPABASE") != "1", reason="requires local CLI"
)
def test_native_local(monkeypatch):
    import hashlib
    import subprocess
    import sys
    from unittest.mock import patch

    import supabase_local

    monkeypatch.setenv("OCM_SUPABASE_MODE", "native")
    with patch.dict(os.environ):
        supabase_local.configure()
        verify_sync()
        user, space = uuid4().hex, uuid4().hex
        rows = [{"id": str(i), "text": "sky"} for i in range(510)]
        with store.partition(user, space) as state:
            state["rows"] = rows
        with store.partition(user, space) as state:
            assert state["rows"] == rows
            state["rows"][503]["text"] = "updated"
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import store,sys\nwith store.partition(*sys.argv[1:]) as s: assert s['rows'][503]['text']=='updated'",
                user,
                space,
            ],
            check=True,
        )
        address = os.environ["OCM_SUPABASE_URL"]

        def tenant(a, b):
            return hashlib.sha256(store._encode([a, b]).encode()).hexdigest()

        owner = tenant(user, space)
        url = address + "/rest/v1/memory_records"
        with httpx.Client(trust_env=False) as client:
            assert client.get(
                url, headers={"apikey": os.environ["OCM_SUPABASE_ANON_KEY"]}
            ).status_code in (401, 403)
            for other in (tenant(user, "other"), tenant("other", space)):
                headers = store._headers(other, address, "ocm_native")
                for table in ("memory_records", "memory_versions"):
                    response = client.get(
                        address + "/rest/v1/" + table,
                        headers=headers,
                        params={"tenant": "eq." + owner},
                    )
                    assert response.status_code == 200 and response.json() == []
                assert (
                    client.post(
                        url,
                        headers=headers,
                        json={
                            "tenant": owner,
                            "collection": "rows",
                            "item": "unauthorized",
                            "position": 0,
                            "content": "{}",
                        },
                    ).status_code
                    == 403
                )
            headers = store._headers(owner, address, "ocm_native")
            result = client.get(
                url, headers=headers, params={"select": "item", "collection": "eq.rows"}
            )
            assert len(result.json()) == 511
        with store.partition(user, space) as state:
            state.clear()
        with store.partition(user, space) as state:
            assert state == {}


@pytest.mark.skipif(
    os.getenv("TEST_LOCAL_SUPABASE") != "1", reason="requires local CLI"
)
def test_native_legacy_boundary():
    from unittest.mock import patch

    import supabase_local

    with patch.dict(os.environ, OCM_SUPABASE_MODE="native"):
        supabase_local.configure()
        address = os.environ["OCM_SUPABASE_URL"]
        with httpx.Client(base_url=address + "/rest/v1/", trust_env=False) as client:
            key = uuid4().hex + uuid4().hex
            legacy = store._headers(key, address, "ocm_native")
            snapshot = store._headers(key, address, "ocm_partition")
            assert (
                client.post("rpc/memory_tenant", headers=legacy, json={}).json() == key
            )
            assert (
                client.post(
                    "rpc/memory_commit",
                    headers=snapshot,
                    json={"expected": 0, "changes": [], "removals": []},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "memory_partitions",
                    headers=legacy,
                    json={"partition_key": key, "revision": 1, "payload": "{}"},
                ).status_code
                == 403
            )
            for headers in (legacy, snapshot):
                with pytest.raises(HTTPException) as exc:
                    store.session_user(headers["Authorization"][7:], "lab")
                assert exc.value.status_code == 403


def test_hosted_origin_and_credentials(monkeypatch):
    # No network. Check both the authorization RPC and record transport.
    origin = "https://abcdefghijklmnopqrst.supabase.co"
    monkeypatch.setenv("OCM_SUPABASE_MODE", "native-auth")
    monkeypatch.setenv("OCM_SUPABASE_URL", origin)
    monkeypatch.setenv("OCM_SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    requests = []

    def respond(client, method, path, **kwargs):
        assert str(client.base_url) == origin + "/rest/v1/"
        assert client.headers["apikey"] == "sb_publishable_test"
        assert client.headers["Authorization"] == "Bearer synthetic"
        assert not client.follow_redirects
        requests.append(path)
        return httpx.Response(
            200,
            request=httpx.Request(method, origin),
            json={
                "rpc/memory_tenant": "auth:user:lab",
                "memory_versions": [],
                "rpc/memory_commit": True,
            }[path],
        )

    monkeypatch.setattr(httpx.Client, "request", respond)
    assert store.session_user("synthetic", "lab") == "user"
    with store.partition("user", "lab", session="synthetic") as state:
        state["rows"] = []
    assert requests == ["rpc/memory_tenant", "memory_versions", "rpc/memory_commit"]
    with pytest.raises(HTTPException):
        store._headers("key", origin, "ocm_native")
    for url in (
        origin + "/",
        origin + ":443",
        origin + "@example.com",
        "https://short.supabase.co",
        origin + ".invalid",
        origin.replace("https", "http"),
        "https://invalid.example",
    ):
        monkeypatch.setenv("OCM_SUPABASE_URL", url)
        with pytest.raises(HTTPException):
            store.session_user("synthetic", "lab")
    monkeypatch.setenv("OCM_SUPABASE_URL", origin)
    monkeypatch.setenv("OCM_SUPABASE_PUBLISHABLE_KEY", "sb_secret_invalid")
    with pytest.raises(HTTPException):
        store.session_user("synthetic", "lab")
    assert len(requests) == 3
