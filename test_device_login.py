import argparse
import json
from urllib.parse import parse_qsl

import httpx
import pytest

import device_login as cli


@pytest.fixture
def terminal(monkeypatch):
    delays, responses = [], []
    monkeypatch.setattr(cli.time, "sleep", delays.append)
    monkeypatch.setattr(cli.sys, "argv", ["device_login.py"])
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False)

    def endpoint(request):
        assert request.method == "POST"
        if request.url.path == "/oauth/register":
            assert cli.DEVICE_GRANT in json.loads(request.content)["grant_types"]
            return httpx.Response(201, json={"client_id": "terminal"})
        data = dict(parse_qsl(request.content.decode()))
        assert data.pop("client_id") == "terminal"
        assert data.pop("resource") == "http://127.0.0.1:18120/mcp"
        if request.url.path == "/oauth/device/code":
            assert data == {"scope": "memory:read memory:write"}
            return httpx.Response(
                200,
                json={
                    "device_code": "secret",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": "http://127.0.0.1:18120/device",
                    "expires_in": 600,
                },
            )
        assert request.url.path == "/oauth/token"
        assert data == {"device_code": "secret", "grant_type": cli.DEVICE_GRANT}
        error = responses.pop(0)
        if error == "timeout":
            raise httpx.ReadTimeout("no response")
        if error:
            return httpx.Response(400, json={"error": error})
        return httpx.Response(
            200, json={"access_token": "at-token", "refresh_token": "rt-secret"}
        )

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(endpoint), **kw),
    )
    return responses, delays


def test_terminal_poll(terminal, capsys):
    responses, delays = terminal
    responses.extend(
        ["authorization_pending", "slow_down", "authorization_pending", "timeout", None]
    )
    cli.main()
    out, err = capsys.readouterr()
    assert delays == [5, 5, 10, 10, 20]
    assert out == "at-token\n"
    assert "ABCD-EFGH" in err and "http://127.0.0.1:18120/device" in err
    assert "secret" not in err and "at-token" not in err


def test_run_codex(terminal, monkeypatch, capsys):
    terminal[0].append(None)
    cli.sys.argv.extend(["--run", "codex", "mcp", "list"])

    def execute(name, args, env):
        assert name == "codex" and args == ["codex", "mcp", "list"]
        assert env["OCM_MCP_TOKEN"] == "at-token"
        raise SystemExit(0)

    monkeypatch.setattr(cli.os, "execvpe", execute)
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0
    assert not capsys.readouterr().out


@pytest.mark.parametrize("error", ["access_denied", "expired_token", "invalid_client"])
def test_terminal_failure(terminal, error, capsys):
    terminal[0].append(error)
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code
    assert not capsys.readouterr().out


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "https://a@host",
        "https://host/mcp",
        "https://host?key",
        "https://host#fragment",
    ],
)
def test_reject_unsafe_origin(url):
    with pytest.raises(argparse.ArgumentTypeError):
        cli.origin(url)


def test_no_token_on_terminal(terminal, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 2
    assert not capsys.readouterr().out
