#!/usr/bin/env python3
"""Standalone stdio bridge for Recall's stateless HTTP MCP endpoint (POSIX)."""

import argparse
import fcntl
import http.client
import json
import os
from pathlib import Path
import platform
import re
import secrets
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit


_KEY = re.compile(r"rka_[A-Za-z0-9_-]{44}")
_ID = re.compile(r"[0-9a-f]{32}")
_SECRET = re.compile(r"(?i)rka_[a-z0-9_-]{44}|[a-f0-9]{64}|bearer\s+|(?:password|secret|token|api.key)\s*[:=]")
_LIMIT = 4 * 1024 * 1024


def _private(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise PermissionError("Private file required")


def _config(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        _private(f.fileno())
        raw = f.read(16385)
        if len(raw) > 16384:
            raise ValueError
        return json.loads(raw)


def _installation():
    folder = Path.home() / ".recall"
    folder.mkdir(mode=0o700, exist_ok=True)
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise PermissionError
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open("device-id", flags, 0o600, dir_fd=directory), "r+b") as f:
            _private(f.fileno())
            fcntl.flock(f, fcntl.LOCK_EX)
            value = f.read(34)
            if not value:
                value = secrets.token_hex(16).encode("ascii")
                f.write(value)
                f.flush()
                os.fsync(f)
            uid = value.decode("ascii").removesuffix("\n")
            if not _ID.fullmatch(uid):
                raise ValueError
            return uid
    finally:
        os.close(directory)


def _label(value):
    if not isinstance(value, str) or not value.isprintable() or _SECRET.search(value):
        return ""
    if any(c in value for c in "/\\@"):
        return ""
    return value.strip()[:60]


def _machine():
    name, system, hardware = platform.node(), platform.system(), platform.machine()
    if system == "Darwin":
        system = "macOS " + platform.mac_ver()[0]
        try:
            computer = subprocess.check_output(
                ["/usr/sbin/scutil", "--get", "ComputerName"], stderr=subprocess.DEVNULL,
                text=True, timeout=1).strip()
            name = _label(computer) or name
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            hardware = subprocess.check_output(
                ["/usr/sbin/sysctl", "-n", "hw.model"], stderr=subprocess.DEVNULL,
                text=True, timeout=1).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        system += " " + platform.release()
    return dict(computer=_label(name), system=_label(system), hardware=_label(hardware))


def _endpoint(config):
    raw = config["url"]
    if not isinstance(raw, str) or not re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?", raw):
        raise ValueError
    url = urlsplit(raw)
    if url.port == 0 or (url.scheme != "https" and url.hostname != "127.0.0.1"):
        raise ValueError
    return url


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _messages(response, sse):
    if not sse:
        raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError
        yield json.loads(raw)
        return
    left, data = _LIMIT, []
    while left > 0:
        line = response.readline(left + 1)
        left -= len(line)
        if left < 0:
            raise ValueError
        field = line.rstrip(b"\r\n")
        if field.startswith(b"data:"):
            data.append(field[5:].removeprefix(b" "))
        elif not field and data:
            yield json.loads(b"\n".join(data))
            data.clear()
        if not line:
            return
    raise ValueError


def _post(url, path, key, payload, version=None):
    # Direct connections only: never follow redirects or environment proxies.
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = cls(url.hostname, url.port, timeout=10 if path != "/mcp" else 60)
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key,
               "Accept": "application/json, text/event-stream" if path == "/mcp" else "application/json"}
    if path == "/mcp":
        headers["X-Recall-Consult"] = "1"
    if version:
        headers["MCP-Protocol-Version"] = version
    try:
        conn.request("POST", path, _encode(payload), headers)
        with conn.getresponse() as reply:
            if reply.status in (202, 204) and path == "/mcp" and "id" not in payload:
                return None
            mime = reply.headers.get_content_type()
            if reply.status != 200 or not (mime == "application/json" or
                                           path == "/mcp" and mime == "text/event-stream"):
                raise ValueError
            for msg in _messages(reply, mime == "text/event-stream"):
                if not isinstance(msg, dict):
                    raise ValueError
                if path != "/mcp":
                    return msg
                if msg.get("jsonrpc") != "2.0":
                    raise ValueError
                if "id" not in msg and str(msg.get("method", "")).startswith("notifications/"):
                    continue
                if ("id" not in payload or type(msg.get("id")) is not type(payload["id"])
                        or msg["id"] != payload["id"] or "method" in msg
                        or ("result" in msg) == ("error" in msg)):
                    raise ValueError
                return msg
            raise ValueError
    finally:
        conn.close()


def _pair(url, key, payload):
    if not key.startswith("rka_once_"):
        raise ValueError
    pending = _post(url, "/v1/device/pair", key, payload)
    ticket, pin = pending["ticket"], pending["pin"]
    if not (_KEY.fullmatch(ticket) and ticket.startswith("rka_wait_") and re.fullmatch("[0-9]{6}", pin)):
        raise ValueError
    print(f"请在原 EternityX Studio 核对账号、空间和设备，输入确认码 {pin}。", file=sys.stderr, flush=True)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        time.sleep(2)
        result = _post(url, "/v1/device/pair", ticket, {})
        if result.get("status") == "connected":
            return result
        if result.get("status") != "waiting":
            break
    raise ValueError


def connect(config: dict, client_info=None, *, pairing=False) -> dict:
    """Exchange the private device key. The installer must keep the result private."""
    try:
        url = _endpoint(config)
        channel = config.get("channel", "mcp")
        key = config["key"]
        if not _KEY.fullmatch(key) or channel not in ("codex", "hermes", "mcp"):
            raise ValueError
        info = client_info or {}
        program = _label(info.get("name")) or _label(config.get("program")) or "MCP"
        payload = dict(installation=_installation(), channel=channel, program=program,
                       profile=_label(config.get("program")),
                       agent=_label(config.get("agent")) or _label(info.get("agent")),
                       version=_label(info.get("version")), **_machine())
        grant = _pair(url, key, payload) if pairing else _post(url, "/v1/device/connect", key, payload)
        if (not _KEY.fullmatch(grant["token"]) or grant["token"] == key
                or not _ID.fullmatch(grant["client"]) or grant["channel"] != channel
                or not re.fullmatch(r"(?:[a-f0-9]{64})?", grant["learning_proof"])
                or not all(isinstance(grant[k], str) and grant[k].strip() for k in ("project", "user"))):
            raise ValueError
        return {k: grant[k] for k in ("token", "learning_proof", "client", "user", "project", "channel")}
    except Exception:
        raise RuntimeError("Recall device connection failed") from None


def _send(message):
    line = _encode(message)
    if _SECRET.search(line.decode("utf-8")):
        raise ValueError
    sys.stdout.buffer.write(line + b"\n")
    sys.stdout.buffer.flush()


def serve(path):
    token = version = url = None
    stream = sys.stdin.buffer
    while True:
        raw = stream.readline(65538)
        if not raw:
            return
        if len(raw) > 65537:
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(65538)
            _send(dict(jsonrpc="2.0", id=None, error=dict(code=-32600, message="Request too large")))
            continue
        uid, notify = None, False
        try:
            request = json.loads(raw)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ValueError
            method = request["method"]
            if method == "initialize":
                token = version = url = None
            if not isinstance(method, str) or _SECRET.search(_encode(request).decode("utf-8")):
                raise ValueError
            notify = "id" not in request
            if not notify:
                if type(request["id"]) not in (str, int):
                    raise ValueError
                uid = request["id"]
            if method == "initialize":
                if notify:
                    raise ValueError
                config = _config(path)
                url = _endpoint(config)
                child = connect(config, request.get("params", {}).get("clientInfo"))["token"]
                reply = _post(url, "/mcp", child, request)
                if "result" in reply:
                    negotiated = reply["result"]["protocolVersion"]
                    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", negotiated):
                        raise ValueError
                    _send(reply)
                    token, version = child, negotiated
                    continue
            else:
                if token is None:
                    raise ValueError
                reply = _post(url, "/mcp", token, request, version)
            if not notify:
                _send(reply)
        except Exception:
            if not notify:
                _send(dict(jsonrpc="2.0", id=uid, error=dict(code=-32000, message="Recall unavailable")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    serve(parser.parse_args().config)
