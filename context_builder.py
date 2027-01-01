"""Compose task context from applicable records and ranked evidence."""

import json

import engine
import schema_registry as registry
from memory_schema import _subject, matches


# UTF-8 bytes bound the number of ordinary nonempty byte-pair tokens from above.
def cost(text):
    return len(text.encode("utf-8"))


def build(state, p, rows, result):
    budget = p.get("token_budget", 3000)
    engine.require(
        type(budget) is int and 1 <= budget <= 100000, "Invalid token_budget", 422
    )
    purpose = p.get("purpose", "general")
    engine.require(
        isinstance(purpose, str) and 0 < len(purpose) <= 80, "Invalid purpose", 422
    )
    subject = _subject(p["subject"]) if "subject" in p else "person/self"
    scores = {hit["id"]: hit["score"] for hit in result["hits"]}
    ranked = []
    engine.require(
        type(p.get("include_defaults", False)) is bool, "Invalid include_defaults", 422
    )
    if p.get("lens") and p.get("include_defaults"):
        defaults = engine.snapshot(
            state["rows"], {k: v for k, v in p.items() if k != "lens"}
        )
        seen = {r["id"] for r in rows}
        rows = rows + [
            r
            for r in defaults
            if not r["scopes"]
            and r.get("subject") == "person/self"
            and r.get("schema") in ("preference", "profile", "instruction")
            and r["id"] not in seen
        ]
    overrides = set()
    rows = sorted(
        rows,
        key=lambda r: (r.get("subject") == subject, bool(r.get("scopes"))),
        reverse=True,
    )
    # Only include defaults from the same partition; a project lens never imports
    # siblings. Unscoped queries must not inject arbitrary project policies.
    for row in rows:
        name = row.get("schema")
        if not name or not matches(row, {k: v for k, v in p.items() if k != "subject"}):
            continue
        if row["subject"] not in (subject, "person/self"):
            continue
        if row["scopes"] and not p.get("lens"):
            continue
        if name == "instruction" and not row.get("confirmedAt"):
            continue
        data = row["data"]
        hit = row["id"] in scores
        if (
            name == "preference"
            and data["domain"] not in ("communication", "general", "global", purpose)
            and not hit
        ):
            continue
        if (
            name not in ("profile", "preference", "instruction", "working_memory")
            and not hit
            and not (
                row["subject"] == subject
                and ("subject" in p or name == "decision" and purpose == "coding")
            )
        ):
            continue
        definition = registry.get(state, name, row["schemaVersion"])
        if name in ("profile", "instruction", "preference"):
            dimension = (name, data.get("domain"), data["key"])
            if dimension in overrides:
                continue
            overrides.add(dimension)
        priority = definition["priority"] + min(10, scores.get(row["id"], 0))
        ranked.append((priority, row))
    ranked.sort(
        key=lambda item: (
            item[1]["schema"] == "instruction",
            item[0],
            item[1]["createdAt"],
        ),
        reverse=True,
    )
    lines = []
    evidence = []

    def add(kind, ident, text):
        # Quote data and escape newlines; only owner-approved instructions get this label.
        line = f"[S{len(lines) + 1}] {kind} " + json.dumps(
            text, ensure_ascii=False, separators=(",", ":")
        )
        if cost("\n".join([*lines, line])) <= budget:
            lines.append(line)
            evidence.append(ident)

    for _, row in ranked:
        add(row["schema"], row["id"], {"subject": row["subject"], "data": row["data"]})
    if "subject" not in p and not p.get("schema") and not p.get("where"):
        # Do not reintroduce overridden, rejected or expired values via the raw turn.
        typed_evidence = {
            i
            for r in state["rows"]
            if r.get("schema")
            for i in r["source"].get("evidence", [])
        }
        for hit in result["hits"]:
            if not hit.get("schema") and hit["id"] not in typed_evidence:
                add("evidence", hit["id"], hit["text"])
    context = "\n".join(lines)
    return {
        "context": context,
        "evidence": evidence,
        "purpose": purpose,
        "tokenBudget": budget,
        "bytesUsed": cost(context),
        "traceId": result["trace"]["traceId"],
        "tier": result["tier"],
    }
