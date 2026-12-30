"""Create a demo key inside the running container and verify offline recall."""

import argparse
import re
import shlex
import sys
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

import auth

NOTE = "The launch codename is Kingfisher."


def origin(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme in ("http", "https")
            and url.hostname
            and url.port != 0
            and url.path in ("", "/")
            and re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+/?", value)
        ):
            return value.rstrip("/")
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Expected a service origin without a path")


def verify(api):
    def recall():
        result = api.post("query", json={"query": "Kingfisher", "mode": "bm25"})
        return any(
            hit["text"] == NOTE for hit in result.raise_for_status().json()["hits"]
        )

    if not recall():
        api.post("facts", json={"text": NOTE, "infer": "none"}).raise_for_status()
        if not recall():
            raise ValueError("Recall failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", type=origin, default="http://127.0.0.1:18120")
    parser.add_argument("--reuse", action="store_true", help="Read demo key from stdin")
    args = parser.parse_args()
    if sys.stdout.isatty():
        parser.error("Redirect stdout to a private credentials file")
    with httpx.Client(
        base_url="http://127.0.0.1:8080/api/v1/quickstart/", trust_env=False
    ) as api:
        try:
            if args.reuse:
                token = sys.stdin.read().strip()
                if auth.resolve(token)[:2] != ("demo", "quickstart"):
                    raise ValueError("Wrong demo partition")
            else:
                token = auth.create("demo", "quickstart", "local", role="writer")
        except (HTTPException, ValueError):
            sys.exit("Demo key unavailable. Reuse the original key with --reuse.")
        try:
            api.headers["Authorization"] = "Bearer " + token
            verify(api)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            if not args.reuse:
                # The key has never been exported. Allow a retry after service startup.
                auth.handle(auth.resolve(token), "DELETE", "/keys/local", {})
            sys.exit("Demo verification failed. Check service health and retry.")
    print("Recall OK:", NOTE, file=sys.stderr)
    print("export SURREAL_MEMORY_URL=" + shlex.quote(args.url))
    print("export SURREAL_MEMORY_CONTEXT_ID=quickstart")
    print("export SURREAL_MEMORY_API_KEY=" + shlex.quote(token))


if __name__ == "__main__":
    main()
