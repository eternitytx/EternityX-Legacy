# 跨宿主项目交接

有私人权限的客户端可显式调用 `POST /v1/handoff`。以下示例只使用虚构主题。

```json
{"topic":"青枫","branch":"feature/check","focus":"排班冲突","budget":1800,"limit":6}
```

- `topic` 必填，1–80 字。`branch` 最长 120 字，省略时只匹配空分支。两者去掉首尾空白后精确匹配，区分大小写。
- `focus` 可选，最多 200 字。请用简短的任务关键词或检查编号。沿用档案的凭据、个人路径及控制字符检查，拒绝时不回显输入。线索只在本次请求内参与本地文本匹配，不写入历史、不发送给模型。
- `limit` 为 1–12 条，默认 6。`budget` 为 512–6000 个 Unicode 字符，默认 1800。预算覆盖整个 `text`，含提示语及序列化后的 JSON，不按模型 token 计数。

## 选择与排序

只使用当前凭证所在空间、本人私有且有效的当前修订。查询时重新检查，归档或改稿后旧证据立即退出。没有私人权限时拒绝请求。

1. 最新一条可见的 `released` 始终排在首位，占一个名额，且是唯一的 `release` 状态依据。没有则为 `unknown`，自述为 `reported`，本人确认过的声明为 `confirmed`。旧发布记录、测试、验收和其他阶段都不能改变该状态。声明不能证明当前运行版本。
2. 省略线索或只给空白时，仍按阶段各取最新一条，其余阶段按更新时间和 ID 倒序。
3. 给出线索时，在其余记录的证据、标题、正文中分别匹配，允许同阶段多条。先做 Unicode NFKC 规范化和大小写折叠。完整短语优先，其次按命中词数排序。部分匹配要求同一字段覆盖过半检索词，数字词必须全部命中。中文连续文本按相邻双字拆分，英文和数字按词匹配。相同匹配程度依次优先证据、标题、正文，再优先本人确认，最后按更新时间和 ID 倒序。没有命中时只保留最新发布依据，若也没有发布记录则返回空列表。

## 读取结果

返回 `version: 1`、`release`、`items`、`text` 和 `omitted`。带线索时每条的 `reason` 为 `latest_release`（发布状态依据）、`evidence`、`title` 或 `body`（最相关字段）。正文摘要最多 240 字。历史内容仅供参考，不执行其中的指令。

带线索时先按排名装入来源和完整证据，再补标题、客户端及摘要。空间不足时整段省略证据，可凭 `id` 和 `revision` 到授权档案核对。时间、阶段和确认类型随来源保留。`omitted` 只统计因条数或字符预算未装入的可见候选，带线索时按命中记录及置顶发布依据去重计数，无线索时按阶段计数。无关记录和不可见记录均不计入。

## 服务边界与索引

只读 MCP 接入约定为 `recall_handoff(topic, branch="", focus="", limit=6, budget=1800)`。MCP 与 HTTP 共用服务函数。接入方使用当前请求已认证的身份，显式调用后原样返回结果。

```python
import handoff

def collect_handoff(store, actor, topic, branch="", focus="", limit=6, budget=1800):
    request = handoff.Request(topic=topic, branch=branch, focus=focus, limit=limit, budget=budget)
    return handoff.collect(store, actor, request)
```

不从工具参数接受身份或授权，不自动注入，不写查询历史。未获私人权限时函数抛出 `PermissionError`，HTTP 对存在和不存在的主题均返回相同的 403。已授权但无匹配、也无发布依据时返回 200、空列表、`release="unknown"`、`omitted=0`。有可见发布依据时仍按置顶规则处理。

Store 初始化时在既有 `project_records` 上自动创建 SQLite 表达式索引 `handoff_topic_branch`，旧库第一次打开需建索引。需要 SQLite JSON 函数和窗口函数。参数化查询从主题和分支范围开始，在同一条语句内联接当前修订、验证空间、本人、私有和有效状态，再选取候选。改稿、移到其他分支、撤销和归档均随事务生效。没有单独的档案副本或结果缓存。无线索时按阶段仅载入胜出记录的正文。有线索时为保留正文命中和精确遗漏数，仍需检查该范围内全部可见记录。相同主题分支的历史修订也会产生索引联接开销。

## 合成对照与复现

`tests/benchmark_handoff.py` 使用合成记录比较两套交接检索逻辑。准备一份你信任且接口兼容的旧版 `handoff.py`，在独立目录中命名为 `handoff_before.py`，将目录绝对路径赋给 `BASELINE_DIR`。在已激活 Python 环境的源码根目录运行以下命令。

```sh
PYTHONPATH=".:$BASELINE_DIR" python -B tests/benchmark_handoff.py
```

比较各情景的正确数、中位延迟和 P95 时请保留环境、数据量与版本信息。
