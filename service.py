import hashlib
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

import accounts
import auth
import documents
import engine
import enrichment
import jobs
import memory_browser
import memory_schema
import oauth_service
import store
from common import clauses, page, visible
from transport import make_mcp


def listing(name, rows, p):
    items, meta = page(rows, p)
    return {name: items, "page": meta}


def trace_read(state, path, p):
    traces = state.get("traces", [])
    if path == "/traces/stats":
        hours = int(p.get("windowHours", 24))
        if hours <= 0:
            raise HTTPException(400, "Invalid window")
        recent = [t for t in traces if t["timestamp"] >= time.time() - 3600 * hours]
        return dict(
            windowHours=hours,
            total=len(recent),
            **{
                kind: sum(t["kind"] == kind for t in recent)
                for kind in ("decision", "retrieval", "response")
            },
        )
    if path in ("/traces", "/audit"):
        return listing(
            "rows" if path == "/audit" else "traces",
            [
                t
                for t in traces
                if all(t[k] == p[k] for k in ("kind", "traceId") if k in p)
            ],
            p,
        )
    if path == "/inspect":
        ref = p.get("ref", "")
        kind, _, ident = ref.partition(":")
        if kind == "entity":
            return engine.handle(state, "GET", "/entities/" + ident, {})
        if kind == "document":
            return documents.handle(state, "GET", "/documents/" + ident, {})
        if kind != "trace":
            raise HTTPException(400, "Invalid ref")
    else:
        ident = path.removeprefix("/traces/")
    for trace in traces:
        if trace["traceId"] == ident:
            return trace
    raise HTTPException(404, "Unknown trace")


def scopes(state, method, path, p):
    known = state.setdefault("scopes", {"/": True})
    if path == "/scopes" and method == "GET":
        return listing("scopes", [{"path": v} for v in sorted(known) if known[v]], p)
    value = p.get("path") or p.get("scope")
    if not isinstance(value, str) or not value.strip("/"):
        raise HTTPException(400, "Expected a non-root path")
    value = value.strip("/")
    if any(v in ("", ".", "..") for v in value.split("/")):
        raise HTTPException(400, "Invalid path")
    if path == "/scopes/forget" and method == "POST":
        if not known.get(value):
            raise HTTPException(404, "Scope missing")
        n = 0
        for r in state.get("rows", []):
            if visible(r["scopes"], value):
                r["forgottenAt"] = engine.stamp()
                n += 1
        for name in ("documents", "sessions"):
            table = state.get(name, {})
            for key in list(table):
                if visible(table[key]["scopes"], value):
                    del table[key]
        state["judgements"] = [
            j
            for j in state.get("judgements", [])
            if not visible(j.get("scopes"), value)
        ]
        return {"deleted": n}
    if path != "/scopes" or method not in ("POST", "DELETE"):
        raise HTTPException(405, "Invalid method")
    known[value] = method == "POST"
    return {"path": value, "deleted": not known[value]}


def execute(state, method, path, p):
    root = path.split("/")[1]
    if root == "scope-grants":
        raise HTTPException(501, "Sharing unavailable")
    if root == "scopes":
        return scopes(state, method, path, p)
    if root in ("traces", "audit", "inspect"):
        if method != "GET":
            raise HTTPException(405, "Expected GET")
        return trace_read(state, path, p)
    for field in ("scope", "scopes", "lens"):
        for group in clauses(p.get(field)):
            if any(s != "/" and not state.get("scopes", {}).get(s) for s in group):
                raise HTTPException(403, "Register scopes before use")
    if root == "documents" and method in ("POST", "PUT"):
        p["_queue"] = not store.session_mode()
    if root in ("records", "schemas"):
        return memory_schema.handle(
            state, method, path, p, manager=p.pop("_schema_manager", False)
        )
    handler = documents if root == "documents" else engine
    result = handler.handle(state, method, path, p)
    if (
        isinstance(result, dict)
        and method != "GET"
        and p.get("infer") != "preview"
        and not p.get("dryRun")
    ):
        ident = (
            result.get("traceId")
            or (result.get("trace") or {}).get("traceId")
            or result.get("turnId")
            or uuid.uuid4().hex
        )
        kind = (
            "retrieval"
            if path in ("/query", "/context", "/lookup", "/documents/query")
            else "response"
            if path in ("/chat", "/reflect")
            else "decision"
        )
        trace = {
            "traceId": ident,
            "kind": kind,
            "timestamp": time.time(),
            "path": path,
            "source": p.get("source"),
            "hits": [h.get("id") for h in result.get("hits", [])],
        }
        state.setdefault("traces", []).insert(0, trace)
        if path in ("/query", "/reflect", "/context", "/chat"):
            result.setdefault("traceId", ident)
    return result


session_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="enrichment")
active = set()
lock = threading.Lock()


@contextmanager
def reservation(key):
    with lock:
        if key in active:
            raise HTTPException(409, "Request in flight")
        active.add(key)
    try:
        yield
    finally:
        with lock:
            active.discard(key)


class OAuthIdentity(tuple):
    """Distinguish a client grant from a named user key, even with identical scopes."""


def required_permissions(method, path, params):
    root = path.split("/")[1]
    if root in {"judgements", "derived", "lifecycle", "fsck", "scope-grants"} or (
        root == "scopes" and method == "DELETE"
    ):
        return {"grant:manage"}
    if path in {"/enrich", "/consolidate", "/elaborate", "/chat"} or (
        path == "/reflect" and params.get("persist")
    ):
        return {"memory:read", "memory:write"}
    if method == "PUT":
        return {"memory:write", "memory:forget"}
    if method == "DELETE" or path in {"/forget", "/scopes/forget"}:
        return {"memory:forget"}
    if (
        method == "GET"
        or path
        in {
            "/query",
            "/context",
            "/lookup",
            "/documents/query",
            "/documents/keywords/search",
        }
        or (path == "/reflect" and not params.get("persist"))
        or (root == "sessions" and path.endswith("/context"))
    ):
        return {"memory:read"}
    return {"memory:write"}


def dispatch(identity, method, path, p, idem=None):
    user, ctx, role, _name = identity
    if any(segment in ("", ".", "..") for segment in path.split("/")[1:]):
        raise HTTPException(404, "Invalid route")
    for field in (
        "purge",
        "persist",
        "dryRun",
        "replay",
        "stream",
        "includeDuplicates",
    ):
        if field in p and type(p[field]) is not bool:
            raise HTTPException(400, "Expected boolean " + field)
    root = path.split("/")[1]
    granted = auth.permissions(role)
    if root in ("keys", "me", "principals"):
        if isinstance(identity, OAuthIdentity):
            if path == "/me" and method == "GET":
                return {
                    "principalId": user,
                    "contextId": ctx,
                    "clientId": _name,
                    "effectiveGrants": sorted(granted),
                }
            raise HTTPException(403, "OAuth cannot manage credentials")
        return auth.handle(identity, method, path, p)
    missing = required_permissions(method, path, p) - granted
    if root == "schemas" and method != "GET":
        missing |= {"grant:manage"} - granted
    if root == "records" and path != "/records" and method == "POST":
        missing |= {"memory:read", "memory:write"} - granted
    if missing:
        raise HTTPException(403, "Missing permission: " + " ".join(sorted(missing)))
    p = {k: v for k, v in p.items() if not k.startswith("_")}
    if root == "records" and method == "POST" and path != "/records":
        p["_schema_manager"] = "grant:manage" in granted
    if "scope" in p and "scopes" not in p:
        p["scopes"] = p.pop("scope")
    if method == "GET":
        idem = None
    if idem and len(idem) > 512:
        raise HTTPException(400, "Idempotency key too long")
    with (
        reservation((user, ctx, idem) if idem else uuid.uuid4()),
        store.partition(user, ctx, session=getattr(identity, "session", None)) as state,
    ):
        if idem:
            digest = hashlib.sha256(
                json.dumps(
                    [method, path, p],
                    sort_keys=True,
                    default=lambda b: hashlib.sha256(b).hexdigest(),
                ).encode()
            ).hexdigest()
            cache = state["requests"] = {
                k: v for k, v in state.get("requests", {}).items() if v[0] > time.time()
            }
            if idem in cache:
                _, old, result = cache[idem]
                if old != digest:
                    raise HTTPException(409, "Idempotency conflict")
                return result
        try:
            if path == "/status" and method == "GET":
                return enrichment.status(state)
            if path == "/enrich" and method == "POST":
                kind = p.get("kind")
                engine.require(
                    kind in (*enrichment.KINDS, "all"),
                    "Select extract, embedding or all",
                )
                enrichment.schedule(
                    state, explicit=enrichment.KINDS if kind == "all" else (kind,)
                )
                result = enrichment.status(state)
            else:
                before = (
                    {
                        i: r["source"].get("version")
                        for i, r in enrichment.inventory(state)["embedding"].items()
                    }
                    if method != "GET"
                    else set()
                )
                token = engine.durable.set(True)
                try:
                    result = execute(state, method, path, p)
                finally:
                    engine.durable.reset(token)
                if (
                    method != "GET"
                    and not p.get("dryRun")
                    and p.get("infer") != "preview"
                    and path != "/records/backfill"
                ):
                    enrichment.schedule(
                        state,
                        fresh={
                            i
                            for i, r in enrichment.inventory(state)["embedding"].items()
                            if i not in before
                            or before[i] != r["source"].get("version")
                        },
                    )
        except (TypeError, ValueError, AttributeError, IndexError, KeyError):
            raise HTTPException(400, "Malformed parameters") from None
        if (
            method in ("DELETE", "PUT")
            or path in ("/forget", "/scopes/forget")
            or (method == "POST" and path.startswith("/records/"))
        ):
            state["requests"] = {}
        if path == "/forget" and p.get("purge") and not p.get("dryRun"):
            state["traces"] = []
        if idem and isinstance(result, dict):
            state["requests"][idem] = [time.time() + 86400, digest, result]
    # The partition context has committed the source and jobs before any call.
    if method != "GET" and (
        path == "/enrich" or not enrichment.asynchronous() or store.session_mode()
    ):
        args = (user, ctx, getattr(identity, "session", None))
        if enrichment.asynchronous() and store.session_mode():
            if state.get("enrichment"):
                session_workers.submit(enrichment.drain, *args)
        elif not enrichment.asynchronous():
            enrichment.drain(*args)
            if path == "/enrich":
                with store.partition(user, ctx, session=args[-1]) as state:
                    return enrichment.status(state)
    return result


class Gate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and store.session_mode()
            and scope["path"] != "/mcp"
            and not scope["path"].startswith("/api/v1/")
        ):
            return await JSONResponse({"message": "API only"}, 404)(
                scope, receive, send
            )
        if (
            scope["type"] != "http"
            or scope["path"] in ("/", "/device", "/api/v1/health")
            or scope["path"].startswith(
                ("/account/", "/ui/", "/oauth/", "/.well-known/")
            )
        ):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        try:
            keys = headers.getlist("authorization")
            if len(keys) != 1 or not keys[0].lower().startswith("bearer "):
                raise HTTPException(401, "Unauthorized")
            token = keys[0][7:]
            if store.session_mode():
                spaces = headers.getlist("x-ocm-space")
                if len(spaces) > 1:
                    raise HTTPException(400, "Ambiguous space")
                space = (
                    (spaces or ["default"])[0]
                    if scope["path"] == "/mcp"
                    else (scope["path"].split("/")[3:4] or [""])[0]
                )
                user = await run_in_threadpool(store.session_user, token, space)
                identity = OAuthIdentity((user, space, auth.MEMORY_SCOPES, "supabase"))
                identity.session = token
            elif token.startswith("at-"):
                identity = OAuthIdentity(
                    await run_in_threadpool(
                        oauth_service.resolve, token, Request(scope)
                    )
                )
            else:
                identity = await run_in_threadpool(auth.resolve, token)
            if scope["path"] != "/mcp" and scope["path"].split("/")[3:4] != [
                identity[1]
            ]:
                raise HTTPException(401, "Unauthorized")
            delegates = headers.getlist("x-spectron-on-behalf-of")
            if delegates:
                if (
                    len(delegates) != 1
                    or not delegates[0].isascii()
                    or not delegates[0].isprintable()
                ):
                    raise HTTPException(400, "Malformed delegation")
                raise HTTPException(403, "Delegation disabled")
            scope["identity"] = identity
        except HTTPException as e:
            headers = (
                {
                    "WWW-Authenticate": "Bearer"
                    if store.session_mode()
                    else oauth_service.challenge(Request(scope))
                }
                if e.status_code == 401
                else {}
            )
            return await JSONResponse(
                {"message": e.detail}, e.status_code, headers=headers
            )(scope, receive, send)
        await self.app(scope, receive, send)


mcp = make_mcp(dispatch)


@asynccontextmanager
async def lifespan(app):
    if store.session_mode():
        async with mcp.run():
            yield
        return
    async with mcp.run(), jobs.run():
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(Gate)
app.include_router(accounts.router)
app.include_router(memory_browser.router)
app.include_router(oauth_service.router)
UI = Path(__file__).with_name("ui")


@app.get("/ui/{asset}")
async def assets(asset: str):
    if asset not in {"app.js", "style.css", "memory.svg", "studio.js", "studio.css"}:
        raise HTTPException(404, "Unknown asset")
    return FileResponse(UI / asset, headers={"Cache-Control": "no-cache"})


app.router.routes.append(Route("/mcp", mcp))


@app.exception_handler(HTTPException)
async def error(request, exc):
    headers = dict(exc.headers or {})
    if (
        isinstance(request.scope.get("identity"), OAuthIdentity)
        and exc.status_code == 403
        and str(exc.detail).startswith("Missing permission: memory:")
    ):
        headers["WWW-Authenticate"] = oauth_service.challenge(
            request, exc.detail.split(": ", 1)[1]
        )
    return JSONResponse({"message": exc.detail}, exc.status_code, headers=headers)


@app.get("/")
@app.get("/device")
async def index(request: Request):
    if request.url.path == "/device" or "text/html" in request.headers.get(
        "accept", ""
    ):
        return FileResponse(
            UI / "index.html",
            headers={
                "Cache-Control": "no-store",
                "Vary": "Accept",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            },
        )
    return {
        "service": "Open Context Memory",
        "status": "ok",
        "health": "/api/v1/health",
        "rest": "/api/v1/{context_id}",
        "mcp": "/mcp",
        "authentication": "Bearer token",
    }


@app.get("/api/v1/health")
async def health():
    return {"status": "ok"}


@app.api_route("/api/v1/{ctx}/{path:path}", methods=["GET", "POST", "DELETE", "PUT"])
async def api(request: Request, ctx: str, path: str):
    p = dict(request.query_params)
    size = 0
    chunks = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > 12 * 1024 * 1024:
            raise HTTPException(413, "Body too large")
        chunks.append(chunk)
    if size:
        try:
            if request.headers.get("content-type", "").startswith(
                "multipart/form-data"
            ):

                async def body():
                    return {"type": "http.request", "body": b"".join(chunks)}

                async with Request(request.scope, body).form(
                    max_files=1, max_fields=4
                ) as form:
                    upload = form["file"]
                    p.update(json.loads(form.get("metadata", "{}")))
                    p["file"] = await upload.read()
                    p.setdefault("filename", upload.filename)
                    p.setdefault("mimeType", upload.content_type)
            else:
                data = json.loads(b"".join(chunks))
                if not isinstance(data, dict):
                    raise ValueError
                p.update(data)
        except (KeyError, AttributeError, TypeError, ValueError):
            raise HTTPException(400, "Malformed body")
    result = await run_in_threadpool(
        dispatch,
        request.scope["identity"],
        request.method,
        "/" + path,
        p,
        request.headers.get("idempotency-key"),
    )
    if path == "chat" and p.get("stream") is True:

        def frames():
            for word in result["reply"].splitlines(keepends=True):
                yield "event: delta\ndata: " + json.dumps({"delta": word}) + "\n\n"
            yield "event: done\ndata: " + json.dumps(result) + "\n\n"

        return StreamingResponse(frames(), media_type="text/event-stream")
    return result
