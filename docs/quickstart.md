# 在本机启动 EternityX 0.99 Beta

任选一种方式即可。macOS 原生版和 Docker 版各自保存资料，默认都使用本机端口 `19745`。首次启动需要联网下载依赖和一个约 48 MB 的中文向量模型。保存记忆、关键词和向量检索均可在本地运行，无需配置云端模型。

## macOS 原生版

1. 准备 Apple 命令行工具。若尚未安装，在终端运行 `xcode-select --install` 并完成系统提示。
2. 在解压后的项目根目录双击 **Start Recall.command**。也可在该目录的终端执行 `/bin/zsh -f "Start Recall.command"`。
3. 首次启动会校验并解压 uv，准备独立的 Python 3.11.15 和 [固定依赖](../requirements.lock)，编译本地推理库与图片工具，然后自动打开 Studio。请保留终端窗口，直到 Studio 打开。一次无缓存的 Apple 芯片 Mac 实测中，下载和准备依赖用了超过 20 分钟，之后还需要本机编译。实际耗时取决于网络和硬件。首次成功后，相同架构和依赖版本会复用运行环境。
4. 使用期间保留启动窗口。关闭浏览器标签后，重新双击启动器可再次打开 Studio。要停止服务，在第一个启动窗口按 **Control-C**。

资料目录默认为 `~/Library/Application Support/Recall Beta`，其中 `Recall/data` 保存数据库，`models` 保存模型，`python` 和 `runtime` 保存独立运行环境。编译和下载缓存默认放在 `~/Downloads/Cache/Recall-Beta`。启动器不安装后台常驻服务。图片工具编译失败时仍可使用文本功能。

若需同时运行第二套环境，请在项目根目录指定新的端口和本人专用的空目录。目录须为绝对路径，已有目录须为本人所有且权限为 0700。

```sh
RECALL_BETA_PORT=19746 RECALL_PROFILE="$HOME/Library/Application Support/Recall Test" \
  /bin/zsh -f "Start Recall.command"
```

## Docker 版

准备本机 Docker 引擎和支持 `--wait` 的 Compose v2，在项目根目录运行以下命令。

```sh
sh scripts/docker.sh
```

服务通过宿主机的 `127.0.0.1` 访问。启动完成后，在同一台电脑打开终端打印的完整链接。链接只能使用一次，两分钟后失效，请勿转发、截图或粘贴到工单中。仅打开 [Studio 首页](http://127.0.0.1:19745/) 时，可在登录框中输入链接里 `#` 后的部分。

| 操作 | 在项目根目录执行 |
| --- | --- |
| 重新获取登录链接 | `docker compose exec -T recall python scripts/studio.py` |
| 检查状态 | `docker compose ps` |
| 查看启动日志 | `docker compose logs --tail=60 recall` |
| 停止并保留资料卷 | `docker compose down` |
| 使用其他端口启动 | `RECALL_BETA_PORT=19746 sh scripts/docker.sh` |

脚本调用 `docker compose up --build -d --wait`，然后单独签发登录链接。容器内使用非 root 账户运行，数据卷 `recall-data` 挂载到 `/data`。容器内部监听所有接口以支持端口映射，请保持宿主机的回环地址绑定，仅将可信服务加入同一个 Docker 网络。不要使用主机网络模式。Docker 版不包含 macOS 原生图片工具。

## 初次使用和检查

首次登录默认使用本地身份 `owner` 和项目 `Recall`。可以新建一条不含个人信息的测试记忆，保存后按关键词搜索，再重启验证数据是否保留。默认地址下访问 [健康检查](http://127.0.0.1:19745/health) 应返回 `service` 为 `Recall` 且 `dimensions` 大于零。改过端口时请同步修改地址。

资料目录或 Docker 数据卷包含数据库、配置和本地凭据。请限制访问，备份时单独保护密钥。运行 `docker compose down -v` 会删除资料卷。更新前请先保留可恢复的备份。

## 可选设置

macOS 版可在终端中传入环境变量。Docker 版也可参考 [配置示例](../.env.example)，在项目根目录新建本机专用的 `.env`。仅在首次建立资料目录时设置身份和项目，例如下方的 `alex` 和 `Notes`。

```sh
RECALL_OWNER=alex RECALL_PROJECT=Notes /bin/zsh -f "Start Recall.command"
```

| 变量 | 用途 |
| --- | --- |
| `RECALL_OWNER`、`RECALL_PROJECT` | 初始身份和项目。已有资料继续使用原设置 |
| `RECALL_FLASH_URL`、`RECALL_FLASH_MODEL` | Flash 接口的 HTTPS 地址与模型 ID |
| `RECALL_ASTRA_URL`、`RECALL_ASTRA_MODEL` | Astra 接口的 HTTPS 地址与模型 ID |
| `RECALL_REDACT_NAMES` | 额外需要脱敏的姓名，以英文逗号分隔 |

请勿在地址、启动参数或 `.env` 里填写密钥。macOS 双击入口不会自动读取项目的 `.env`。

## 模型下载失败

安装脚本固定使用 [CompendiumLabs 转换的 BGE-small-zh-v1.5 F16 GGUF](https://huggingface.co/CompendiumLabs/bge-small-zh-v1.5-gguf/tree/5bf683e6a1bd454bbb60ba051088c50731d63fcb)。每次启动会检查文件大小和 SHA-256。已有文件校验失败时会停止，请先把原文件移到安全位置，再重试下载。

也可以手动[下载指定文件](https://huggingface.co/CompendiumLabs/bge-small-zh-v1.5-gguf/resolve/5bf683e6a1bd454bbb60ba051088c50731d63fcb/bge-small-zh-v1.5-f16.gguf)，用 `shasum -a 256 bge-small-zh-v1.5-f16.gguf` 或 `sha256sum` 核对以下摘要。

```text
ab9b81d9cd329c712eee379cf0068eabe6a5e2a01d0def61535eba9384085e2c
```

macOS 版将文件放到资料目录下的 `models/bge-small-zh-v1.5-f16.gguf` 后重启。Docker 版先构建镜像，再把已核验的文件导入空资料卷。以下命令假设文件保存在下载目录。

```sh
docker compose build
docker compose run --rm --no-deps -T \
  -v "$HOME/Downloads/bge-small-zh-v1.5-f16.gguf:/model.gguf:ro" recall \
  sh -eu -c 'umask 077
    mkdir -p /data/models
    test ! -e "$RECALL_MODEL"
    cp /model.gguf "$RECALL_MODEL"
    python scripts/prepare_model.py'
sh scripts/docker.sh
```
