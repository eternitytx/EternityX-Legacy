"""Run the browser against an isolated HTTPS fixture with a disposable certificate."""

import argparse
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address, IPv4Network
import json
import secrets
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from http_api import Network, NetworkAPI
from memory import Store
from recall import app_for
from test_store import Stub
from vault import Vault
from web_access import provision, signature_message
from web_portal import WebAccess


def cert(home):
    private = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False
        )
        .sign(private, hashes.SHA256())
    )
    pub = home / "certificate.pem"
    priv = home / "private.pem"
    pub.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    priv.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return dict(ssl_certfile=str(pub), ssl_keyfile=str(priv))


def check(home, out, members=False):
    vault = Vault(home, initialize=True)
    config = vault.root / "config"
    config.mkdir(mode=0o700)
    f = config / "studio.json"
    f.write_text(json.dumps(dict(user="demo", project="浏览器验收")))
    f.chmod(0o600)
    store = Store(vault.root / "data", Stub())
    test_key = store.issue("demo", "浏览器验收", "测试助手", "read", True, network=True)
    portal_key = provision(vault, True).decode()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        access = WebAccess.load(dict(origin=origin, proxy="127.0.0.1"), vault.root)
        network = Network("127.0.0.1", port, (IPv4Network("127.0.0.0/8"),), access)
        app = NetworkAPI(app_for(store, port - 1, network), store, port - 1, network)
        server = uvicorn.Server(
            uvicorn.Config(
                app, access_log=False, proxy_headers=False, ws="none", log_level="warning", **cert(home)
            )
        )
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(80):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            if members:
                from memory import digest
                from web_access import save_password
                pw = secrets.token_hex(14)
                save_password(vault.root, access.state(), pw, pw)
                kits = []
                for user in ("demo-a", "demo-b"):
                    key = store.issue(user, user, "Private", "write", True, network=True)
                    uid = store.auth(key)["id"]
                    invite = secrets.token_hex(32)
                    with store.db(True) as db:
                        db.execute("INSERT INTO learn_invites VALUES(?,?,?,?,?,?,?)",
                                   (uid, user, user, "codex", "Test", digest(invite), time.time()+600))
                    kits.append([user, key, invite, secrets.token_hex(12)])
                subprocess.run(["node", "tests/member_ui.cjs", origin], input=json.dumps(kits).encode(),
                               cwd=ROOT, check=True, timeout=55)
                return
            out.mkdir(mode=0o700, parents=True, exist_ok=False)
            signer = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(portal_key[4:]))
            signed = []
            for _ in range(3):
                stamp = int(time.time())
                nonce = secrets.token_hex(16)
                signature = signer.sign(signature_message(origin, stamp, nonce)).hex()
                signed.append(dict(time=stamp, nonce=nonce, signature=signature))
            password = "74" + secrets.token_hex(1) + "96"
            subprocess.run(
                ["node", "tests/https_ui.cjs", origin, str(out)],
                input=json.dumps([signed, test_key, password]).encode(),
                cwd=ROOT,
                check=True,
                timeout=90,
            )
        finally:
            server.should_exit = True
            worker.join(5)
        with store.db() as db:
            assert not db.execute("select 1 from clients where access='studio'").fetchone()
            assert db.execute("select count(*) from notes").fetchone()[0] == 1


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", type=Path)
    parser.add_argument("--members", action="store_true")
    parser.add_argument("--scratch", type=Path)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=opts.scratch) as tmp:
        check(Path(tmp), None if opts.members else opts.ui.resolve(), opts.members)
