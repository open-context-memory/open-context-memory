"""Independent, OpenAI-compatible endpoints and partition-local vector index."""

import hashlib
import json
import math
import os

from fastapi import HTTPException


def _base(name):
    return os.getenv(name, "").strip().rstrip("/")


def _config(kind):
    default = _base("OPENAI_BASE_URL")
    if not default and os.getenv("OPENAI_API_KEY"):
        default = "https://api.openai.com/v1"
    chat = _base("MEMORY_MODEL_URL") or default
    key = os.getenv("MEMORY_MODEL_KEY")
    if kind == "embedding":
        url = _base("MEMORY_EMBED_URL") or chat
        # Match the complete base, including any tenant/path component.
        key = os.getenv("MEMORY_EMBED_KEY") or (key if url == chat else None)
        name = "MEMORY_EMBED_MODEL"
    else:
        url = chat
        name = "MEMORY_MODEL"
    if url == default:
        key = key or os.getenv("OPENAI_API_KEY")
    return os.getenv(name, "").strip(), url, key


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def endpoint(kind):
    return _digest(_config(kind)[1])


def version(kind):
    if os.getenv("MEMORY_ENRICHMENT_MODE", "").strip().lower() in {
        "off",
        "none",
        "offline",
    }:
        return ""
    model, url, _ = _config(kind)
    return _digest([kind, url, model]) if model else ""


def request(kind):
    model, url, key = _config(kind)
    if not model or not url or not version(kind):
        raise HTTPException(502, "Model not configured")
    return model, url, {"Authorization": "Bearer " + key} if key else {}


def embed(text):
    from engine import provider

    return provider("embeddings", input=[text])[0]


def normalized(vector):
    if (
        not isinstance(vector, list)
        or not vector
        or any(type(x) not in (float, int) for x in vector)
    ):
        raise ValueError("Invalid embedding")
    norm = math.hypot(*vector)
    if not norm or not math.isfinite(norm):
        raise ValueError("Invalid embedding norm")
    return [x / norm for x in vector]


def similarity(a, b):
    return sum(x * y for x, y in zip(a, b))


def index(state, row, vector):
    """Link near-duplicate passages without discarding evidence or merging facts."""
    current = version("embedding")
    if not current:
        return
    values = normalized(vector)
    group = _digest(
        [row["kind"], row.get("scopes"), row.get("labels"), row.get("role")]
    )
    entry = {
        "version": current,
        "vector": values,
        "group": group,
        "digest": _digest(row["text"]),
    }
    entries = state.setdefault("vectors", {})
    if row["kind"] in ("memory_chunk", "chunk"):
        for other, candidate in entries.items():
            if (
                other != row["id"]
                and candidate.get("version") == current
                and candidate.get("group") == group
                and not candidate.get("duplicateOf")
                and len(candidate["vector"]) == len(values)
                and similarity(values, candidate["vector"]) >= 0.985
            ):
                entry["duplicateOf"] = other
                break
    entries[row["id"]] = entry


def candidates(state, pool):
    current = version("embedding")
    if not current:
        return {}
    vectors = state.get("vectors", {})
    return {
        row["id"]: entry
        for row in pool
        if (entry := vectors.get(row["id"]))
        and entry.get("version") == current
        and entry.get("digest") == _digest(row["text"])
    }
