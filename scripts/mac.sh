#!/bin/zsh -f
set -euo pipefail
umask 077
cd "${0:A:h:h}"
if [[ "$RECALL_PROFILE" != /* || "$RECALL_PROFILE" == / || "$RECALL_PROFILE" == "$HOME" || "$RECALL_BUILD_CACHE" != /* ]]; then
  echo '请使用独立的绝对路径作为资料目录和编译缓存。' >&2
  exit 2
fi
if [[ "$RECALL_PORT" != <1024-65535> ]]; then
  echo 'RECALL_BETA_PORT 应为 1024 至 65535 之间的整数。' >&2
  exit 2
fi
export RECALL_HOME="$RECALL_PROFILE/Recall/data"
export RECALL_MODEL="$RECALL_PROFILE/models/bge-small-zh-v1.5-f16.gguf"
export TMPDIR="$RECALL_BUILD_CACHE/tmp"
export UV_CACHE_DIR="$RECALL_BUILD_CACHE/uv"
export UV_PYTHON_INSTALL_DIR="$RECALL_PROFILE/python"
mkdir -p "$RECALL_PROFILE" "$TMPDIR"
if [[ -L "$RECALL_PROFILE" || $(stat -f '%u:%Lp' "$RECALL_PROFILE") != "$UID:700" ]]; then
  echo '请确保资料目录属于本人、权限为 0700，且不为符号链接。' >&2
  exit 1
fi

# The runtime is private to this profile and this exact lockfile.
lock=$(shasum -a 256 requirements.lock | cut -c 1-16)
runtime="$RECALL_PROFILE/runtime/3.11.15-$lock-$(uname -m)"
python="$runtime/bin/python"
if [[ ! -x "$python" || ! -f "$runtime/.installed" ]]; then
  if ! xcode-select -p >/dev/null 2>&1 || ! xcrun --find clang >/dev/null 2>&1; then
    echo '请先在终端执行 xcode-select --install，完成 Apple 命令行工具安装后再双击。' >&2
    exit 1
  fi
  case "$(uname -m)" in
    arm64)
      arch=aarch64
      sha=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
    x86_64)
      arch=x86_64
      sha=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45 ;;
    *) echo '仅支持 Apple 芯片或 Intel 64 位 Mac。' >&2; exit 1 ;;
  esac
  version=0.14.0
  name="uv-$arch-apple-darwin"
  archive="$RECALL_BUILD_CACHE/$name-$version.tar.gz"
  unpack=$(mktemp -d "$TMPDIR/uv.XXXXXXXX")
  echo '首次准备 Python 和本地推理环境，编译依赖可能需要几分钟。'
  if [[ ! -f "$archive" ]] || [[ $(shasum -a 256 "$archive" | cut -d' ' -f1) != "$sha" ]]; then
    curl -fL --proto '=https' --proto-redir '=https' --retry 3 -o "$unpack/download" \
      "https://github.com/astral-sh/uv/releases/download/$version/$name.tar.gz"
    [[ $(shasum -a 256 "$unpack/download" | cut -d' ' -f1) == "$sha" ]] || {
      echo 'uv 下载校验失败，已停止。' >&2; exit 1
    }
    mv "$unpack/download" "$archive"
  fi
  tar -xzf "$archive" -C "$unpack" "$name/uv"
  uv="$unpack/$name/uv"
  if [[ ! -x "$python" ]]; then
    "$uv" --no-config venv --managed-python --python 3.11.15 "$runtime"
  fi
  CMAKE_ARGS="-DGGML_METAL=OFF -DGGML_NATIVE=OFF" CMAKE_BUILD_PARALLEL_LEVEL=3 \
    "$uv" --no-config pip install --python "$python" -r requirements.lock
  "$uv" --no-config pip check --python "$python"
  "$python" -B -c 'import sqlite3, llama_cpp, recall; sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(s)")'
  touch "$runtime/.installed"
  rm "$uv"
  rmdir "$unpack/$name" "$unpack"
fi
mkdir -p "$RECALL_PROFILE/Recall/bin"
if ! /bin/zsh -f mac/build-images; then
  echo '本地图片工具不可用，继续启动文本服务。' >&2
fi
exec "$python" -B scripts/launch.py
