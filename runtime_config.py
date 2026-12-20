"""Process configuration for the open-source distribution. No network or disk I/O at import."""

import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def profile():
    default = Path.home() / "Library/Application Support/Recall Beta"
    folder = Path(os.getenv("RECALL_PROFILE", default)).expanduser()
    if not folder.is_absolute() or ".." in folder.parts:
        raise ValueError("RECALL_PROFILE 必须使用绝对路径")
    return folder


def root():
    return profile() / "Recall"


def endpoint(role, default):
    value = (os.getenv(f"RECALL_{role}_URL") or default).strip().rstrip("/")
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.port == 0 or "\\" in value or parsed.scheme != "https" or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or any(c.isspace() or not c.isprintable() for c in value)):
        raise ValueError(f"RECALL_{role}_URL 需要不含凭据或查询参数的 HTTPS 地址")
    return value


def model(role, default):
    name = os.getenv(f"RECALL_{role}_MODEL") or default
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,127}", name):
        raise ValueError(f"RECALL_{role}_MODEL 无效")
    return name


FLASH_URL = endpoint("FLASH", "https://api.deepseek.com/chat/completions")
FLASH_MODEL = model("FLASH", "deepseek-chat")
ASTRA_URL = endpoint("ASTRA", "https://api.openai.com/v1/responses")
ASTRA_MODEL = model("ASTRA", "gpt-6.3-astra")
if FLASH_URL == ASTRA_URL or FLASH_MODEL == ASTRA_MODEL:
    raise ValueError("内置接口需使用不同的模型和协议地址。同一模型兼任两个角色时请在 Studio 中配置。")


def prepare(user, project):
    """Initialize only the selected operator profile, never another DB under RECALL_HOME."""
    from local_keys import identity
    from vault import Vault, canonical, exclusive, secure_dir

    folder = profile()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    secure_dir(folder)
    if folder.resolve() != folder:
        raise PermissionError("请为 Recall 选择真实的私有目录")
    cfg = secure_dir(secure_dir(root(), create=True) / "config", create=True)
    path = cfg / "studio.json"
    if not path.exists():
        if not all(re.fullmatch(r"[\w. @-]{1,64}", k) and k.strip() == k and k for k in (user, project)):
            raise ValueError("初始身份或项目名无效")
        exclusive(path, canonical(dict(user=user, project=project)))
    owner = identity(root())
    vault = Vault(initialize=True)
    vault.guards()
    os.environ["RECALL_FILE_GUARD"] = str(vault.private / "reject")
    return owner
