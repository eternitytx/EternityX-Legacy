# Recall 0.9 Beta

[English](README.en.md) · [快速开始](docs/quickstart.md) · [架构与文档](docs/architecture.md) · [接入客户端](docs/connectors.md)

Recall 是一套可自托管的长期记忆系统。用 Codex 记录项目决策，下一次在 Hermes 中就能检索同一空间里的有效版本。你也可以在 Recall Studio 查看记忆的来源、修改历史和授权范围。

## 第一次运行

使用一台电脑和一个空目录即可体验。首次运行需要联网下载依赖和约 48 MB 的中文向量模型。保存、检索和查看历史无需云端密钥。

**macOS**　安装 Apple 命令行工具后，双击 [Start Recall.command](Start%20Recall.command)。首次安装可能超过 20 分钟。运行期间保留终端窗口。

**Docker Compose**　在解压后的源码目录运行以下命令，等服务就绪后打开终端打印的一次性登录链接。

```sh
sh scripts/docker.sh
```

默认仅通过本机 `127.0.0.1:19745` 访问。登录链接两分钟内可用一次，请勿分享。两种启动方式使用独立存储，不能同时占用同一个端口。[更换端口、离线准备模型与停止服务](docs/quickstart.md)

## 用一条记忆了解 Recall

1. 在 Studio 创建私人记忆。例如标题写「松林项目」，正文写「验收安排在每周四上午」，保存为生效状态。
2. 搜索「松林项目什么时候验收」，打开结果核对原文，再将时间改为周五。在版本历史中确认旧值仍可查看。
3. 按[连接器说明](docs/connectors.md)给不同客户端单独签发凭证，选择同一身份与项目，在另一端检索更新后的决策。只需查阅时使用只读凭证。

## 功能与边界

| 用途 | 能力 |
| --- | --- |
| 记忆与资料 | SQLite、全文索引、本地 BGE 向量检索、版本与来源。历史资料库独立查询 |
| 客户端 | HTTP、MCP、Codex 钩子与 Hermes MemoryProvider。自动采集按身份、项目和客户端授权 |
| 整理与检索 | 可选 Flash 执行与 Astra 规划、项目发现、知识归类、冲突处理和检索优化。查看[记忆管家](docs/agent.md) |
| 多用户 | 身份、项目、设备凭证与共享范围。跨设备需单独配置[网络入口](docs/https.md) |
| 图片 | [本机图片处理](docs/images.md)的原生工具需要 macOS。可选云端视觉请求另行授权 |

## 自己掌握数据

- 默认实例保存在 macOS 的 `~/Library/Application Support/Recall Beta` 或 Docker 的 `/data` 持久卷。源码与实例分开。请保护整个目录和备份，记忆正文可在数据库中读取。
- [配置示例](.env.example)只放非敏感设置。首次身份和项目默认为 `owner` 与 `Recall`。模型角色可以指向不同的兼容服务，实际可用的模型由服务商和账号决定。按[配置说明](docs/agent-config.md)单独绑定凭据并确认允许发送的内容。
- 自动学习和云端处理各有授权范围。启用前请阅读[自动学习](docs/automatic-learning.md)与[设置](docs/studio-settings.md)。客户端收到的记忆可能进入其会话或模型上下文。
- 本版提供源码与启动器。未附带私人部署、数据库、账户、模型权重或已授权的客户端。请先用合成数据体验，升级前完成[备份与隔离恢复](docs/operations.md)。

[参与开发](CONTRIBUTING.md) · [安全与隐私](SECURITY.md) · [Apache-2.0](LICENSE) · [第三方说明](THIRD_PARTY_NOTICES.md)
