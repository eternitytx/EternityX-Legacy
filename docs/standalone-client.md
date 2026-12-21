# macOS 客户端与开发环境分离

已有 Recall 用户可以把 Codex 从开发目录或服务目录迁出。运行时保存在
`~/Library/Application Support/RecallClient/releases/`。Codex 继续使用原来的独立钩子目录、设备凭据和离线队列。已独立安装的 Hermes 插件无需改动。客户端不启动数据库、模型或后台服务。

## 一次性迁移

适用于标准 stdio 配置，要求已有三个受信任的 Recall 钩子，位于 `~/.codex` 的独立子目录内。先核对 `~/.codex/config.toml` 的 Recall 命令及 `hooks.json` 的适配器目录。使用受信任的 Recall 专用 Python 3.11 虚拟环境，基础解释器须为用户目录中的可移植发行版。需要已有 MCP 依赖及可连接的服务端。

在源码根目录执行，按实际部署替换示例中的解释器、钩子目录和域名。

```sh
"$PWD/.runtime/bin/python" -I -B mac/standalone_client.py \
  --hooks "$HOME/.codex/recall-owner-v3" \
  --studio https://recall.example.org/
```

省略 `--studio` 可跳过启动器安装。启用时需要 Xcode 命令行工具。
`~/Applications/Recall.app` 通过默认浏览器打开 Studio，仅保存 HTTPS 根地址，沿用浏览器登录。已有同名应用时停止。

安装器复制解释器、依赖和当前 MCP 适配器，仅替换 Recall 的启动路径并更新三个已核实钩子的信任摘要。使用新 Codex 进程校验钩子并调用 `recall_capabilities`。检查失败时回滚配置，遇到并发编辑时保留现场。安装成功后重新打开 Codex，让已有进程加载配置。

## 回退与开发

迁移前的配置在安装结果所示的 `~/.codex/recall-backups/` 子目录内。保留原运行环境，退出 Codex 后核对 `manifest.json` 记录的目标文件及摘要，按 original 字段将编号文件恢复到对应位置并保留原权限。若之后还有其他配置变更，请仅合并 Recall 相关部分。

在单独的开发克隆中运行测试。测试使用临时数据和独立端口。正式服务、用户凭据、运行时和自动备份均留在仓库之外。代码提交不会自动更新客户端或重启正式服务。
