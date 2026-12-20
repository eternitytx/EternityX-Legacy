# 离线演练恢复项目档案 v1

只接受 [本机导出](dossier-export.md) 的 `recall-dossier/1`。仅复原指定空间内本人当前生效的私有项目记录。整库备份与历史修订另见[快照流程](operations.md)。

## 操作

使用 Python 3.11 和项目依赖。先在可信环境中单独保存导出时打印的 `manifest_sha256`、空间名、本人标识。指纹只能核对内容，不能证明来源。不要从待验目录现算指纹来代替原值。

在无人并发修改的本机离线目录操作。归档、归档文件及输出父目录必须归当前用户所有，其他用户和组不能有权限。使用真实路径，避免符号链接、硬链接和 `..`。输出父目录须已存在，选在所有资料库和归档之外。下面以已有的 0700 目录 `.lab` 为例，将 PIN 换成单独保存的 64 位小写十六进制值。

```sh
umask 077
PIN='替换为原始清单指纹'
python -B dossier_restore.py .lab/project-archive \
  --sha256 "$PIN" --project demo --owner A --out .lab/trial
```

Python 接口为 `dossier_restore.restore(folder, target, sha256=pin, project="demo", owner="A")`。两个入口均要求外部指纹和明确归属。先检查清单指纹、字段、权限范围、文件集合和逐字节内容，只从同一份已校验的内存数据写入。清单上限 8 MiB，JSON 上限 64 MiB，单份 Markdown 上限 128 KiB。拒绝额外字段、重复编号、疑似凭据、密钥引用及含个人目录的文本。文本筛查无法识别所有隐私，两个目录都需按明文私有资料保管。

已有目标即使为空也拒绝。写入后重新只读打开，检查 SQLite 完整性、外键、记录数量、空授权表和所有导出字段。成功输出 `count`、降为自述的 `downgraded` 数量和 `manifest_sha256`。常规异常清理本次创建的目录。断电或强制终止可能留下残缺目录，请隔离保留并换新路径重试。

## 核对与边界

在相同的受保护环境中可再次只读查看合成示例。这里的身份仅是本机离线查询条件，不代表通过了身份认证。不要向不可信调用者开放此接口。

```python
import dossier
from dossier_export import ReadOnlyStore

view = ReadOnlyStore(".lab/trial")
actor = dict(project="demo", user="A", access="read", private=True)
items = dossier.current(view, actor)["items"]
print(len(items))
```

- 保留编号、当前修订号、创建及更新时间、作者、来源客户端、标题、正文、类型、主题、阶段、分支和证据原文。修订表每条只存当前版本，操作来源记为 dossier-restore。即使修订号大于 1，也没有补造历史。
- 人工确认统一降为自述，原状态以原始归档为准。证据只保留文本，不读取引用、不执行内容、不重新核实阶段。
- 不签发或恢复令牌、成员、角色、网络授权、关联关系和会话来源。没有普通笔记、附件、草稿、旧版或调用日志。默认不加载模型或生成搜索向量。用 `Store(root, encoder)` 重开时由 Recall 重建索引。
- 仅供离线演练，不要指向服务工作目录、接入生产或用试验库替换原库。
