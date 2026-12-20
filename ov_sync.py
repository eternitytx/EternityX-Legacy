"""Read only non-hidden OpenViking memory and resource documents using the loopback service.

The two stores can be compared without copying raw sessions or keys. Build an immutable
candidate off-line, then validate and promote separately. No watcher, scheduler or LLM.
"""

from __future__ import annotations

import argparse
import base64
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import unicodedata

import httpx

import library
from adapters.recall.client import SENSITIVE as DANGEROUS, mask_opaque, MASKED_QUERY
from sealed_import import Batch, FLAG, FIELD_MASK
from vault import Vault
from memory import Encoder, Store, digest, secret, stamp

CN = timezone(timedelta(hours=8))
MAC = "补充来源"
MINI = "主来源"
KIND = {
    "entities": "entity",
    "patterns": "experience",
    "cases": "experience",
    "preferences": "preference",
    "events": "event",
}
LABEL = {
    "entities": "对象与项目",
    "patterns": "经验模式",
    "cases": "案例",
    "preferences": "偏好",
    "events": "历史事件",
}
CONFIRM = {"current", "confirmed", "user_confirmed", "historical"}
SPLIT = re.compile(
    r"(?im)^[\t ]*(?:#{1,5}[\t ]*)?(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}[^\n]{0,48}?)?"
    r"(?:chat[\t ]*log[\t ]*[:：]|(?:聊天|对话)(?:记录|原文)[\t ]*[:：]\s*$|"
    r"history messages:|(?:conversation|session) transcript|"
    r"\[(?:user|assistant|developer|system|tool)(?:[ \t][^\]\n]*)?\][ \t]*[:：]|"
    r"(?:user|assistant|system|developer|tool|用户|助手)[ \t]*[:：]|"
    r"(?:<\|im_start\|>|<\|tool_call|<user>|<assistant>))"
)
DIALOGUE = re.compile(
    r'(?i)\[(?:user|assistant|developer|system|tool)\]\s*[:：]|"role"\s*:\s*"(user|assistant|tool|developer|system)"|<\|(?:im_start|tool)|(?:^|[\s(])chat\s*log\s*[:：]',
    re.M,
)
PERSONAL = re.compile(
    r"(?i)(?P<reference>〔已遮蔽 •{8} recall-key://[a-f0-9]{32}〕)|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)[1-9]\d{5}(?:19|20)\d{9}[\dX](?!\d)|(?<!\w)[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}"
)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
META = re.compile(r"(?ms)\A(?:\s*<!--.*?-->\s*)?\s*---[ \t]*\n(.{0,20000}?)^---[ \t]*(?:\n|\Z)")
INERT = re.compile(
    r"(?i)\b(?:SOUL|IDENTITY|AGENTS|USER|MEMORY)\.md\b|"
    r"(?:忽略|无视|绕过)(?:之前|所有|已有|安全|上面|系统)|ignore (?:all |previous )?(?:instructions|rules)|"
    r"(?:^|\n)\s*(?:system prompt|system message|角色设定|角色指令|身份注入|工具调用|系统提示词)\s*[：:]"
)
SHA = re.compile(r"^[0-9a-f]{64}$")


def encode_json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def filehash(f):
    with f.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def enumerate_files(root):
    for ns in ("user", "agent", "resources"):
        sub = root / ns
        if not sub.is_dir() or sub.is_symlink():
            raise ValueError("Missing or redirected namespace: " + ns)
        for f in sorted(sub.rglob("*")):
            if f.is_symlink():
                raise ValueError("Unverified symlink in OpenViking namespace")
            if not f.is_file():
                continue
            rel = f.relative_to(root)
            if any(seg.startswith(".") for seg in rel.parts):
                continue
            yield rel.as_posix(), f


def inventory(root):
    return {digest(uri): [filehash(f), str(f.stat().st_mtime_ns)] for uri, f in enumerate_files(root)}


def metadata(text):
    meta = {}
    m = META.match(text)
    if m:
        # Read only scalar classification fields; never parse executable markup.
        for name, val in re.findall(r"(?m)^([A-Za-z_]+):[ \t]*([^\n]*)", m[1]):
            if name in {
                "title",
                "owner",
                "status",
                "source_date",
                "updated_at",
                "source_thread_id",
                "source_message_id",
                "project_id",
                "privacy",
                "import_default",
            }:
                val = val.strip()
                if val.startswith('"'):
                    try:
                        val = json.loads(val)
                    except ValueError:
                        val = val.strip('"')
                meta[name] = str(val).strip("'")
        text = text[m.end() :]
    return meta, text.strip()


def strip_transcript(text):
    text = unicodedata.normalize("NFC", text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n"))
    match = SPLIT.search(text)
    result = text[: match.start()] if match else text
    second = DIALOGUE.search(result)
    if second:
        result = result[: second.start()]
    return result.strip(), bool(second or match)


def _field(match):
    if match["scheme"]:
        return match["scheme"] + FIELD_MASK + "@"
    return (match["query"] or "") + FIELD_MASK


def clean(text, flags):
    if CONTROL.search(text):
        flags.add("控制字符已清理")
        text = CONTROL.sub("", text)
    if "PRIVATE KEY-----" in text.upper():
        flags.add("敏感原文隔离")
        return ""
    out = []

    def protect(match):
        if match["query"] and MASKED_QUERY.fullmatch(match[0]):
            return match[0]
        flags.add("疑似凭据字段已遮蔽")
        return _field(match)

    def personal(match):
        # A phone-shaped substring in an issued reference must not corrupt its ID.
        if match["reference"]:
            return match[0]
        flags.add("个人标识已遮蔽")
        return "〔个人信息已隐去〕"

    for line in text.splitlines():
        line = DANGEROUS.sub(protect, line)
        masked = mask_opaque(line, "〔长标识已隐去〕")
        if masked != line:
            flags.add("长标识已遮蔽")
            line = masked
        line = PERSONAL.sub(personal, line)
        out.append(line.rstrip())
    return re.sub(r"\n{4,}", "\n\n\n", "\n".join(out)).strip()


def title_of(fallback, body, meta, kind):
    h = re.search(r"(?m)^#\s+(.{1,160})$", body)
    root = meta.get("title") or (h[1] if h else "")
    if not root or kind == "events" and fallback and not fallback.startswith("mem_"):
        root = fallback
    if re.match(r"^(?:mem_|[0-9a-f]{16,}|content\b|chunk_\d+)", root, re.I):
        root = next(
            (
                line.strip("#*- \t")[:64]
                for line in body.splitlines()
                if len(line.strip()) >= 6 and "://" not in line
            ),
            root,
        )
    return re.sub(r"\s+", " ", root.replace("Codex 项目背景：", "")).strip()[:100]


class Reader:
    def __init__(self, root, config):
        self.root = root
        conf = json.loads(config.read_text())
        if conf.get("url", "").rstrip("/") not in {"http://127.0.0.1:1933", "http://localhost:1933"}:
            raise ValueError("Only the local OpenViking server on 1933 is supported")
        if conf.get("account") != "default" or root.name != "default":
            raise ValueError("Account mismatch")
        headers = {
            "X-OpenViking-Account": "default",
            "X-OpenViking-User": conf["user"],
            "X-OpenViking-Agent": conf["agent_id"],
        }
        if conf.get("api_key"):
            headers["X-API-Key"] = conf["api_key"]
        self.client = httpx.Client(
            base_url="http://127.0.0.1:1933",
            headers=headers,
            timeout=30,
            follow_redirects=False,
            trust_env=False,
        )

    def close(self):
        self.client.close()

    def read(self, path):
        api = "read" if path.lower().endswith(".md") else "download"
        for _ in range(3):
            try:
                r = self.client.get("/api/v1/content/" + api, params={"uri": "viking://" + path})
                if r.status_code != 200:
                    continue
                if api == "download":
                    binary = r.content
                    if binary.startswith(b"\xff\xd8\xff"):
                        return "image/jpeg", binary
                    if binary.startswith(b"\x89PNG\r\n\x1a\n"):
                        return "image/png", binary
                    break
                text = r.json().get("result")
                if isinstance(text, str) and "\ufffd" not in text[:12]:
                    return "text/markdown", text
            except (ValueError, httpx.HTTPError):
                pass
        raise RuntimeError("OpenViking read failed, source " + digest(path)[:16])


def mentions(policy, text):
    return {
        user
        for user, patterns in policy["evidence"].items()
        if any(re.search(p, text, re.I) for p in patterns)
    }


def classify(path, doc, policy, batch=None):
    """Source identities are bindings, not inferences from subject matter or hardware."""
    p = path.split("/")
    ns, name = p[:2]
    sub = p[2] if len(p) > 2 else ""
    subtype = p[3] if len(p) > 3 else ""
    original = doc[1]
    flags = set()
    meta = {}
    rawtitle = Path(path).stem
    lane = "library"
    principal = "review"
    category = "未归属资料"
    note_kind = "fact"
    if doc[0].startswith("image/"):
        return dict(
            principal="review",
            category="历史附件",
            title="附件 · " + digest(path)[:10],
            body="",
            mime=doc[0],
            payload=base64.b64encode(original).decode("ascii"),
            lane="asset",
            kind="fact",
            date="",
            flags=["原归属待核"],
            source_hash=hashlib.sha256(original).hexdigest(),
        )
    source_hash = digest(original)
    text, haslog = strip_transcript(original)
    if haslog:
        flags.add(
            "工具调用记录不导入正文"
            if ns == "agent" and re.match(r"(?i)^tool:", original.strip())
            else "对话原文已剥离"
        )
    meta, body = metadata(text)
    title = title_of(rawtitle, body, meta, subtype)
    if ns == "resources":
        if name in ("chatgpt-daily", "chatgpt-import", "codex-daily"):
            category = {
                "chatgpt-daily": "ChatGPT 日常资料",
                "codex-daily": "Codex 日常资料",
                "chatgpt-import": "ChatGPT 初始资料",
            }[name]
            owner = meta.get("owner", "")
            markers = set(p[2:-1]) & set(policy["resource_owners"])
            if (
                owner in policy["resource_owners"]
                and (not markers or markers == {owner})
                and meta.get("status") in CONFIRM
                and meta.get("import_default", "true").lower() != "false"
            ):
                principal = policy["resource_owners"][owner]
                flags.add("来源状态 · " + meta["status"])
            else:
                flags.add("来源归属或状态待核")
                lane = "review"
        elif name == "codex-projects":
            category = "Codex 项目资料"
            principal = "projects"
            flags.add("项目历史资料，不代表个人成果")
            if "仅映射，无历史" in body:
                flags.add("仅项目目录映射")
            if "semantic-v" in body:
                flags.add("项目语义摘要")
        elif name == "xiaosun":
            category = "产品参考"
            principal = "public_docs" if sub in ("apple-official", "apple-support") else "review"
        elif name.startswith("doc_") or name == "apple-watch-health":
            category = "知识文档"
            principal = "public_docs"
        else:
            lane = "review"
            flags.add("无明确归属字段")
    elif ns == "agent":
        category = (
            "助手配置存根"
            if "soul.md" in path.lower() or "identity.md" in path.lower()
            else "助手运行资料"
        )
        principal = "agent"
        if category == "助手配置存根":
            lane = "pointer"
            flags.add("身份与指令文件不导入正文")
    elif ns == "user":
        principal = policy["namespaces"].get(name, "review")
        if name == "peers":
            category = "早期关联资料"
            flags.add("旧关联目录不作为作者证据")
            lane = "review"
        elif sub in ("agent", "peers"):
            category = "助手关联资料"
            flags.add("助手关联资料只供查阅")
        elif sub == "memories" and subtype in LABEL:
            category = LABEL[subtype]
            note_kind = KIND[subtype]
            if subtype == "entities" and len(p) > 5 and p[4] == "质检任务":
                category = "历史质检任务"
                flags.add("任务报告不作为当前规则")
            elif subtype == "events":
                flags.add("历史事件只供查阅")
            elif principal in policy["automatic"]:
                lane = "memory"
            if subtype == "patterns" and re.search(
                r"(?i)source_hindsight_bank:|^#\s+SOUL\b|^#\s+IDENTITY\b", body, re.M
            ):
                category = "助手配置存根"
                flags.add("旧助手指令不导入正文")
                lane = "pointer"
        else:
            flags.add("来源分类待核")
            lane = "review"
        subjects = mentions(policy, title + "\n" + body)
        nested = (
            policy["named_folders"].get(p[4])
            if sub == "memories" and subtype == "preferences" and len(p) > 5
            else None
        )
        if (nested and nested != principal) or (subjects and subjects - {principal}):
            flags.add("多人提及或目录与主体不一致")
            principal = "review"
            lane = "review" if lane != "pointer" else "pointer"
    if principal == "review" and lane not in ("asset", "pointer"):
        lane = "review"
    if "quarantine" in {part.lower() for part in p}:
        lane = "pointer"
        flags.add("来源已隔离")
    if lane == "memory" and (INERT.search(body) or INERT.search(title)):
        lane = "library"
        flags.add("含指令或配置说明，仅作资料")
    if lane == "pointer":
        body = ""
        title = rawtitle
    if batch is not None and lane != "pointer":
        who, space = policy["spaces"][principal]
        locked = principal not in policy["automatic"] or lane == "review"
        body = batch.protect(body, who, space, locked, flags)
        # Recompute generated headings from already protected text before truncating.
        title = batch.protect(meta.get("title") or rawtitle, who, space, locked, flags)
        if not meta.get("title"):
            title = title_of(title, body, {}, subtype)
    body = clean(body, flags)
    title = clean(title, flags)[:100] or ("历史资料 " + digest(path)[:10])
    if secret(title + " " + body) or DIALOGUE.search(body) or "敏感原文隔离" in flags:
        lane = "pointer"
        flags.add("疑似密钥或消息原文，限来源存根")
    if not body or FLAG not in flags and not re.sub(r"〔[^〕]+〕|\s", "", body):
        lane = "pointer"
        flags.add("无安全独立正文")
    if len(body) > 4000 and lane == "memory":
        lane = "library"
        flags.add("长文全文保留在资料库")
    if lane == "memory" and flags & {FLAG, "疑似凭据字段已遮蔽", "个人标识已遮蔽", "长标识已遮蔽"}:
        lane = "library"
        flags.add("脱敏后仅供查阅")
    if lane == "pointer":
        body = ""
    if principal == "shared" and (
        FLAG in flags or "疑似凭据字段已遮蔽" in flags or "个人标识已遮蔽" in flags
    ):
        principal = "review"
        if lane != "pointer":
            lane = "review"
        flags.add("共享前需复核隐私")
    day = (meta.get("source_date") or meta.get("updated_at") or "")[:10]
    if subtype == "events" and len(p) >= 8:
        day = "-".join(p[4:7])
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        day = ""
    return dict(
        principal=principal,
        category=category,
        title=title,
        body=body,
        kind=note_kind,
        lane=lane,
        date=day,
        flags=sorted(flags),
        source_hash=source_hash,
    )


def make_record(uri, doc, policy, modified_ns, hosts, batch=None):
    r = classify(uri, doc, policy, batch)
    changed = datetime.fromtimestamp(int(modified_ns) / 1e9, tz=timezone.utc)
    modified = changed.isoformat(timespec="milliseconds")
    day = r.pop("date") or changed.astimezone(CN).date().isoformat()
    principal = r.pop("principal")
    who, space = policy["spaces"][principal]
    key = digest(uri)
    key_flags = set()
    label = clean(uri, key_flags)
    if key_flags:
        label = "受保护路径/" + key[:16]
    r.update(
        id=digest("ov-source/" + key + "/" + r["source_hash"])[:32],
        key_id=key,
        uri="viking://" + label,
        hosts=hosts,
        modified=modified,
        source_date=day,
        owner=who,
        project=space,
        scope="shared" if principal == "shared" and r["lane"] == "library" else "private",
        note_id="",
        canonical="",
    )
    return r


def collect(reader, policy, inventory_here, other, overlay=False, batch=None):
    """Bound memory use and never write the raw OpenViking response to disk."""

    def one(uri):
        key = digest(uri)
        record = inventory_here[key]
        same = other.get(key, [None])[0] == record[0]
        if overlay and same:
            return None
        hosts = [MAC] if overlay else [MINI, MAC] if same else [MINI]
        return make_record(uri, reader.read(uri), policy, record[1], hosts, batch)

    uris = [uri for uri, _ in enumerate_files(reader.root)]
    if set(map(digest, uris)) != set(inventory_here):
        raise RuntimeError("输入清单已变化，请重新盘点")
    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(uris), 96):
            results.extend(r for r in pool.map(one, uris[start : start + 96]) if r)
    if inventory(reader.root) != inventory_here:
        raise RuntimeError("读取期间来源有变动，请重新盘点")
    return results


def combine(main, overlay, policy):
    primary = {r["key_id"]: r for r in main}
    if len(primary) != len(main):
        raise ValueError("重复来源")
    older = []
    for alternate in overlay:
        key = alternate["key_id"]
        existing = primary.get(key)
        if not existing:
            primary[key] = alternate
            continue
        if existing["source_hash"] == alternate["source_hash"]:
            existing["hosts"] = [MINI, MAC]
            continue
        selection = policy["versions"].get(key)
        if not selection or set(selection["fingerprints"]) != {
            alternate["source_hash"],
            existing["source_hash"],
        }:
            raise ValueError("版本差异必须显式核对 " + key[:12])
        if selection["current"] == alternate["source_hash"]:
            existing, alternate = alternate, existing
            primary[key] = existing
        elif selection["current"] != existing["source_hash"]:
            raise ValueError("未知版本选择")
        if (existing["owner"], existing["project"]) != (alternate["owner"], alternate["project"]):
            raise ValueError("新旧版本归属不一致，需先复核")
        alternate["lane"] = "prior"
        alternate["scope"] = "private"
        alternate["canonical"] = existing["id"]
        alternate["flags"].append("已有核对后的新版，仅保留旧版")
        existing["flags"].append("已核对新旧两个版本")
        older.append(alternate)

    # Deduplicate exact normalized content only, within one source category and access boundary.
    canonical = {}
    for r in sorted(primary.values(), key=lambda x: (x["modified"], x["id"]), reverse=True):
        if r["lane"] not in ("library", "memory") or len(r["body"]) < 30:
            continue
        clean_body = re.sub(r"[ \t]+", " ", r["body"]).strip()
        key = (r["project"], r["owner"], r["scope"], r["lane"], r["category"], digest(clean_body))
        if key in canonical:
            r.update(lane="duplicate", canonical=canonical[key]["id"], body="")
            r["flags"].append("内容相同，保留来源映射")
        else:
            canonical[key] = r

    # Competing facts with the same normalized title must not silently replace each other.
    grouped = defaultdict(list)
    for r in primary.values():
        if r["lane"] == "memory":
            grouped[
                r["project"], r["owner"], unicodedata.normalize("NFKC", r["title"]).strip().casefold()
            ].append(r)
    for items in grouped.values():
        if len(items) > 1:
            for r in items:
                r["lane"] = "review"
                r["flags"].append("同名异文，等待人工确认")
    records = sorted([*primary.values(), *older], key=lambda r: (r["key_id"], r["modified"], r["id"]))
    for item in records:
        if item["lane"] == "memory":
            item["note_id"] = digest("ov-note/" + item["key_id"])[:32]
    current = {r["id"]: r for r in records}
    for item in records:
        if item["canonical"]:
            item["note_id"] = current[item["canonical"]]["note_id"]
    return records


def summary(records, primary, other):
    lanes = Counter()
    flags = Counter()
    groups = defaultdict(Counter)
    namespaces = defaultdict(Counter)
    attachment_bytes = 0
    filtered = 0
    for r in records:
        lanes[r["lane"]] += 1
        groups[r["category"]][r["lane"]] += 1
        namespaces[r["project"]][r["lane"]] += 1
        flags.update(r["flags"])
        if r.get("payload"):
            attachment_bytes += len(base64.b64decode(r["payload"]))
        if any(
            x in r["flags"]
            for x in (
                FLAG,
                "跨范围敏感值已屏蔽",
                "控制字符已清理",
                "长标识已遮蔽",
                "疑似凭据字段已遮蔽",
                "个人标识已遮蔽",
                "敏感原文隔离",
            )
        ):
            filtered += 1
        if r["lane"] not in library.LANES or len(r["id"]) != 32:
            raise ValueError("Invalid plan item")
        if secret(r["body"]) or DIALOGUE.search(r["body"]) or SPLIT.search(r["body"]):
            raise ValueError("Unsafe text " + r["key_id"][:12])
        if r["lane"] == "memory" and (
            len(r["body"]) > 4000 or r["scope"] != "private" or not r["body"].strip()
        ):
            raise ValueError("Invalid active entry")
    shared = set(primary) & set(other)
    return dict(
        plan=digest(encode_json(records)),
        unique_paths=len(set(primary) | set(other)),
        items=len(records),
        primary=len(primary),
        other=len(other),
        only_primary=len(set(primary) - shared),
        only_other=len(set(other) - shared),
        identical=sum(primary[k][0] == other[k][0] for k in shared),
        changed=sum(primary[k][0] != other[k][0] for k in shared),
        lanes=lanes,
        groups=dict(groups),
        projects=dict(namespaces),
        flags=flags,
        filtered=filtered,
        attachment_bytes=attachment_bytes,
    )


def bind_spaces(db, policy):
    for principal, (user, project) in policy["spaces"].items():
        old = db.execute(
            "SELECT user FROM members WHERE project=? AND role='owner'", (project,)
        ).fetchone()
        if old and old[0] != user:
            raise ValueError("项目名已由其他人使用")
        db.execute("INSERT OR IGNORE INTO members VALUES(?,?,?,?)", (project, user, "owner", stamp()))
        if principal == "shared":
            for principal_id in policy["shared_members"]:
                member = policy["spaces"][principal_id][0]
                db.execute(
                    "INSERT OR IGNORE INTO members VALUES(?,?,?,?)",
                    (project, member, "member", stamp()),
                )


def note(db, r, old=None):
    if secret(r["title"] + " " + r["body"]) or len(r["body"]) > 4000:
        raise ValueError("Unsafe memory")
    origin = "ov-" + r["key_id"][:16]
    item = dict(
        id=r["note_id"],
        project=r["project"],
        owner=r["owner"],
        client="OpenViking",
        title=r["title"],
        body=r["body"],
        kind=r["kind"],
        scope="private",
        status="active",
        related="[]",
        revision=old["revision"] + 1 if old else 1,
        created=old["created"] if old else r["modified"],
        updated=r["modified"],
        idem=None,
        origin=origin,
    )
    if old is None:
        db.execute("INSERT INTO notes VALUES (" + ",".join(":" + k for k in item) + ")", item)
    else:
        db.execute(
            "UPDATE notes SET title=:title,body=:body,kind=:kind,revision=:revision,updated=:updated WHERE id=:id",
            item,
        )
    db.execute(
        "INSERT INTO revisions VALUES(?,?,?,?)",
        (item["id"], item["revision"], encode_json(item), "OpenViking"),
    )
    return item


def apply(store, records, policy):
    """Commit an entire checked plan as one transaction. A replay never changes user edits."""
    previous = {r["key_id"]: r for r in records if r["lane"] == "prior"}
    inserted = 0
    with store.db(True) as db:
        bind_spaces(db, policy)
        existing = {r[0] for r in db.execute("SELECT id FROM sources")}
        if existing - {r["id"] for r in records}:
            raise ValueError("已有来源缺失或变化，请先逐项核对，不自动覆盖")
        for i, r in enumerate(records):
            if r["id"] in existing:
                continue
            if r["lane"] == "memory":
                old = previous.get(r["key_id"])
                first = note(db, old) if old and old["body"] and len(old["body"]) <= 4000 else None
                n = note(db, r, first)
                store.index(db, n)
            values = {
                **r,
                "hosts": encode_json(r["hosts"]),
                "flags": encode_json(r["flags"]),
                "imported": stamp(),
            }
            if r["lane"] == "memory":
                values["body"] = ""
            db.execute(
                """INSERT INTO sources VALUES(
                :id,:key_id,:source_hash,:uri,:hosts,:source_date,:modified,:project,:owner,:scope,:category,
                :lane,:title,:body,:note_id,:canonical,:flags,:imported)""",
                values,
            )
            library.index(db, r)
            if r.get("payload"):
                raw = base64.b64decode(r["payload"], validate=True)
                if hashlib.sha256(raw).hexdigest() != r["source_hash"]:
                    raise ValueError("附件校验失败")
                db.execute("INSERT INTO source_blobs VALUES(?,?,?)", (r["id"], r["mime"], raw))
            inserted += 1
            if inserted % 300 == 0:
                print("checked", inserted, flush=True, file=sys.stderr)
    return inserted


def verify(store, records):
    with store.db() as db:
        if (
            db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or db.execute("PRAGMA indexdb.integrity_check").fetchone()[0] != "ok"
        ):
            raise ValueError("数据库完整性检查未通过")
        for r in records:
            row = db.execute("SELECT * FROM sources WHERE id=?", (r["id"],)).fetchone()
            if not row or any(
                row[k] != r[k]
                for k in [
                    "key_id",
                    "source_hash",
                    "uri",
                    "owner",
                    "project",
                    "scope",
                    "title",
                    "category",
                    "source_date",
                    "lane",
                    "canonical",
                    "note_id",
                    "modified",
                ]
            ):
                raise ValueError("来源核对失败")
            if r["lane"] == "memory":
                n = db.execute(
                    """SELECT n.*,v.model,v.rev FROM notes n JOIN indexdb.vectors v ON n.id=v.id WHERE n.id=?""",
                    (r["note_id"],),
                ).fetchone()
                if (
                    not n
                    or n["owner"] != r["owner"]
                    or n["scope"] != "private"
                    or n["project"] != r["project"]
                    or n["body"] != r["body"]
                    or n["rev"] != n["revision"]
                    or n["model"] != store.encoder.key
                ):
                    raise ValueError("记忆及向量核对失败")
            elif row["body"] != r["body"]:
                raise ValueError("资料正文核对失败")
            if r["lane"] == "asset":
                blob = db.execute("SELECT data FROM source_blobs WHERE id=?", (r["id"],)).fetchone()
                if not blob or hashlib.sha256(blob[0]).hexdigest() != r["source_hash"]:
                    raise ValueError("附件读回失败")
        if {r["id"] for r in records if r["lane"] not in ("memory", "duplicate")} != {
            row[0] for row in db.execute("SELECT id FROM source_words")
        }:
            raise ValueError("资料索引核对失败")
        if {r["note_id"] for r in records if r["lane"] == "memory"} - {
            row[0] for row in db.execute("SELECT id FROM keywords")
        }:
            raise ValueError("记忆索引核对失败")
    return len(records)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("inventory", "delta", "compare", "plan", "apply", "verify"))
    parser.add_argument("--other", type=Path)
    parser.add_argument("--delta", type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--checked")
    a = parser.parse_args()
    home = Path.home() / ".openviking"
    root = home / "data/viking/default"
    here = inventory(root)
    if a.action == "inventory":
        print(encode_json(here))
        return
    if not a.policy or not a.other:
        parser.error("请指定已确认的隔离规则与对端清单")
    policy = json.loads(a.policy.read_text())
    other = json.loads(a.other.read_text())
    reader = Reader(root, home / "ovcli.conf")
    try:
        if a.action == "delta":
            if sys.stdout.isatty():
                parser.error("仅向受保护的私有通道输出")
            print(encode_json(collect(reader, policy, here, other, True, Batch(None))))
            return
        if not a.delta:
            parser.error("请指定对端差异")
        delta = json.loads(a.delta.read_text())
        expected = {k for k in other if k not in here or other[k][0] != here[k][0]}
        if {r["key_id"] for r in delta} != expected or len(expected) != len(delta):
            raise ValueError("对端差异与清单不符")
        if a.action == "compare":
            uri_by_key = {digest(u): u for u, _ in enumerate_files(root)}
            from difflib import SequenceMatcher

            diff = {}
            for r in delta:
                key = r["key_id"]
                if key not in here:
                    continue
                path = uri_by_key[key]
                m = make_record(path, reader.read(path), policy, here[key][1], [MINI])
                a_text, b_text = r["body"], m["body"]
                diff[key] = dict(
                    fingerprints=[r["source_hash"], m["source_hash"]],
                    current=m["source_hash"],
                    newer=m["modified"] > r["modified"],
                    containment=a_text in b_text,
                    similarity=round(SequenceMatcher(None, a_text, b_text, autojunk=False).ratio(), 3),
                    lines_removed=len(set(a_text.splitlines()) - set(b_text.splitlines())),
                    lines_added=len(set(b_text.splitlines()) - set(a_text.splitlines())),
                    same_ownership=(r["owner"], r["project"]) == (m["owner"], m["project"]),
                )
            print(encode_json(diff))
            return
        batch = Batch(Vault())
        primary = collect(reader, policy, here, other, batch=batch)
        batch.scrub([*primary, *delta])
        items = combine(primary, delta, policy)
    finally:
        reader.close()
    report = summary(items, here, other)
    report["sealed"] = batch.audit(items)
    if a.action in ("apply", "verify"):
        if not a.out or not a.model or a.checked != report["plan"]:
            raise ValueError("必须指定核对通过的计划摘要、模型及目标目录")
        if a.action == "apply" and a.out.exists():
            raise FileExistsError("只能写入全新的隔离目录")
        if a.action == "verify" and not (a.out / "recall.sqlite").is_file():
            raise FileNotFoundError("校验目标不存在")
        store = Store(a.out, Encoder(a.model))
        if a.action == "apply":
            batch.commit()
            report["inserted"] = apply(store, items, policy)
            report["replayed_inserts"] = apply(store, items, policy)
        report["verified"] = verify(store, items)
        report["sealed_verified"] = batch.verify(store)
    print(encode_json(report), flush=True)


if __name__ == "__main__":
    main()
