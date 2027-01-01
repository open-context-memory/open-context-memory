"""Conservative local classification. Candidates never confer authorization."""

import re

SELF = "person/self"
PROJECT = "project/current"
_LANG = {
    "中文": "zh-CN",
    "汉语": "zh-CN",
    "chinese": "zh-CN",
    "英语": "en",
    "英文": "en",
    "english": "en",
    "日语": "ja",
    "japanese": "ja",
}
_CODE = {
    "python",
    "javascript",
    "typescript",
    "rust",
    "go",
    "java",
    "c++",
    "c#",
    "ruby",
    "kotlin",
    "swift",
}
_STYLE = {
    "简洁",
    "简短",
    "精简",
    "简洁回复",
    "简短回答",
    "short replies",
    "short responses",
    "concise responses",
    "concise answers",
    "concise",
    "brief answers",
    "short answers",
    "concise replies",
}


def _ref(kind, name):
    return kind + "/" + "_".join(name.strip().casefold().split())


def _preference(value, domain=None, key=None):
    raw = re.sub(
        r"^(?:用|使用|using |writing |replies in |to reply in )\s*",
        "",
        value.strip(),
        flags=re.IGNORECASE,
    )
    value = re.sub(r"(?:交流|回答|回复|沟通|编程|编写代码)$", "", raw).strip() or raw
    norm = value.casefold()
    if norm in _LANG:
        domain, key, value = "communication", "language", _LANG[norm]
    elif norm in _STYLE:
        domain, key, value = "communication", "style", "concise"
    elif norm in _CODE:
        domain, key = "coding", "language"
    elif norm in {
        "深色模式",
        "深色主题",
        "dark mode",
        "dark theme",
        "浅色模式",
        "light mode",
    }:
        domain, key = "interface", "theme"
        value = "dark" if norm.startswith(("深", "dark")) else "light"
    return {"domain": domain or "general", "key": key or norm, "value": value}


def _candidate(schema, subject, data, explicit=False, confidence=0.9):
    return {
        "schema": schema,
        "subject": subject,
        "data": data,
        "confidence": confidence,
        "explicit": explicit,
    }


def classify(text, *, hint=None, subject=None):
    """Return possible typed records, retaining unrelated dimensions separately."""
    if not isinstance(text, str):
        return []
    out = []
    person = subject or SELF
    project = subject or PROJECT

    def add(name, who, payload, explicit=True, score=0.92):
        if hint is None or hint == name:
            item = _candidate(name, who, payload, explicit, score)
            if item not in out:
                out.append(item)

    # Keep the explanation attached to the decision instead of classifying it.
    pieces = re.split(
        r"(?:[。！？!?;；\n]+|\.(?=\s|$)|[，,](?!\s*(?:因为|理由是|because\b)))",
        text,
        maxsplit=128,
    )
    for piece in pieces[:128]:
        line = " ".join(piece.split())
        if not line or len(line) > 2048:
            continue
        line = re.sub(
            r"^(?:更正|纠正|改为|以后|今后|从现在起|actually\b|correction\b|from now on\b)[：: ]*",
            "",
            line,
            flags=re.IGNORECASE,
        )

        def match(expression, line=line):
            return re.fullmatch(expression, line, re.IGNORECASE)

        if m := match(r"(?:我叫|我的名字是|my name is )\s*(.{1,96})"):
            add("profile", person, {"key": "display_name", "value": m[1].strip()})
        elif (
            m := match(
                r"(?:我是(?:一名|一个|位)?|是(?:一名|一个|位)|i am an? |i'm an? )\s*(.{1,96})"
            )
        ) or (m := match(r"(?:我的(?:职业|工作)是|my occupation is )\s*(.+)")):
            add("profile", person, {"key": "occupation", "value": m[1].strip()})
        elif m := match(
            r"(?:我)?(?:编程语言|写代码)\s*(?:优先考虑|优先用|首选|偏好|改用|改为)\s*(.+)"
        ):
            add("preference", person, _preference(m[1], "coding", "language"))
        elif m := match(r"(?:我)?(?:喜欢|偏好|首选|更喜欢|倾向于|改用)\s*(.+)"):
            add("preference", person, _preference(m[1]), explicit=line.startswith("我"))
        elif (
            m := match(
                r"(?:回复|回答|请|默认|请默认|我希望|我希望回复)\s*(?:尽量|优先|保持|使用|请|要)?\s*(?:用|使用)?\s*(中文|英文|英语|日语|简洁|简短|精简)(?:交流|回答|回复|沟通)?"
            )
        ) or (
            m := match(
                r"(?:please )?(?:answer|reply|respond) in (chinese|english|japanese)"
            )
        ):
            add("preference", person, _preference(m[1]))
        elif m := match(r"([\w-]{1,64}) (?:prefers?|likes?) (.+)") or match(
            r"([\w-]{1,64}?)(?:喜欢|偏好)\s*(.+)"
        ):
            own = m[1].lower() == "i"
            who = person if own else subject or _ref("person", m[1])
            add("preference", who, _preference(m[2]), explicit=own)
        elif m := match(
            r"(?:我)?(?:目前|现在)?(?:正在|在)?(?:开发|维护)\s*(.{1,128})|(?:i am|i'm) (?:developing|maintaining) (.{1,128})"
        ):
            target = _ref("project", m[1] or m[2])
            project = subject or target
            add("relationship", person, {"predicate": "develops", "target": target})
        elif m := match(
            r"(?:我|我们)?(?:决定|决策[:：]?|we decided to |i decided to |decision: )\s*(.+)"
        ):
            parts = re.split(
                r"[，,]?(?:因为|理由是| because )\s*",
                m[1],
                maxsplit=1,
                flags=re.IGNORECASE,
            )
            choice = parts[0].strip()
            payload = {"topic": choice, "decision": choice}
            if len(parts) == 2:
                payload["rationale"] = parts[1]
            db = re.fullmatch(
                r"(?:选择|采用|使用|use |choose )?\s*([\w.-]+)\s*(?:作为|作为项目的|as (?:the )?)(?:默认)?(?:数据库|(?:default )?database)",
                choice,
                re.IGNORECASE,
            )
            if db:
                payload["topic"] = "database"
                add("fact", project, {"key": "database", "value": db[1]})
            add("decision", project, payload)
        elif m := match(
            r"(?:这个项目|本项目|项目|this project |the project )\s*(?:使用|用|采用|uses )\s*(.+)"
        ):
            value = m[1].strip()
            key = (
                "language"
                if value.casefold() in _CODE
                else "database"
                if value.casefold() in {"sqlite", "mysql", "surrealdb", "postgresql"}
                else "uses"
            )
            add("fact", project, {"key": key, "value": value})
        elif m := match(
            r"(?:当前任务|临时任务|目前正在|working on|current task)[:： ]*(.+)"
        ):
            add("working_memory", person, {"key": "task", "value": m[1]})
        elif match(r"(?:昨天|今天|上周|昨日|yesterday |today |last week ).+"):
            add("episode", person, {"event": line}, explicit=False)
        elif match(
            r"(?:(?:这个项目|项目|代码开发)?(?:必须|始终|禁止|务必|请始终)|always |never |must ).+"
        ):
            add("instruction", person, {"key": line[:80], "rule": line}, explicit=False)
        elif m := match(r"([\w-]{1,64}) (?:works at|is employed by) (.{1,128})"):
            who = person if m[1].casefold() == "i" else subject or _ref("person", m[1])
            add(
                "relationship",
                who,
                {"predicate": "works_at", "target": _ref("organisation", m[2])},
                explicit=False,
            )
        elif m := match(
            r"([\w-]{1,64}?)(?:的([\w-]{1,64}))?是(.+)|([\w-]{1,64})(?:'s ([\w-]{1,64}))? is (.+)"
        ):
            who = subject or _ref("person", m[1] or m[4])
            add(
                "fact",
                who,
                {"key": m[2] or m[5] or "role", "value": m[3] or m[6]},
                explicit=False,
            )
    if (
        hint
        and not out
        and isinstance(hint, str)
        and text.strip()
        and len(text) <= 2048
    ):
        fallback = {
            "preference": _preference(text),
            "instruction": {"key": text[:80], "rule": text},
            "episode": {"event": text},
            "working_memory": {"key": "task", "value": text},
            "decision": {"topic": text[:80], "decision": text},
            "fact": {"key": "note", "value": text},
            "profile": {"key": "bio", "value": text},
        }.get(hint)
        if fallback:
            add(hint, person, fallback, explicit=False, score=0.6)
    return out


def from_model(rows, *, hint=None, subject=None):
    """Classify validated, disambiguated extractions, never model-supplied permissions."""
    out = []
    for row in rows:
        who = subject or row.get("entity")
        if not who:
            continue
        if who in ("person/i", "person/me", "person/我"):
            who = SELF
        kind = row["kind"]
        if kind == "relation":
            schema = "relationship"
            data = {"predicate": row["label"], "target": row["target"]}
        elif kind == "action":
            schema = "episode"
            data = {"event": row["verb"], "occurred_at": row["occurredAt"]}
        elif kind == "attribute":
            key, value = row["key"], row["value"]
            normalized = key.casefold().replace(" ", "_")
            schema = hint
            if not schema:
                if normalized in {
                    "preference",
                    "likes",
                    "prefers",
                    "preferred_language",
                    "偏好",
                    "喜欢",
                }:
                    schema = "preference"
                elif normalized in {"instruction", "rule", "指令", "规则"}:
                    schema = "instruction"
                elif normalized in {"decision", "决策"}:
                    schema = "decision"
                elif row["memoryCategory"] == "context":
                    schema = "working_memory"
                elif row["memoryCategory"] == "identity":
                    schema = "profile"
                else:
                    schema = "fact"
            if schema == "preference" and isinstance(value, str):
                data = _preference(value)
            elif schema == "decision":
                data = {"topic": key, "decision": value}
            elif schema == "instruction":
                data = {"key": key, "rule": value}
            elif schema in ("profile", "fact", "working_memory"):
                data = {"key": key, "value": value}
            else:
                continue
        else:
            continue
        if not hint or schema == hint:
            out.append(_candidate(schema, who, data, explicit=False, confidence=0.8))
    return out
