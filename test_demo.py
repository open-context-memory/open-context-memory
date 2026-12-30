import io
import sys

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import auth
import demo
from service import app


@pytest.fixture
def container(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "test.db"))
    monkeypatch.delenv("SURREALDB_URL", raising=False)
    monkeypatch.delenv("MEMORY_JUDGE_PATTERN", raising=False)
    monkeypatch.delenv("MEMORY_EMBED_MODEL", raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(sys, "argv", ["demo.py"])


def test_demo_exports_and_reuses_key(container, monkeypatch, capsys):
    def connect(*, base_url, trust_env):
        assert not trust_env
        assert base_url == "http://127.0.0.1:8080/api/v1/quickstart/"
        return TestClient(app, base_url=base_url)

    monkeypatch.setattr(httpx, "Client", connect)
    demo.main()
    out, err = capsys.readouterr()
    url, context, key = out.splitlines()
    assert url == "export SURREAL_MEMORY_URL=http://127.0.0.1:18120"
    assert context == "export SURREAL_MEMORY_CONTEXT_ID=quickstart"
    token = key.removeprefix("export SURREAL_MEMORY_API_KEY=")
    assert auth.resolve(token) == ("demo", "quickstart", "writer", "local")
    assert token not in err and f"Recall OK: {demo.NOTE}" in err

    with pytest.raises(SystemExit, match="Demo key unavailable"):
        demo.main()
    assert not capsys.readouterr().out

    monkeypatch.setattr(
        sys, "argv", ["demo.py", "--reuse", "--url", "https://demo.org/"]
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(token + "\n"))
    demo.main()
    assert capsys.readouterr().out == out.replace(
        "http://127.0.0.1:18120", "https://demo.org"
    )
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        result = client.post(
            "/api/v1/quickstart/query", json={"query": "Kingfisher", "mode": "bm25"}
        )
        assert [hit["text"] for hit in result.json()["hits"]] == [demo.NOTE]


def test_failed_demo_can_retry_without_revealing_key(container, monkeypatch, capsys):
    def fail(api):
        nonlocal token
        token = api.headers["Authorization"].split()[1]
        raise httpx.ConnectError("Service unavailable")

    token = None
    monkeypatch.setattr(demo, "verify", fail)
    with pytest.raises(SystemExit, match="Demo verification failed"):
        demo.main()
    out, err = capsys.readouterr()
    assert token and token not in err and not out
    with pytest.raises(HTTPException):
        auth.resolve(token)

    existing = auth.create("demo", "quickstart", "local", role="writer")
    monkeypatch.setattr(sys, "argv", ["demo.py", "--reuse"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(existing))
    with pytest.raises(SystemExit, match="Demo verification failed"):
        demo.main()
    assert auth.resolve(existing)[0] == "demo"


@pytest.mark.parametrize("value", ["", "sp-unknown", "$(touch unsafe)"])
def test_invalid_stdin_never_mints_a_key(container, value, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["demo.py", "--reuse"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(value))
    with pytest.raises(SystemExit, match="Demo key unavailable"):
        demo.main()
    assert not capsys.readouterr().out
    assert auth.create("demo", "quickstart", "local", role="writer")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost;id",
        "http://$(id)",
        "http://host\n",
        "http://user@host",
        "https://host/path",
    ],
)
def test_unsafe_urls_rejected(container, url, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["demo.py", "--url", url])
    with pytest.raises(SystemExit):
        demo.main()
    assert not capsys.readouterr().out
