"""Local installation and authenticated lookup of the two Recall Agent model grants."""

import runtime_config
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from assist import Assistant
from vault import MAX_VALUE, REF, Vault, canonical, prompt, read_private, secure_dir

FLASH_URL = runtime_config.FLASH_URL
FLASH_MODEL = runtime_config.FLASH_MODEL
ASTRA_URL = runtime_config.ASTRA_URL
ASTRA_MODEL = runtime_config.ASTRA_MODEL


def _routes():
    return {"flash": (FLASH_URL, FLASH_MODEL), "astra": (ASTRA_URL, ASTRA_MODEL)}


def review_route(slot):
    # Additional strong profiles are installed from the local terminal only.
    # The browser cannot set an endpoint, credential, or free-form model ID.
    if isinstance(slot, str) and re.fullmatch(r"sota-gpt-[a-z0-9][a-z0-9.-]{0,53}", slot):
        if slot[5:] != ASTRA_MODEL:
            return ASTRA_URL, slot[5:]
    # Extra slots are independent vault bindings, never arbitrary URLs.
    if isinstance(slot,str) and re.fullmatch(r"(chat|responses)-[a-z0-9][a-z0-9._-]{0,54}(/[a-z0-9][a-z0-9._-]{0,54})?",slot):
        protocol, name = slot.split("-",1)
        if name not in (ASTRA_MODEL,FLASH_MODEL) and ".." not in name:
            return (ASTRA_URL if protocol=="responses" else FLASH_URL),name
    return None


def _route(provider):
    return review_route(provider) or _routes()[provider]


def _scope(provider):
    # Vault IDs include owner and project. Never reuse a project key or another
    # model's grant, even when the input bytes are identical.
    route = hashlib.sha256(canonical(_route(provider))).hexdigest()
    return "Recall Agent:" + provider, route


def _exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


@contextmanager
def _locked(base, *, write=False):
    home = runtime_config.profile() if base is None else Path(base)
    home = home.absolute()
    if ".." in home.parts or any(p.is_symlink() for p in (home, *home.parents)):
        raise PermissionError("请使用真实的本机目录")
    if write and base is None:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        secure_dir(home)
    root = home / "Recall"
    folder = root / "config"
    for path in (root, folder):
        if not write and not _exists(path):
            yield None
            return
        secure_dir(path, create=write)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Lock the stable directory, since agent.json is replaced on each update.
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        config = folder / "agent.json"
        exists = _exists(config)
        if not write and not exists:
            yield None
            return
        vault = Vault(home, initialize=write and not exists)
        refs = _read(config, vault) if exists else {}
        yield config, vault, refs
    finally:
        os.close(fd)


def _encoded(vault, refs):
    payload = dict(version=1, providers=refs)
    tag = vault.tag(b"Recall/agent-config/v1\0" + canonical(payload))
    return canonical(dict(payload, tag=tag)) + b"\n"


def _read(config, vault):
    if stat.S_IMODE(config.lstat().st_mode) != 0o600:
        raise PermissionError("agent.json 需要 0600 权限")
    raw = read_private(config)
    try:
        refs = json.loads(raw)["providers"]
        if not isinstance(refs, dict) or not refs or not all(k in _routes() or review_route(k) for k in refs):
            raise ValueError()
        if not all(isinstance(ref, str) and REF.fullmatch(ref) for ref in refs.values()):
            raise ValueError()
        if not hmac.compare_digest(raw, _encoded(vault, refs)):
            raise ValueError()
    except (KeyError, TypeError, ValueError, RecursionError):
        raise PermissionError("Agent 配置完整性校验失败") from None
    return refs


def _assistant(vault, provider, ref):
    owner, project = _scope(provider)
    if vault.check(ref) != dict(owner=owner, project=project, locked=False):
        raise PermissionError("模型引用归属或版本不符")
    url, model = _route(provider)
    vault.model_binding(ref, url, model)
    return Assistant(url, model, ref)


def load(base=None, *, reviews=False) -> dict[str, Assistant]:
    """Return only configured providers. Never silently route around invalid data."""
    try:
        with _locked(base) as state:
            if state is None:
                return {}
            _, vault, refs = state
            return {name: _assistant(vault, name, ref) for name, ref in refs.items()
                    if bool(review_route(name)) == reviews}
    except Exception:
        raise PermissionError("Agent 配置、密文或模型绑定校验失败") from None


def _replace(config, data):
    fd, name = tempfile.mkstemp(dir=config.parent, prefix=".agent-")
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        os.replace(name, config)
    finally:
        Path(name).unlink(missing_ok=True)


def _grant(vault, ref):
    return vault.private / (vault.resolve(ref).stem + ".model.allow")


def install(provider, value, *, base=None):
    """Install or rotate one local credential. Never return its plaintext."""
    if not isinstance(provider, str) or (provider.lower() not in _routes() and not review_route(provider.lower())):
        raise ValueError("请指定 flash、astra 或已核对的 chat-、responses-、sota-gpt- 模型")
    provider = provider.lower()
    if isinstance(value, str) and value.isascii():
        value = value.encode("ascii")
    if (
        not isinstance(value, bytes)
        or not 1 <= len(value) <= MAX_VALUE
        or not re.fullmatch(rb"[!-~]+", value)
    ):
        raise ValueError("模型凭据须为非空可打印 ASCII，不能包含空格或换行")
    with _locked(base, write=True) as (config, vault, refs):
        old = refs.get(provider)
        # Both routes may change in one release. Preserve the other signed
        # entry verbatim so either slot can be reinstalled first.
        if old:
            info = vault.check(old)
            if info["owner"] != _scope(provider)[0] or info["locked"]:
                raise PermissionError("原引用归属不符")
        path = vault.seal(*_scope(provider), value)
        new = "recall-key://" + path.stem
        grant = _grant(vault, new)
        existed = _exists(grant)
        try:
            vault.model_binding(new, *_route(provider), allow=True)
            _assistant(vault, provider, new)
            if new != old:
                _replace(config, _encoded(vault, {**refs, provider: new}))
        except BaseException:
            if not existed:
                grant.unlink(missing_ok=True)
            raise
        if old and old != new:
            # Vault.revoke also removes program approvals. Only retire our model grant.
            _grant(vault, old).unlink(missing_ok=True)


def main():
    if len(sys.argv) != 2 or (sys.argv[1] not in _routes() and not review_route(sys.argv[1])):
        sys.exit("用法：agent_config.py flash、astra、chat-<模型 ID>、responses-<模型 ID> 或 sota-<GPT 模型 ID>，仅接受终端隐藏输入")
    provider = sys.argv[1]
    print(provider, *_route(provider))
    try:
        install(provider, prompt(False))
    except (KeyboardInterrupt, EOFError):
        sys.exit("已取消")
    except Exception:
        sys.exit("安装未完成，请检查本机配置、私有目录与模型授权。")
    print("配置已保存，请重新加载 Agent 配置。")


if __name__ == "__main__":
    main()
