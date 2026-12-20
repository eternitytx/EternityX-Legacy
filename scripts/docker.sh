#!/bin/sh
# Use a local Docker context. Keep the short-lived link out of container logs.
set -eu
cd "$(dirname "$0")/.."
if ! docker compose version >/dev/null 2>&1; then
  echo '请先安装 Docker 和支持 --wait 的 Compose v2。' >&2
  exit 1
fi
port=${RECALL_BETA_PORT:-19745}
case "$port" in
  *[!0-9]*|0*) echo '端口应为十进制整数。' >&2; exit 2 ;;
esac
if ! [ "$port" -ge 1024 ] || ! [ "$port" -le 65535 ]; then
  echo '端口需要在 1024 到 65535 之间。' >&2
  exit 2
fi
if ! docker compose up --build -d --wait; then
  echo '启动失败，请检查本机的 Docker 服务和端口，运行 docker compose logs recall 查看详情。' >&2
  exit 1
fi
docker compose exec -T recall python scripts/studio.py
