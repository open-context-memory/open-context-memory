"""Request an OCM MCP device grant and pass the access token to a local command."""

import argparse
import os
import re
import sys
import time
from urllib.parse import urlsplit

import httpx

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def origin(value):
    url = urlsplit(value)
    if (
        not url.hostname
        or url.port == 0
        or url.path not in ("", "/")
        or not re.fullmatch(r"[!-~]+", value)
        or any(c in value for c in "@%?#\\")
        or not (
            url.scheme == "https"
            or (
                url.scheme == "http"
                and url.hostname in ("localhost", "127.0.0.1", "::1")
            )
        )
    ):
        raise argparse.ArgumentTypeError("请使用 HTTPS 或本机 HTTP 根地址")
    return value.removesuffix("/")


def login(client):
    base = str(client.base_url).rstrip("/")
    metadata = {
        "client_name": "OCM Terminal",
        "token_endpoint_auth_method": "none",
        "grant_types": [DEVICE_GRANT, "refresh_token"],
    }
    response = client.post("/oauth/register", json=metadata)
    client_id = response.raise_for_status().json()["client_id"]
    params = {"client_id": client_id, "resource": base + "/mcp"}
    response = client.post(
        "/oauth/device/code", data={**params, "scope": "memory:read memory:write"}
    )
    device = response.raise_for_status().json()
    code = device["user_code"]
    if device["verification_uri"] != base + "/device" or not re.fullmatch(
        r"[A-Za-z0-9-]{1,32}", code
    ):
        raise ValueError("Invalid device response")
    interval = max(1, int(device.get("interval", 5)))
    deadline = time.monotonic() + int(device["expires_in"])
    params.update(grant_type=DEVICE_GRANT, device_code=device["device_code"])
    print(
        f"请在浏览器打开 {base}/device，输入设备码 {code} 并确认授权。", file=sys.stderr
    )
    while time.monotonic() + interval < deadline:
        time.sleep(interval)
        try:
            response = client.post("/oauth/token", data=params)
        except httpx.TimeoutException:
            interval *= 2
            continue
        if response.status_code == 200:
            token = response.json()["access_token"]
            if not re.fullmatch(r"at-[A-Za-z0-9_-]+", token):
                raise ValueError("Invalid access token")
            return token
        error = response.json()["error"]
        if error == "slow_down":
            interval += 5
        elif error == "access_denied":
            raise SystemExit("授权已拒绝")
        elif error == "expired_token":
            break
        elif error != "authorization_pending":
            raise SystemExit("获取访问令牌失败，请重新登录")
    raise SystemExit("设备码已过期，请重新登录")


def main():
    parser = argparse.ArgumentParser(description="使用设备码登录 Open Context Memory")
    parser.add_argument("--url", type=origin, default="http://127.0.0.1:18120")
    parser.add_argument(
        "--run", nargs=argparse.REMAINDER, help="登录后执行命令，如 --run codex"
    )
    args = parser.parse_args()
    if args.run == [] or (not args.run and sys.stdout.isatty()):
        parser.error("请使用 --run codex 或通过命令替换接收访问令牌")
    try:
        with httpx.Client(base_url=args.url) as client:
            token = login(client)
        if args.run:
            os.execvpe(args.run[0], args.run, {**os.environ, "OCM_MCP_TOKEN": token})
        else:
            print(token)
    except (
        httpx.HTTPError,
        httpx.InvalidURL,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        raise SystemExit("设备登录失败，请检查服务地址及 OAuth 配置") from None
    except OSError as error:
        raise SystemExit(f"无法启动命令，{error.strerror}") from None
    except KeyboardInterrupt:
        raise SystemExit("已取消登录") from None


if __name__ == "__main__":
    main()
