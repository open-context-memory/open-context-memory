"""Durable, at-least-once ingestion. One document per partition per pass."""

import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager

from fastapi import HTTPException

import auth
import documents
import engine
import enrichment
import store

log = logging.getLogger(__name__)


def process_one(user_id, context_id):
    with store.partition(user_id, context_id) as state:
        doc = next(
            (
                d.copy()
                for d in state.get("documents", {}).values()
                if d.get("status") == "queued" and not d.get("forgottenAt")
            ),
            None,
        )
    if doc is None:
        return
    try:
        token = engine.durable.set(True)
        try:
            rows = documents.process(doc)
        finally:
            engine.durable.reset(token)
    except (HTTPException, ValueError, TypeError, KeyError, IndexError) as exc:
        log.warning("Document ingestion failed (%s)", type(exc).__name__)
        doc.update(status="failed", error="Document processing failed")
        rows = []
    # Reload after parsing. Concurrent polling/audit writes must not starve this
    # job. A subsequent upload or delete makes our prepared revision obsolete.
    for attempt in range(3):
        try:
            with store.partition(user_id, context_id) as state:
                current = state.get("documents", {}).get(doc["id"])
                if (
                    not current
                    or current.get("forgottenAt")
                    or current["version"] != doc["version"]
                    or current["status"] != "queued"
                ):
                    return
                state["documents"][doc["id"]] = doc
                state.setdefault("rows", []).extend(rows)
                fresh = [r["id"] for r in rows] + [
                    f"{doc['id']}:{i}" for i in range(len(doc["chunks"]))
                ]
                for ident in fresh:
                    if doc.get("consent"):
                        state.setdefault("enrichment", {})["consent:" + ident] = doc[
                            "consent"
                        ].copy()
                enrichment.schedule(state)
            return
        except HTTPException as exc:
            if exc.status_code != 409 or attempt == 2:
                raise


def scan():
    with auth._connect() as db:
        principals = db.find("principals")
    for principal in principals:
        user_id, context_id = principal["user_id"], principal["context_id"]
        try:
            process_one(user_id, context_id)
            enrichment.process_one(user_id, context_id)
        except (HTTPException, ValueError, KeyError, TypeError) as exc:
            log.warning("Document queue unavailable (%s)", type(exc).__name__)


async def worker():
    while True:
        try:
            await asyncio.to_thread(scan)
        except (sqlite3.Error, HTTPException) as exc:
            log.warning("Queue polling failed (%s)", type(exc).__name__)
        await asyncio.sleep(1)


@asynccontextmanager
async def run():
    task = asyncio.create_task(worker())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
