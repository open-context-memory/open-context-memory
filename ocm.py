#!/usr/bin/env python3
"""Inspect or authorize incremental enrichment for one authenticated context."""

import argparse
import json
import os
from urllib.parse import quote

import httpx


def main():
    parser = argparse.ArgumentParser(prog="ocm")
    parser.add_argument("--url", default=os.getenv("OCM_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--context", default=os.getenv("OCM_CONTEXT", "quickstart"))
    sub = parser.add_subparsers(required=True, dest="command")
    group = sub.add_parser(
        "enrich", help="Authorize sending existing content to configured endpoints"
    ).add_mutually_exclusive_group(required=True)
    for kind in ("extract", "embedding", "all"):
        group.add_argument("--" + kind, action="store_const", const=kind, dest="kind")
    sub.add_parser("status")
    args = parser.parse_args()
    token = os.getenv("OCM_TOKEN")
    if not token:
        parser.error("Set OCM_TOKEN")
    base = args.url.rstrip("/") + "/api/v1/" + quote(args.context, safe="") + "/"
    with httpx.Client(
        base_url=base,
        headers={"Authorization": "Bearer " + token},
        timeout=300,
        trust_env=False,
    ) as client:
        response = (
            client.get("status")
            if args.command == "status"
            else client.post("enrich", json={"kind": args.kind})
        )
        if not response.is_success:
            parser.error(f"HTTP {response.status_code}")
        print(json.dumps(response.json(), indent=2))


if __name__ == "__main__":
    main()
