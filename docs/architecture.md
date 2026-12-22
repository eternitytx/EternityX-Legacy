# EternityX 0.99 Beta 架构与文档索引

版本 `0.99.0-beta.1`。首次使用请按[快速开始](quickstart.md)建立独立实例。示例中的服务根地址为 `http://127.0.0.1:19745`。文档中的 Flash、Astra 和 SOTA 表示任务使用的模型角色，实际的服务地址、模型和授权范围由实例配置决定。

EternityX（恒忆）的记忆引擎 **EternityX Core** 负责校验读写权限、保存记忆版本和检索。用户在 **EternityX Studio** 中查看来源、管理设备并设置授权范围。启用自动整理后，**Astra** 在授权范围内规划任务、查找证据并作出审核决定。

## 一条记忆怎样进入检索结果

1. **确认身份和空间。** Studio 通过管理会话操作，程序通过独立的客户端凭证操作。服务端核实成员、空间、私人读取权限和写入权限。客户端显示名、工作路径和分支名都无法证明身份。
2. **决定是否写入。** 用户可以手动保存，也可以授权连接器提交筛选过的候选。草稿留待本人核对，已生效的记录才进入日常检索。历史资料库有独立的查询入口。
3. **保存修订。** `memory.py` 负责记录与修订，`memory_events.py` 在同一事务中保存来源引用。新修订、归档和撤销会影响旧证据的可见性。后台处理前需要重新核对权限和版本。
4. **查找依据。** 服务在可见范围内结合关键词、向量与项目证据排序。客户端可以请求短上下文，或通过问答接口查看原文片段和待核对标记。相关性分数不能证明记录正确，混合多个分支或阶段时应回看原文。
5. **复核与纠正。** 在 Studio 查阅来源、改稿、归档或撤销。主动咨询、自动整理、模型外发与共享各有授权范围。关闭页面后服务仍可能处理已授权的任务。停止未来调用请核对相关计划、客户端及模型授权。

## 按用途查阅

| 用途 | 文档 |
| --- | --- |
| 管理实例 | [运行与恢复](operations.md) · [HTTPS](https.md) · [密钥引用](keys.md) · [模型绑定](agent-config.md) |
| 接入应用 | [开发手册](connectors.md) · [HTTP](http.md) · [启动记忆](startup.md) · [连接器诊断](bridge-v2.md) |
| 控制采集 | [自动记忆](automatic-learning.md) · [提炼规则](learning-rules.md) · [后台设置](studio-settings.md) · [授权与核对](studio-automation.md) |
| 查找记忆 | [本地问答](ask-routes.md) · [关联路径](ask-paths.md) · [客户端问答](bridge-ask.md) · [云端咨询](bridge-consult.md) |
| 调整检索 | [自动深查](adaptive-retrieval.md) · [每日检索优化](retrieval-optimization.md) · [署名共享与排序实验](adaptation.md) |
| 整理材料 | [记忆管家](agent.md) · [管家中心](desk.md) · [后台计划](caretaker.md) · [自主整理](curator.md) · [记忆演化](evolution.md) |
| 浏览资料 | [工作空间](workspace.md) · [主题目录](atlas.md) · [Markdown 档案](managed-archive.md) · [图片检索](images.md) |
| 接续项目 | [档案结构](dossier.md) · [提交草稿](bridge-project-draft.md) · [记录进度](bridge-events.md) · [交接规则](handoff.md) · [客户端交接](bridge-handoff.md) · [托管交接](managed-project-handoffs.md) |
| 核对项目 | [候选复核](review.md) · [Studio 操作](studio-reviews.md) · [复核接口](studio-review-api.md) · [修订历史](record-history.md) · [时间线](studio-timeline.md) · [时点查询](timeline.md) |
| 导出与迁移 | [整库事件与恢复](memory-events.md) · [项目导出](dossier-export.md) · [增量](dossier-delta.md) · [项目档案恢复](dossier-restore.md) |

## 信任范围

保护服务运行账户、卷、备份、客户端配置和会话。获得服务进程所用系统账户权限的人也可能读到原始记录。普通笔记、附件和导出没有逐条加密。连接器交给宿主的内容可能进入宿主模型和历史记录。开启云端处理前请检查原文、模型目的地和预算，撤销权限无法收回已经发出的内容。
