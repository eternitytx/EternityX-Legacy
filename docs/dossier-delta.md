# 私人项目档案增量

用两次[真实 v1 导出](dossier-export.md)生成一个增量目录。以后只需保留基线、增量和单独保管的两枚可信清单指纹，即可重建目标导出。仅涵盖同一空间、同一本人的当前生效私有项目档案。没有历史修订、普通笔记、凭证、权限或整库数据。

## 离线操作

使用 Python 3.11 和本项目依赖。示例假设已有本人专用的 0700 目录 `.lab`，其中 `base` 和 `target` 是先后两次导出。将两个变量分别替换为各次导出时独立保存的 64 位小写 SHA-256。务必在可信渠道记录基线与目标的顺序、空间和本人标识。不要从收到的增量或待验证目录提取指纹作为信任依据。

```sh
umask 077
BASE='基线导出时的 manifest_sha256'
TARGET='目标导出时的 manifest_sha256'

python -B dossier_delta.py create .lab/base .lab/target \
  --base-sha256 "$BASE" --target-sha256 "$TARGET" --project demo --owner A \
  --out .lab/delta

python -B dossier_delta.py rebuild .lab/base .lab/delta \
  --base-sha256 "$BASE" --target-sha256 "$TARGET" --project demo --owner A \
  --out .lab/rebuilt

python -B dossier_export.py verify .lab/rebuilt --sha256 "$TARGET"
python -B dossier_restore.py .lab/rebuilt --sha256 "$TARGET" \
  --project demo --owner A --out .lab/trial
```

每步成功再继续。输出中 `count` 为目标条目总数，`upsert` 为新增与变更合计，`remove` 为移除数。最后一步创建全新的[隔离试验库](dossier-restore.md)，可用该文档的只读示例重开。重建导出时保留原确认状态，恢复试验库时人工确认降为自述，保留原证据文本，不恢复可用凭证和成员授权。

Python 可调用 `dossier_delta.create(base, target, out, **pins)` 和 `dossier_delta.rebuild(base, delta, out, **pins)`。两者都要求 `pins` 提供 `base_sha256`、`target_sha256`、`project`、`owner`。

## 校验范围

- 增量目录只含规范编码的 `delta.json`，格式为 `recall-dossier-delta/1`。除归属、格式和两枚指纹外，只有按编号排序的 `upsert` 与 `remove`。前者保存目标中的新记录或变更后记录，后者仅保存消失的编号。空增量也绑定两枚指纹。归档、撤下项目元数据等都会导致条目消失，不能据此认定原笔记已删除。基线仍含旧正文。
- 生成时按恢复规则完整验证两份导出。共同编号的记录若改变，修订号须严格增加，更新时间不得倒退，创建时间和来源客户端须保持不变。v1 没有全局快照序号或移除历史，无法仅凭两份快照判定纯增删的时间方向，也无法识别一整套被重放的旧可信指纹。跨多次增量时请另行保管最新可信目标指纹，下一次用它作为基线。
- 重建时验证基线，重新推导最小增量并逐字节比较，再按 v1 顺序生成文件并核对外部目标指纹。任何多余字段、重复操作、修改后的正文或额外文件都会使验证失败。增量上限 80 MiB，完整导出沿用恢复模块的大小和字段限制。
- 使用本人私有目录和文件，禁止符号链接、文件硬链接及路径中的 `..`。输出父目录须已存在且位于库和档案之外。不要在执行期间移动目录或编辑输入。资料为明文，按私人备份保护。
- 写入同一父目录下随机的 0700 暂存目录，读回核对后独占重命名。macOS 使用 renameatx_np，Linux 需要 renameat2 及文件系统支持。已存在的目标（含空目录）不会被替换，并发发布只有一个成功。写入异常和正常中断会清理本次暂存目录。强杀或断电可能残留 `.dossier-*`，请隔离检查，勿当作已完成的导出。
