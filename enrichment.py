"""Partition-local durable work. Network I/O never holds a partition transaction."""

import os
import time
from collections import Counter
from uuid import uuid4

from fastapi import HTTPException

import engine
import models
import store

KINDS = ("extract", "embedding")


def automatic():
    return os.getenv("MEMORY_ENRICHMENT_MODE", "auto").strip().lower() in (
        "",
        "auto",
        "on",
    )


def asynchronous():
    return os.getenv("MEMORY_ENRICHMENT_ASYNC", "true").lower() not in (
        "0",
        "false",
        "no",
    )


def limit():
    try:
        return 1 + max(0, min(10, int(os.getenv("MEMORY_ENRICHMENT_RETRY", "2"))))
    except ValueError:
        return 3


def allowed(state, ids):
    endpoint = models.endpoint("extract")
    return bool(
        models.version("extract")
        and endpoint
        and all(
            state.get("enrichment", {}).get("consent:" + i, {}).get("extract")
            == endpoint
            for i in ids
        )
    )


def inventory(state):
    rows = {}
    origins = {}
    blocked = set()
    for row in state.get("rows", []):
        key = row.get("turnId")
        if row.get("documentId"):
            key = f"{row['documentId']}:{row['source'].get('chunk')}"
        if row.get("forgottenAt") or row.get("retiredSource"):
            blocked.add(key)
        if row.get("forgottenAt"):
            continue
        rows[row["id"]] = row
        if key and not row.get("enhanced"):
            origins.setdefault(key, row)
    sources = {}
    for session in state.get("sessions", {}).values():
        for turn in session["turns"]:
            key = turn["id"]
            origin = origins.get(key)
            if origin and key not in blocked and origin.get("extractable", True):
                sources[key] = dict(origin, text=turn["content"])
    for doc in state.get("documents", {}).values():
        if doc.get("forgottenAt"):
            continue
        for i, text in enumerate(doc.get("chunks", [])):
            key = f"{doc['id']}:{i}"
            if key in blocked or i in doc.get("retiredChunks", []) or not text.strip():
                continue
            rows[key] = sources[key] = {
                "id": key,
                "text": text,
                "documentId": doc["id"],
                "kind": "chunk",
                "scopes": doc["scopes"],
                "labels": doc.get("labels", []),
                "createdAt": doc["observedAt"],
                "source": {
                    "kind": "document",
                    "id": doc["id"],
                    "version": doc["version"],
                    "chunk": i,
                },
            }
    return {"extract": sources, "embedding": rows}


def schedule(state, fresh=(), explicit=(), derived=()):
    data = inventory(state)
    jobs = state.get("enrichment", {})
    vectors = state.get("vectors", {})
    for key in list(vectors):
        if key not in data["embedding"]:
            del vectors[key]
    for key in list(jobs):
        kind, ident = key.split(":", 1)
        if ident not in data.get(kind, data["embedding"]):
            del jobs[key]
    versions = {k: models.version(k) for k in KINDS}
    endpoints = {k: models.endpoint(k) for k in KINDS if versions[k]}
    for ident, row in data["embedding"].items():
        consent = jobs.get("consent:" + ident, {})
        if ident in fresh and automatic():
            for kind, endpoint in endpoints.items():
                if all(
                    jobs.get("consent:" + ref, {}).get(kind) == endpoint
                    for ref in row["source"].get("evidence", [])
                ):
                    consent[kind] = endpoint
        for kind in explicit:
            if kind in endpoints:
                consent[kind] = endpoints[kind]
        if consent:
            jobs["consent:" + ident] = consent
    for kind, items in data.items():
        if not versions[kind]:
            continue
        for ident, row in items.items():
            if not automatic() and kind not in explicit and ident not in derived:
                continue
            if jobs.get("consent:" + row["id"], {}).get(kind) != endpoints[kind]:
                continue
            name = kind + ":" + ident
            old = jobs.get(name, {})
            revision = row["source"].get("version")
            if (
                old.get("version") != versions[kind]
                or old.get("revision") != revision
                or (kind in explicit and old.get("status") == "failed")
            ):
                jobs[name] = {
                    "version": versions[kind],
                    "revision": revision,
                    "status": "queued",
                    "attempts": 0,
                }
    if jobs:
        state["enrichment"] = jobs
    return data


def status(state):
    jobs = state.get("enrichment", {})
    data = inventory(state)
    result = {}
    for kind in KINDS:
        version = models.version(kind)
        counts = Counter()
        for ident in data[kind]:
            job = jobs.get(kind + ":" + ident, {})
            counts[job["status"] if job.get("version") == version else "missing"] += 1
        result[kind] = {"version": version, "counts": dict(counts)}
    return result


def apply(state, row, triples):
    if not triples:
        return
    rows = state.setdefault("rows", [])
    start = len(rows)
    engine.ingest(
        state,
        {
            "infer": "triples",
            "triples": triples,
            "_derived": True,
            "_origin": row,
            "_doc": row.get("documentId"),
            "_source": row["source"],
            "observed_at": row["createdAt"],
            "scopes": row["scopes"],
        },
    )

    def signature(r):
        return (
            r.get("turnId"),
            r.get("documentId"),
            r["source"].get("chunk"),
            r["kind"],
            r.get("entity"),
            r.get("target"),
            r["text"],
        )

    seen = {signature(r) for r in rows[:start]}
    kept = []
    for item in rows[start:]:
        key = signature(item)
        if key not in seen:
            kept.append(item)
            seen.add(key)
    rows[start:] = kept
    # Only inherit permissions already granted for this source.
    consent = state["enrichment"]["consent:" + row["id"]]
    for item in kept:
        state["enrichment"]["consent:" + item["id"]] = consent.copy()
    schedule(state, derived={item["id"] for item in kept})


def process_one(user, ctx, session=None):
    def partition():
        return store.partition(user, ctx, session=session)

    with partition() as state:
        data = schedule(state)
        now = time.time()
        for name, job in state.get("enrichment", {}).items():
            kind, ident = name.split(":", 1)
            if kind not in KINDS or job["version"] != models.version(kind):
                continue
            if job["status"] not in ("queued", "running") or job.get("next", 0) > now:
                continue
            if job["attempts"] >= limit():
                job["status"] = "failed"
                continue
            row = data[kind][ident]
            if state["enrichment"].get("consent:" + row["id"], {}).get(
                kind
            ) != models.endpoint(kind):
                continue
            lease = uuid4().hex
            job.update(
                status="running",
                lease=lease,
                next=now + 300,
                attempts=job["attempts"] + 1,
            )
            break
        else:
            return False
    try:
        value = (
            engine._model_extract(row["text"])
            if kind == "extract"
            else models.embed(row["text"])
        )
    except (HTTPException, ValueError, TypeError, KeyError, OverflowError, OSError):
        value = None
    for attempt in range(3):
        try:
            with partition() as state:
                current = schedule(state)[kind].get(ident)
                job = state.get("enrichment", {}).get(name, {})
                if (
                    not current
                    or job.get("lease") != lease
                    or job.get("version") != models.version(kind)
                ):
                    return True
                try:
                    if value is None:
                        raise ValueError
                    if kind == "extract":
                        apply(state, current, value)
                    else:
                        models.index(state, current, value)
                    job.update(status="done")
                except (HTTPException, ValueError, TypeError, KeyError, OverflowError):
                    job.update(
                        status="failed" if job["attempts"] >= limit() else "queued",
                        next=time.time() + 2 ** job["attempts"],
                    )
                job.pop("lease", None)
            return True
        except HTTPException as exc:
            if exc.status_code != 409 or attempt == 2:
                raise


def drain(user, ctx, session=None):
    try:
        while process_one(user, ctx, session):
            pass
    except HTTPException:
        # A concurrent transaction or expired session leaves the queue durable.
        return
