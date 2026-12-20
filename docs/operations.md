# 运行与恢复

[快速开始](quickstart.md) · [架构与文档索引](architecture.md) · [网络接入](https.md)

## 区分源码、模型与实例

`RECALL_PROFILE` 指定实例根目录。macOS 默认使用 `~/Library/Application Support/Recall Beta`，Docker 容器内使用 `/data`。容器重建前，确认实例根目录已挂载到独立的持久卷。不要把其他实例的数据目录或整份用户主目录挂载进来。

| 相对于实例根目录 | 内容 |
| --- | --- |
| `Recall/data/` | 默认 `RECALL_HOME`，包含 `recall.sqlite` 和向量索引 |
| `models/` | 本地模型。自定义模型文件使用 `RECALL_MODEL` |
| `Recall/config/` | 已启用功能的私有配置和授权引用 |
| `Recall/vault/` | 凭据密文 |
| `.recall-keys/` | 独立解密与检查材料，恢复副本请与密文分开保管 |

单独修改 `RECALL_HOME` 只能更换数据库位置。要隔离完整实例，须同时检查 `RECALL_PROFILE`、模型路径、网络设置和操作员身份。不同实例请使用不同目录和端口。明文配置、密钥材料、日志、模型、下载的连接器配置和业务数据都应留在源码目录之外。

启动和打开 Studio 按[快速开始](quickstart.md)执行。启动进程、管理命令与备份命令须指向同一个实例。在服务端源码目录执行下文命令时，请使用已激活且已安装依赖的 Python 环境。Docker 部署请在容器内执行，并将备份复制到容器之外的受保护位置。

macOS 启动器完成初始化后，可在源码根目录用以下命令选择匹配当前依赖和架构的环境。自定义实例请替换根目录。若激活失败，请先检查实例和源码版本是否匹配。

```sh
export RECALL_PROFILE="$HOME/Library/Application Support/Recall Beta"
lock=$(shasum -a 256 requirements.lock | cut -c 1-16)
. "$RECALL_PROFILE/runtime/3.11.15-$lock-$(uname -m)/bin/activate"
```

## 日常检查

1. 在服务所在机器请求 `curl -fsS http://127.0.0.1:19745/health`，确认可达。服务存活后，再在 Studio 核对账号、空间和已有记录。
2. 程序接入前用 [HTTP 能力查询](http.md)确认读写权限。只需读取的客户端请签发只读凭证。默认命令行身份为 `owner`，项目为 `Recall`。多名使用者需分别建立身份和客户端凭证。
3. 关闭页面不会停止后台服务。检查[自动记忆设置](studio-settings.md)和[模型配置](agent-config.md)中的计划、授权及预算。迁移和试恢复时请停用外发，避免旧任务在新实例意外运行。

## 备份和隔离读测

下面的命令生成一个全库快照，在新的独立目录中恢复，再将恢复库里指定成员可见的记忆导出。运行前将 `BACKUP_ROOT` 指向可信、仅自己可访问且已有的备份目录。使用原有的本地模型文件。实例使用自定义身份时替换 `--user` 和 `--project`。

```sh
(
  set -eu
  umask 077
  : "${BACKUP_ROOT:?请指定备份目录的绝对路径}"
  dir=$(mktemp -d "$BACKUP_ROOT/recall.XXXXXXXX")
  python -B recall.py backup --out "$dir/snapshot"
  python -B recall.py restore --snapshot "$dir/snapshot" --out "$dir/isolated"
  RECALL_HOME="$dir/isolated" python -B recall.py export \
    --user owner --project Recall --out "$dir/readback"
  printf '请核对恢复结果和可见记录 %s\n' "$dir"
)
```

核对恢复结果中的表计数、`readback/memories.json` 和抽样记录的正文、修订、附件及归属。只读导出只覆盖当前成员可见的内容，不能单独证明全库完整。需要启动恢复实例时，请使用全新的实例根目录和端口，清除原实例的操作员、网络与模型授权配置，按实际情况另行签发测试凭证，核对不同成员之间的访问限制。

快照含私人记录、历史和附件，应按敏感数据保管。快照移除客户端凭证、登录码、会话和自动授权。完整回退还需同版本源码、依赖、模型、私有配置及独立保管的[凭据恢复材料](keys.md)。切换前停止写入，核对备份后的增量。保留原目录，先在隔离环境验证，再决定是否切换。可移植 JSON 的范围见[存储与隔离恢复](memory-events.md)。

## 可选功能

- 导入 OpenViking 时，先检查 `ov_sync.py` 的预演结果、归属冲突和计划指纹。仅在新的目录试导入。历史资料和未确认归属的内容需要单独核对。单次导入后没有自动同步。
- 图片上传和相似度检索依赖可用的图片处理工具。macOS 原生实现见[图片信号提取器](vision-native.md)。更改描述、恢复后重新检查每张图片的[客户端授权](images.md)。
- 需要单独的网络接口或 HTTPS 管理入口时，先查看[接入配置](https.md)。仅在本机运行时无须配置 SSH、外部域名或反向代理。
