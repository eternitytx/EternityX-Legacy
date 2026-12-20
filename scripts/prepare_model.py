"""Install the pinned embedding model outside the application tree."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import ssl
import tempfile
import urllib.request

import certifi

NAME = "bge-small-zh-v1.5-f16.gguf"
VERSION = "5bf683e6a1bd454bbb60ba051088c50731d63fcb"
URL = f"https://huggingface.co/CompendiumLabs/bge-small-zh-v1.5-gguf/resolve/{VERSION}/{NAME}"
SHA256 = "ab9b81d9cd329c712eee379cf0068eabe6a5e2a01d0def61535eba9384085e2c"
SIZE = 47_886_240


def verify(path: Path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != SIZE:
        raise ValueError("模型文件类型或大小不符")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != SHA256:
            raise ValueError("模型 SHA-256 不符")


def prepare(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists() and not path.is_symlink():
        print(f"首次启动，下载 {NAME}（约 48 MB）…", flush=True)
        context = ssl.create_default_context(cafile=certifi.where())
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            candidate = Path(temp) / NAME
            with urllib.request.urlopen(URL, timeout=90, context=context) as response, candidate.open("xb") as out:
                while chunk := response.read(256 * 1024):
                    if out.tell() + len(chunk) > SIZE:
                        raise ValueError("下载内容超过预期大小")
                    out.write(chunk)
            verify(candidate)
            # Publish only complete, verified files. Never replace an existing model.
            os.link(candidate, path)
    verify(path)
    print("本地向量模型校验通过。", flush=True)


def main():
    os.umask(0o077)
    path = Path(os.environ["RECALL_MODEL"])
    try:
        prepare(path)
    except (OSError, ValueError) as error:
        raise SystemExit(
            f"模型准备失败（{type(error).__name__}）。请检查网络或手动核对以下文件。\n"
            f"{path}\n{URL}\nSHA-256  {SHA256}"
        ) from None


if __name__ == "__main__":
    main()
