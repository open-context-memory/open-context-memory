import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import accounts
import oauth_service as oauth

web = {"X-OCM": "1"}
aud = "http://127.0.0.1:18120/mcp"
redirect = "http://127.0.0.1:43123/callback"
verifier = "a" * 50
proof = (
    base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    .decode()
    .rstrip("=")
)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("SURREALDB_URL", raising=False)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "accounts.db"))
    monkeypatch.setenv("OCM_PUBLIC_URL", aud[:-4])
    monkeypatch.delenv("MEMORY_SECURE_COOKIE", raising=False)
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(oauth.router)
    client = TestClient(app)
    response = client.post(
        "/oauth/register", json={"redirect_uris": [redirect], "client_name": "Test"}
    )
    assert response.status_code == 201
    cid = response.json()["client_id"]
    payload = {
        "email": "test@example.net",
        "password": "test12345",
        "confirm": "test12345",
    }
    assert client.post("/account/register", json=payload, headers=web).is_success
    return client, {
        "client_id": cid,
        "redirect_uri": redirect,
        "resource": aud,
        "state": "example",
        "response_type": "code",
        "code_challenge": proof,
        "code_challenge_method": "S256",
        "scope": "memory:read memory:write",
    }


def approve(c, p):
    auth = c.get("/oauth/authorize", params=p, follow_redirects=False)
    handle = parse_qs(urlsplit(auth.headers["location"]).query)["consent"][0]
    url = "/account/consent/" + handle
    info = c.get(url, headers=web).json()
    assert info["redirectUri"] == redirect
    body = {"allow": True, "scopes": info["scopes"]}
    response = c.post(url, json=body, headers=web)
    fields = parse_qs(urlsplit(response.json()["redirect"]).query)
    assert fields["state"] == ["example"]
    assert fields["iss"] == [aud[:-4]]
    assert c.post(url, json=body, headers=web).status_code == 400
    return {
        "client_id": p["client_id"],
        "grant_type": "authorization_code",
        "resource": p["resource"],
        "code": fields["code"][0],
        "code_verifier": verifier,
        "redirect_uri": redirect,
    }


def test_grants(setup):
    c, p = setup
    data = approve(c, p)
    assert (
        c.post("/oauth/token", data=data | {"code_verifier": "b" * 50}).status_code
        == 400
    )
    assert (
        c.post(
            "/oauth/token", data=data | {"resource": aud[:-4] + "/api/v1"}
        ).status_code
        == 400
    )
    pair = c.post("/oauth/token", data=data).json()
    token = pair["access_token"]
    mcp = {"path": "/mcp"}
    assert "memory:write" in oauth.resolve(token, mcp)[2]
    with pytest.raises(HTTPException):
        oauth.resolve(token, {"path": "/api/v1/default/query"})
    apps = c.get("/account/apps", headers=web).json()["apps"]
    url = "/account/apps/" + apps[0]["id"]
    other = TestClient(c.app)
    assert other.post(
        "/account/register",
        json={"email": "b@example.com", "password": "example1", "confirm": "example1"},
        headers=web,
    ).is_success
    assert other.delete(url, headers=web).status_code == 404
    assert c.put(url, headers=web, json={"scopes": ["memory:read"]}).is_success
    assert oauth.resolve(token, mcp)[2] == {"memory:read"}
    assert (
        c.put(
            url, headers=web, json={"scopes": ["memory:read", "memory:write"]}
        ).status_code
        == 400
    )
    assert c.delete(url, headers=web).is_success
    with pytest.raises(HTTPException):
        oauth.resolve(token, mcp)
    assert c.post("/oauth/token", data=data).status_code == 400


def test_replay(setup):
    c, p = setup
    data = approve(c, p)
    pair = c.post("/oauth/token", data=data).json()
    req = {
        "grant_type": "refresh_token",
        "client_id": p["client_id"],
        "resource": aud,
        "refresh_token": pair["refresh_token"],
    }
    rotated = c.post("/oauth/token", data=req).json()
    assert rotated["refresh_token"] != pair["refresh_token"]
    assert c.post("/oauth/token", data=req).status_code == 400
    with pytest.raises(HTTPException):
        oauth.resolve(rotated["access_token"], {"path": "/mcp"})
    data = approve(c, p)
    assert c.post("/oauth/token", data=data).is_success
    assert c.post("/oauth/token", data=data).status_code == 400


def test_invalid(setup):
    c, p = setup
    for uri in (
        "javascript:alert(1)",
        "http://example.org",
        "https://foo@host",
        "https://host/#x",
    ):
        assert (
            c.post("/oauth/register", json={"redirect_uris": [uri]}).status_code == 400
        )
    assert (
        c.get(
            "/oauth/authorize", params=p | {"redirect_uri": redirect + "suffix"}
        ).status_code
        == 400
    )
    for params in [
        {"scope": "grant:manage"},
        {"code_challenge_method": "plain"},
        {"resource": "https://evil.example/mcp"},
    ]:
        assert (
            "error="
            in c.get(
                "/oauth/authorize", params=p | params, follow_redirects=False
            ).headers["location"]
        )


def test_rest_and_mcp_scope_boundary(setup):
    from service import app

    browser, params = setup
    params["resource"] = aud[:-4] + "/api/v1"
    params["scope"] = "memory:read memory:forget"
    grant = approve(browser, params)
    result = browser.post("/oauth/token", data=grant).json()
    headers = {"Authorization": "Bearer " + result["access_token"]}
    with TestClient(app) as client:
        assert "resource_metadata" in client.get("/mcp").headers["www-authenticate"]
        assert client.get("/mcp", headers=headers).status_code == 401
        path = "/api/v1/default"
        assert client.get(path + "/me", headers=headers).json()["effectiveGrants"] == [
            "memory:forget",
            "memory:read",
        ]
        assert (
            client.post(
                path + "/keys", headers=headers, json={"name": "other"}
            ).status_code
            == 403
        )
        denied = client.post(path + "/facts", headers=headers, json={"text": "hello"})
        assert (
            denied.status_code == 403
            and "memory:write" in denied.headers["www-authenticate"]
        )
        assert client.post(
            path + "/forget", headers=headers, json={"query": "hello", "dryRun": True}
        ).is_success
        assert (
            client.post(
                path + "/reflect",
                headers=headers,
                json={"query": "hello", "persist": True},
            ).status_code
            == 403
        )


def test_mcp_oauth_discovery_and_login(setup, monkeypatch):
    from service import app

    monkeypatch.delenv("MEMORY_EMBED_MODEL", raising=False)
    browser, params = setup
    base = aud[:-4]
    with TestClient(app, base_url=base) as client:
        headers = {"Accept": "application/json, text/event-stream"}

        def rpc(method, params):
            return client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            )

        init = {
            "protocolVersion": "2025-06-18",
            "clientInfo": {"name": "test", "version": "1"},
            "capabilities": {},
        }
        response = rpc("initialize", init)
        assert response.status_code == 401
        metadata_url = base + "/.well-known/oauth-protected-resource/mcp"
        challenge = response.headers["www-authenticate"]
        assert challenge.startswith("Bearer ")
        assert 'scope="memory:read memory:write"' in challenge
        assert f'resource_metadata="{metadata_url}"' in challenge
        resource = client.get(metadata_url).json()
        assert resource["resource"] == aud
        assert resource["authorization_servers"] == [base]
        server = client.get(base + "/.well-known/oauth-authorization-server").json()
        assert server["issuer"] == base
        assert server["device_authorization_endpoint"] == base + "/oauth/device/code"
        assert client.get("/device").headers["content-type"].startswith("text/html")
        assert server["authorization_endpoint"] == base + "/oauth/authorize"
        assert "S256" in server["code_challenge_methods_supported"]

        registered = client.post(
            server["registration_endpoint"],
            json={"redirect_uris": [redirect], "token_endpoint_auth_method": "none"},
        )
        assert registered.status_code == 201
        params["client_id"] = registered.json()["client_id"]
        grant = approve(browser, params)
        pair = client.post(server["token_endpoint"], data=grant).json()
        headers["Authorization"] = "Bearer " + pair["access_token"]
        initialized = rpc("initialize", init).json()["result"]
        assert "tools" in initialized["capabilities"]
        call = {"name": "recall", "arguments": {"query": "test", "mode": "bm25"}}
        result = rpc("tools/call", call).json()["result"]
        assert result["structuredContent"]["hits"] == []

        apps = browser.get("/account/apps", headers=web).json()["apps"]
        assert browser.delete("/account/apps/" + apps[0]["id"], headers=web).is_success
        assert rpc("tools/call", call).status_code == 401


def test_codex_loopback_port(setup):
    c, params = setup
    registration = c.post(
        "/oauth/register", json={"redirect_uris": ["http://127.0.0.1/callback"]}
    )
    params["client_id"] = registration.json()["client_id"]
    for uri in (redirect + "/other", redirect.replace("127.0.0.1", "localhost")):
        assert (
            c.get("/oauth/authorize", params=params | {"redirect_uri": uri}).status_code
            == 400
        )
    grant = approve(c, params)
    changed = grant | {"redirect_uri": redirect.replace("43123", "43124")}
    assert c.post("/oauth/token", data=changed).json()["error"] == "invalid_grant"
    assert c.post("/oauth/token", data=grant).is_success


@pytest.fixture
def device(setup):
    c, params = setup
    metadata = c.get("/.well-known/oauth-authorization-server").json()
    assert oauth.DEVICE_GRANT in metadata["grant_types_supported"]
    registration = c.post(
        metadata["registration_endpoint"],
        json={
            "client_name": "Terminal",
            "grant_types": [oauth.DEVICE_GRANT, "refresh_token"],
        },
    ).json()
    assert registration["redirect_uris"] == []
    endpoint = metadata["device_authorization_endpoint"]
    client = {"client_id": registration["client_id"], "resource": aud}
    response = c.post(endpoint, data=client | {"scope": params["scope"]})
    assert response.headers["cache-control"] == "no-store"
    info = response.json()
    assert info["verification_uri"] == aud[:-4] + "/device"
    assert info["expires_in"] == 600 and info["interval"] == 5
    poll = client | {
        "grant_type": oauth.DEVICE_GRANT,
        "device_code": info["device_code"],
    }
    return c, poll, {"user_code": info["user_code"].replace("-", "").lower()}


lookup_url = "/account/device/lookup"
confirm_url = "/account/device/confirm"


def test_device_grant(device):
    c, poll, code = device
    assert c.post("/oauth/token", data=poll).json()["error"] == "authorization_pending"
    assert c.post("/oauth/token", data=poll).json()["error"] == "slow_down"
    assert c.post(lookup_url, json=code).status_code == 403
    other = TestClient(c.app)
    assert other.post(lookup_url, headers=web, json=code).status_code == 401
    info = c.post(lookup_url, headers=web, json=code).json()
    assert info["name"] == "Terminal" and info["resource"] == aud
    assert info["scopes"] == ["memory:read", "memory:write"]
    assert "device_code" not in info
    confirm = {"allow": True, "scopes": ["memory:read"], "handle": info["handle"]}
    assert other.post(
        "/account/login",
        headers=web,
        json={"email": "test@example.net", "password": "test12345"},
    ).is_success
    assert other.post(confirm_url, headers=web, json=confirm).status_code == 400
    excess = confirm | {"scopes": ["memory:read", "memory:forget"]}
    assert c.post(confirm_url, headers=web, json=excess).status_code == 400
    assert c.post(confirm_url, headers=web, json=confirm).is_success
    assert c.post(confirm_url, headers=web, json=confirm).status_code == 400
    assert c.post(lookup_url, headers=web, json=code).status_code == 400
    for change, error in [
        ({"device_code": code["user_code"]}, "invalid_grant"),
        ({"client_id": "other"}, "invalid_grant"),
        ({"resource": aud[:-4] + "/api/v1"}, "invalid_target"),
    ]:
        assert c.post("/oauth/token", data=poll | change).json()["error"] == error
    pair = c.post("/oauth/token", data=poll).json()
    assert pair["scope"] == "memory:read"
    assert c.post("/oauth/token", data=poll).json()["error"] == "invalid_grant"
    with pytest.raises(HTTPException):
        oauth.resolve(pair["access_token"], {"path": "/api/v1/default/me"})
    refresh = {
        "grant_type": "refresh_token",
        "client_id": poll["client_id"],
        "resource": aud,
        "refresh_token": pair["refresh_token"],
    }
    renewed = c.post("/oauth/token", data=refresh).json()
    assert renewed["refresh_token"] != pair["refresh_token"]
    token = renewed["access_token"]
    assert oauth.resolve(token, {"path": "/mcp"})[2] == {"memory:read"}
    app = c.get("/account/apps", headers=web).json()["apps"][0]
    assert app["redirectUri"] == ""
    assert c.delete("/account/apps/" + app["id"], headers=web).is_success
    with pytest.raises(HTTPException):
        oauth.resolve(token, {"path": "/mcp"})


@pytest.mark.parametrize("decision", ["deny", "revoke", "expire"])
def test_device_cannot_redeem(device, decision, monkeypatch):
    c, poll, code = device
    handle = c.post(lookup_url, headers=web, json=code).json()["handle"]
    body = {"handle": handle, "allow": decision != "deny", "scopes": ["memory:read"]}
    if decision == "expire":
        future = oauth.time.time() + 601
        monkeypatch.setattr(oauth.time, "time", lambda: future)
        assert c.post(confirm_url, headers=web, json=body).status_code == 400
        expected = "expired_token"
    else:
        assert c.post(confirm_url, headers=web, json=body).is_success
        apps = c.get("/account/apps", headers=web).json()["apps"]
        if decision == "revoke":
            assert c.delete("/account/apps/" + apps[0]["id"], headers=web).is_success
            expected = "invalid_grant"
        else:
            assert apps == []
            expected = "access_denied"
    assert c.post("/oauth/token", data=poll).json()["error"] == expected


def test_device_validation_and_rate_limit(device, setup):
    c, poll, code = device
    client = {"client_id": poll["client_id"]}
    for change, error in [
        ({"client_id": setup[1]["client_id"]}, "invalid_client"),
        ({"scope": "memory:read grant:manage"}, "invalid_scope"),
        ({"resource": aud[:-4] + "/api/v1"}, "invalid_target"),
    ]:
        assert (
            c.post("/oauth/device/code", data=client | change).json()["error"] == error
        )
    for _ in range(5):
        assert (
            c.post(lookup_url, headers=web, json={"user_code": "0000-0000"}).status_code
            == 400
        )
    assert c.post(lookup_url, headers=web, json=code).status_code == 429
