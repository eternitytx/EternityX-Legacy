"""One Astra decision per reserved retrieval trial. No private text or holdout goes on the wire.

The daily worker owns the permission and source snapshot. Reserve in its write
transaction, call decide outside the transaction, then settle even a stale reply.
Only the local validator can enable a selected trial.
"""
from dataclasses import dataclass
import json
import time

import agent_models
import agent_policy
from agent_config import ASTRA_MODEL, ASTRA_URL
from assist import Assistant


WEIGHTS = {"w75": .75, "w90": .9, "w100": 1., "w110": 1.1, "w125": 1.25}
ROUTES = ("standard", "compact", "anchor")
_METRICS = {"n", "before", "after", "regressions", "saved_before", "saved_after", "unsafe"}
_COUNTS = {"reads", "returned", "new", "prior_absent", "prior_returned", "alias",
           "flash", "astra", "added", "timeout"}
_FOCUS = ("observe", "scope", "revision", "alias", "rewrite", "latency", "coverage", "skip")
_SYSTEM = (
    "你负责 Recall 每日检索优化。在 training 中选一项单变量改动交本地独立验证，或选 keep 保留现状。"
    "current.weight 是本地向量相对关键词的排序权重，w 后数字除以 100 为新权重。"
    "current.flash 是补查路径。standard 在空或弱匹配时调用 Flash。compact 先用精简短语本地查找，"
    "anchor 先按实体锚点本地查找，两者都只在证据充足时省去 Flash。"
    "每项 n 是训练样本数，before 和 after 是改动前后首条正确数，saved_before 和 saved_after 是"
    "无需 Flash 即正确的数量。先提高首条正确率，正确率相同时优先减少调用。比较比例与改善幅度，"
    "考虑样本量，regressions 退步或 unsafe 风险均不接受。"
    "feedback 仅辅助选择方向，focus 是复盘方向。returned 和 added 仅表示返回及补查增加，"
    "new 是新增信息，prior_absent 和 prior_returned 表示随后修订的旧版是否曾返回，均不能判定正误。"
    "没有充分依据时选 keep。只返回字段 choice。"
)


def _count(v):
    return type(v) is int and 0 <= v <= 1_000_000


def message(current, training, feedback):
    """Fail closed on unknown keys as well as values, including any extra evaluation data."""
    if (type(current) is not dict or current.keys() != {"weight", "flash"}
            or type(current["weight"]) not in (int, float) or current["weight"] not in WEIGHTS.values()
            or type(current["flash"]) is not str or current["flash"] not in ROUTES):
        raise ValueError("检索策略无效")
    if (type(feedback) is not dict or not feedback.keys() <= _COUNTS | {"focus"}
            or any(not _count(v) for k, v in feedback.items() if k != "focus")
            or feedback.get("focus", "skip") not in _FOCUS):
        raise ValueError("复盘统计无效")
    allowed = {k for k, v in WEIGHTS.items() if v != current["weight"]} | (set(ROUTES) - {current["flash"]})
    if type(training) is not dict or not training or not training.keys() <= allowed:
        raise ValueError("需要可选的单项策略")
    for row in training.values():
        if (type(row) is not dict or row.keys() != _METRICS or not all(map(_count, row.values()))
                or not row["n"] or max(row.values()) > row["n"] or row["unsafe"] or row["regressions"]
                or row["after"] < row["before"]
                or row["after"] == row["before"] and row["saved_after"] <= row["saved_before"]):
            raise ValueError("训练对照不足以进入独立验证")
    choices = ["keep", *sorted(training)]
    schema = dict(type="object", properties=dict(choice=dict(type="string", enum=choices)),
                  required=["choice"], additionalProperties=False)
    data = dict(current=current, training=training, feedback=feedback)
    return dict(system=_SYSTEM, text=json.dumps(data, sort_keys=True, allow_nan=False),
                brain_schema=schema, retrieval_optimization=True)


@dataclass(frozen=True)
class Request:
    who: tuple
    job: str
    model: Assistant
    payload: dict
    choices: tuple


@dataclass(frozen=True)
class Decision:
    job: str
    state: str
    choice: str
    usage: dict
    elapsed: int
    actual: str | None
    reason: str | None


def reserve(db, queue, who, job, current, training, feedback):
    """The caller has verified the opt-in, bindings and generation in this same transaction."""
    payload = message(current, training, feedback)
    model = queue.providers_for(who).get("astra")
    if queue.stop.is_set() or not model or (model.url, model.model) != (ASTRA_URL, ASTRA_MODEL) or not model.key_path:
        raise PermissionError("指定的 Astra 不可用")
    import model_roles,agent_tools
    try:
        model = model_roles.selected(db,who,queue,"astra")
    except agent_tools.Obsolete:
        raise PermissionError("当前 SOTA 模型不可用") from None
    agent_policy.admit(db, who, job, "astra", model.model, payload,destination=model)
    return Request(who, job, model, payload, tuple(payload["brain_schema"]["properties"]["choice"]["enum"]))


def decide(request):
    start = time.monotonic()
    state, choice, usage, actual, reason = "error", "keep", {}, None, "model"
    try:
        reply = agent_models.role_complete("astra", request.model, request.payload)
        usage = reply.usage
        if reply.actual not in agent_models.versions(request.model.model):
            raise agent_models.CallError("mismatch", usage=usage)
        actual = reply.actual
        item = reply.item
        if (type(item) is not dict or item.keys() != {"choice"} or type(item["choice"]) is not str
                or item["choice"] not in request.choices):
            state, reason = "invalid", "invalid"
        else:
            state, choice, reason = "ok", item["choice"], None
    except agent_models.CallError as exc:
        usage = exc.usage
        actual = exc.actual if exc.actual in agent_models.versions(request.model.model) else None
        if exc.code in ("auth", "rate", "timeout", "unavailable", "invalid", "mismatch"):
            reason = exc.code
        if reason in ("invalid", "mismatch"):
            state = "invalid"
    except Exception:
        # Never copy vendor diagnostics or response text into the audit trail.
        pass
    elapsed = round((time.monotonic() - start) * 1000)
    return Decision(request.job, state, choice, usage, elapsed, actual, reason)


def finish(db, request, reply, *, current):
    """Settle exactly once, even when a pause, revision, or manual rollback supersedes the trial."""
    if request.job != reply.job or not db.execute(
            """SELECT 1 FROM agent_ledger WHERE project=? AND owner=? AND job=?
               AND provider='astra' AND status='running'""", (*request.who, request.job)).fetchone():
        return "stale", "keep"
    agent_policy.finish(db, request.who, request.job, "astra", reply.state, reply.usage,
                        reply.elapsed, reply.actual, reply.reason)
    if current is not True:
        return "stale", "keep"
    return reply.state, reply.choice
