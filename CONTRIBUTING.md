# 参与开发

从空实例开始。用合成身份、测试项目和临时目录复现问题。提交改动时请说明预期行为、复现步骤、测试结果，以及对旧数据和访问边界的影响。涉及数据库变更时请说明恢复方法。

在已安装 [requirements.lock](requirements.lock) 的 Python 3.11 环境中，从项目根目录运行小范围回归。

```sh
PYTHONPATH=.:tests python -B -m unittest test_runtime_config test_open_distribution test_store
```

如需验证整个服务，运行 `python -B tests/beta_smoke.py /path/to/bge-small-zh-v1.5-f16.gguf`。脚本检查指定模型的校验值，在临时实例中写入并修订合成记忆，重启服务，核对主人与其他身份的检索结果。

首次打包前在干净源码目录运行 `python -B package_release.py --check`。完整 Git 检出可用 `python -B package_release.py ../recall-build` 生成源码 ZIP 和校验清单，输出目录必须尚不存在。分发前再次检查 ZIP 内容和提交历史。自动检查只识别部分凭据格式。

请勿提交实际配置、私人路径、真实会话、服务日志或账号数据。报告敏感问题时参阅 [SECURITY.md](SECURITY.md)。
