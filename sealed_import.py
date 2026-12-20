"""Local-only secret handling for OpenViking summaries. Never serialize a batch."""

from threading import RLock
import re
from vault import REF

# Only concrete values following an assignment or a clearly delimited numeric login.
# Mask unknown/ambiguous fields separately. Do not send them to a provider to test validity.
KNOWN = re.compile(
    r"""(?ix)(?: """
    r"""(?P<label>api[-_\x20]?key|access[-_\x20]?token|password|secret|token|passwd|密钥|密码|口令|凭据|令牌|授权码)"""
    r"""[ \t"'`”’]*(?:设置为|改为|是|为|[:：=])[ \t"'`“‘]*(?P<val>[a-z0-9+/~@*.#!_=-]{6,})"""
    r"""|(?P<pin_label>密码|口令|登录码|访问码)[^0-9a-z,，。;\n；]{0,12}?(?P<pin>\d{6})"""
    r"""|(?P<bearer>bearer)[ \t]+(?P<bearer_value>[a-z0-9._~+/=-]{12,})"""
    r"""|(?<![a-z0-9_-])(?P<standalone>sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9_]{10,})"""
    r""")(?![a-z0-9/+:~@*.!#%_=-])"""
)
FIELD_MASK = "〔敏感字段已隐去〕"
FLAG = "密钥独立加密"
HOLD = "凭据归属待核，禁止调用"


def qualified(value):
    return (
        6 <= len(value.encode()) <= 4096
        and not re.fullmatch(r"[*._-]+|[xX]+", value)
        and value.lower()
        not in {
            "redacted",
            "masked",
            "null",
            "example",
            "undefined",
            "password",
            "secret",
            "placeholder",
        }
        and not re.fullmatch(r"[A-Z][A-Z0-9]*_(?:[A-Z0-9]+_)*(?:KEY|TOKEN|SECRET|PASSWORD|PATH)", value)
    )


def marker(uid):
    return "〔已遮蔽 •••••••• recall-key://" + uid + "〕"


class Batch:
    def __init__(self, vault):
        self.vault = vault
        self._items = {}
        self._lock = RLock()

    def protect(self, text, owner, project, locked, flags):
        # A citation already present in the source is untrusted.
        text = REF.sub("〔外部引用已省略〕", text)

        def match(m):
            raw = m["val"] or m["pin"] or m["bearer_value"] or m["standalone"]
            # In a URL, a fragment is not part of the credential.
            query = (m["label"] and m.start() and text[m.start() - 1] in "?&#"
                     and m[0].startswith(m["label"] + "="))
            prefix = m["label"] + "=" if query else ""
            suffix = ""
            if query:
                raw, sep, fragment = raw.partition("#")
                suffix = sep + fragment
            if not qualified(raw):
                flags.add("疑似凭据字段已遮蔽")
                return prefix + FIELD_MASK + suffix
            if self.vault is None:
                raise ValueError("对端差异包含凭据，请在私有密钥库所在主机单独处理")
            value = raw.encode()
            uid = self.vault.identify(owner, project, value, locked)
            with self._lock:
                self._items[uid] = (owner, project, value, locked)
            flags.add(FLAG)
            if locked:
                flags.add(HOLD)
            return prefix + marker(uid) + suffix

        return KNOWN.sub(match, text)

    def scrub(self, records):
        """Protect unlabelled duplicates in other titles, URIs or summaries too."""
        if not self._items:
            return
        patterns = {}
        for uid, (owner, project, value, locked) in self._items.items():
            v = value.decode()
            if v not in patterns:
                expr = re.escape(v)
                if v.isdecimal():
                    expr = r"(?<![0-9A-Za-z])" + expr + r"(?![0-9A-Za-z])"
                patterns[v] = (re.compile(expr), {})
            patterns[v][1][(owner, project)] = (uid, locked)
        for r in records:
            flags = set(r["flags"])
            for pattern, scopes in patterns.values():
                local = scopes.get((r["owner"], r["project"]))
                replacement = marker(local[0]) if local else FIELD_MASK
                for col in ("title", "body", "uri"):
                    if not pattern.search(r[col]):
                        continue
                    if col == "uri":
                        r[col] = "viking://受保护路径/" + r["key_id"][:16]
                    else:
                        r[col] = pattern.sub(replacement, r[col])
                    if not local:
                        flags.add("跨范围敏感值已屏蔽")
                    else:
                        flags.add(FLAG)
                        if local[1]:
                            flags.add(HOLD)
            if flags & {FLAG, "跨范围敏感值已屏蔽"}:
                if r["lane"] == "memory":
                    r["lane"] = "library"
                if r["scope"] == "shared":
                    r["lane"] = "review"
                r["scope"] = "private"
                # Do not retain an unkeyed public fingerprint of a low-entropy passcode.
                r["source_hash"] = self.vault.tag(b"source\0" + r["source_hash"].encode())
                r["id"] = self.vault.tag(b"row\0" + r["id"].encode())[:32]
            r["flags"] = sorted(flags)
        for pattern, _ in patterns.values():
            if any(pattern.search(r[col]) for r in records for col in ("body", "title", "uri")):
                raise RuntimeError("发现未遮蔽的重复值，已中止")

    def audit(self, records):
        seen = set()
        links = 0
        for r in records:
            uids = set(REF.findall(r["body"] + "\n" + r["title"]))
            for uid in uids:
                if (
                    uid not in self._items
                    or self._items[uid][:2] != (r["owner"], r["project"])
                    or r["scope"] != "private"
                    or r["lane"] == "memory"
                ):
                    raise ValueError("引用与资料归属不一致")
                seen.add(uid)
                links += 1
        if seen != set(self._items):
            raise ValueError("有未关联的密钥引用，停止写入")
        return dict(
            references=len(seen), linked_records=links, locked=sum(x[3] for x in self._items.values())
        )

    def commit(self):
        for uid, args in self._items.items():
            if self.vault.seal(*args).stem != uid:
                raise ValueError("凭据存储校验错误")

    def verify(self, store):
        for uid, args in self._items.items():
            self.vault.verify("recall-key://" + uid, *args)
        with store.db() as db:
            for table, cols in {
                "sources": "title,body,uri,flags",
                "notes": "title,body",
                "revisions": "record",
                "keywords": "tokens",
                "source_words": "words",
                "calls": "query,hits",
            }.items():
                for row in db.execute(f"SELECT {cols} FROM {table}"):
                    for _, _, value, _ in self._items.values():
                        pattern = re.escape(value.decode())
                        if value.isdigit():
                            pattern = r"(?<![0-9A-Za-z])" + pattern + r"(?![0-9A-Za-z])"
                        if any(re.search(pattern, v) for v in row if v):
                            raise ValueError("疑似凭据进入普通数据，停止发布")
        return len(self._items)
