"""Ephemeral, owner-confirmed enrollment. Only the final transaction creates a device."""
from dataclasses import dataclass
from hashlib import sha256
import secrets
from threading import Lock
import time

import agent_queue
import device_registry as devices

LIFETIME = 600
INVALID = "配对已失效，请在原账号重新生成提示词。"


def digest(value):
    return sha256(value.encode()).digest()


def require(ok):
    if not ok:
        raise PermissionError(INVALID)


@dataclass(repr=False)
class Pending:
    owner: tuple
    session: str
    label: str
    deadline: float
    code: bytes | None
    ticket: bytes | None = None
    pin: str = ""
    info: dict | None = None
    approved: bool = False
    attempts: int = 0


class Pairing:
    def __init__(self):
        self.lock = Lock()
        self.items = {}

    def _prune(self):
        now = time.monotonic()
        for key in [k for k, p in self.items.items() if p.deadline <= now]:
            del self.items[key]

    def start(self, who, session, label, base, checksum):
        label = devices._display(label)
        with self.lock:
            self._prune()
            for key in [k for k, p in self.items.items() if (p.owner, p.session) == (who, session)]:
                del self.items[key]
            require(len(self.items) < 256)
            ident = secrets.token_hex(16)
            code = "rka_once_" + secrets.token_urlsafe(29)
            self.items[ident] = Pending(who, session, label, time.monotonic() + LIFETIME, digest(code))
            prompt = (f"请按 {base}/connect.md 用一次性授权码 {code} 为当前 Codex 或 Hermes 接入 EternityX（原 Recall），"
                      f"安装包 SHA256 为 {checksum}。只按已授权范围配置自动记忆，向我显示 6 位确认码，"
                      "等待我在原 Studio 确认，完成后验证。不要保存或复述授权码。")
            return dict(pair=ident, prompt=prompt, expires_in=LIFETIME, user=who[1], project=who[0])

    def manage(self, who, session, op, ident, pin):
        with self.lock:
            self._prune()
            p = self.items.get(ident)
            require(p and (who, session) == (p.owner, p.session))
            if op == "pair_cancel":
                del self.items[ident]
                return dict(status="cancelled")
            if op == "pair_approve":
                require(p.info and not p.approved)
                if not secrets.compare_digest(pin, p.pin):
                    p.attempts += 1
                    if p.attempts >= 3:
                        del self.items[ident]
                        raise PermissionError(INVALID)
                    raise ValueError("确认码不匹配")
                p.approved = True
                p.pin = ""
            return dict(status="approved" if p.approved else "claimed" if p.info else "waiting",
                        device={k: p.info[k] for k in ("computer", "channel", "program", "system")}
                        if p.info else None)

    def _find(self, key, field):
        self._prune()
        value = digest(key)
        for ident, item in self.items.items():
            if getattr(item, field) == value:
                return ident, item
        raise PermissionError(INVALID)

    def check(self, key, *, download=False):
        with self.lock:
            return self._find(key, "code" if download or key.startswith("rka_once_") else "ticket")[0]

    def claim(self, code, data):
        info = devices._info(data)
        require(info["channel"] in ("codex", "hermes"))
        with self.lock:
            _, p = self._find(code, "code")
            ticket = "rka_wait_" + secrets.token_urlsafe(29)
            p.code = None
            p.ticket = digest(ticket)
            p.info = info
            p.pin = f"{secrets.randbelow(1000000):06d}"
            return dict(ticket=ticket, pin=p.pin)

    def redeem(self, store, ticket):
        with self.lock:
            _, p = self._find(ticket, "ticket")
            if not p.approved:
                return dict(status="waiting")
        # Always acquire the database before the registry when holding both.
        with store.db(True) as db, self.lock:
            ident, p = self._find(ticket, "ticket")
            require(p.approved and agent_queue.authorized(db, p.owner, p.session))
            del self.items[ident]
            root = devices.create(db, p.owner, p.label)
            actor = dict(project=p.owner[0], user=p.owner[1], id=root["id"])
            grant = devices.connect(db, actor, root["token"], p.info)
            return dict(status="connected", **grant)
