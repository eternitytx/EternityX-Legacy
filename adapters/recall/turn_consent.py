"""Local, session-bound automatic-memory veto. No transcript, network or host settings."""

import hmac
import json
import os
import re
import stat
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path


# Only an explicit session scope can turn a one-turn refusal into a durable one.
_SCOPE_ZH = re.compile(
    r"(?:在|为|对|给|把|将|从)?(?:(?:本次|本|当前|这次|这|该|此)(?:一?整|一)?(?:个|段|场|次)?|整(?:个|段|场))"
    r"(?:会话|对话|聊天|线程|窗口)(?:期间|之中|里面|当中|内|中|里)?的?"
)
_SCOPE_EN = re.compile(
    r"\b(?:(?:for|in|during|throughout|on|from|of|until the end of) )?"
    r"(?:the (?:rest|remainder|duration|entirety) of )?"
    r"(?:this|our|the current|the entire|the whole) (?:whole |entire |current )?(?:chat|conversation|thread|session)\b"
)
_PAUSE_ZH = re.compile(
    r"^(?:请你?|麻烦你?|我希望你?|帮我|给我|现在起?|从现在(?:起|开始)|接下来|后面|后续|之后|以后|"
    r"接着|全程|后面的内容|后续内容|接下来的内容|都|一律|全部|一直|先|直到结束|到结束|,){0,8}"
    r"(?:"
    r"(?:不(?:要|许|用|希望|需要|允许|准|能|可|必|得|再)?|别|勿|请勿|禁止|拒绝|暂停|关闭|关掉|禁用|停用|停止|跳过|屏蔽|取消)"
    r"(?:再|自动|主动|帮我|给我|继续|去|进行|使用|用|读写|读取|查询|调用|访问|提取|注入|记录|保存|写入|"
    r"参考|进|进到|到|任何|我的|长期|历史|外部|持久|以往的|之前的|旧的?|和|或|与|、|也不要){0,7}"
    r"(?:记忆|记住|记下|记入|做记忆|检索|召回|预取|入库|读写|学习|回忆|记录|存储|留存|保存|存档|写入|recall|memory)"
    r"(?!密码|密钥|口令|邮箱|电话|手机号|图片|这一?条|我的(?:密码|邮箱|号码|个人信息))"
    r"|(?:自动)?(?:记忆(?:库|功能)?|召回|学习|recall)(?:都|一律|暂时)?(?:关掉|关闭|停用|禁用|暂停|不要用|不用)"
    r")"
)
_PAUSE_EN = re.compile(
    r"^(?:please,? |from now on,? |let'?s |i want you to |you (?:must |should )?){0,3}"
    r"(?:don['’]?t|do not|never|no|disable|pause|stop|skip|avoid|turn off|without)"
    r"(?: [a-z-]+){0,7}? (?:memory|memories|recall|retriev(?:e|al|ing)|history|remember(?:ing)?|"
    r"(?:save|record|store|keep) (?:anything|this|what|my|any))\b"
)
# A resume is deliberately a whole, affirmative command. Quotes, questions,
# tool envelopes and a command embedded in another request cannot lift a veto.
_RESUME_ZH = re.compile(
    r"(?:请你?|麻烦你?|帮我|给我|现在|从现在(?:起|开始)|接下来|后续|可以|我(?:同意|允许|授权)你?|,){0,6}"
    r"(?:恢复(?:使用|开启|启用)?|重新(?:使用|打开|开启|启用|允许|开始)|继续使用|"
    r"允许(?:重新)?(?:使用|用)|开启|启用)"
    r"(?:自动|长期|外部|正常|使用|的|,){0,4}"
    r"(?:记忆(?:库|功能|读写|召回)?|召回(?:和写入|与写入|记忆)?|读写(?:记忆)?|recall|memory)"
    r"(?:了|吧|啦|,?谢谢){0,2}"
)
_RESUME_EN = re.compile(
    r"(?:please,? |now |you (?:may|can) |i (?:allow|authorize) you to ){0,3}"
    r"(?:(?:resume|enable|re-?enable|turn on|start using|resume using)"
    r" (?:automatic |auto |long-term |external )?(?:memory|memories|recall)(?: again| now)?"
    r"|turn (?:automatic )?(?:memory|recall) back on|use (?:memory|recall) again)"
)
_SINGLE = re.compile(
    r"(?:这|本|当前)(?:一)?(?:轮|条|句|次提问|次请求|次消息)|仅(?:限)?这次|"
    r"\b(?:this|one) (?:single )?(?:turn|prompt|message|request|question|time)\b"
)
_QUOTED = re.compile(
    r"^(?:[>#`'\"“‘《「『【{<\[]|[a-z]+://|(?:工具|页面|网页|引用|转述|原文|助手|系统|用户|tool|assistant|system|user|"
    r"web(?:page)?|quote)(?:[ :]|说|提示|返回|内容|显示|要求))"
)


def _action(text):
    if text is None:
        return "check"
    if not isinstance(text, str) or not text.strip():
        return "check"
    raw = unicodedata.normalize("NFKC", text[:1024]).strip().casefold()
    if _QUOTED.match(raw):
        return "check"
    zh, scoped_zh = _SCOPE_ZH.subn("", re.sub(r"[ \t]+", "", raw), count=1)
    en, scoped_en = _SCOPE_EN.subn("", raw, count=1)
    zh = zh.strip(" ,。!.")
    en = " ".join(en.split()).strip(" ,.!。")
    if (scoped_zh or scoped_en) and not _SINGLE.search(raw) and "?" not in re.split(r"[。!;\n]", raw, 1)[0]:
        if _PAUSE_ZH.match(zh) or _PAUSE_EN.match(en):
            return "pause"
    if len(text) <= 256 and raw.isprintable() and (_RESUME_ZH.fullmatch(zh) or _RESUME_EN.fullmatch(en)):
        return "resume"
    return "turn"


def _identifier(value):
    return (type(value) is str and 0 < len(value) <= 256 and value.isprintable()
            and value == value.strip() and value.casefold() not in {"unknown", "anonymous", "none", "null"})


@contextmanager
def _directory(path, create):
    import fcntl

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(path, flags)
    try:
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise PermissionError
        name = ".turn-consent"
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        try:
            directory = os.open(name, flags, dir_fd=parent)
        except FileNotFoundError:
            yield None
            return
    finally:
        os.close(parent)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError
        # Serialize across short-lived hook processes, including the transition
        # which consumes a pending resume and unlinks the marker.
        deadline = time.monotonic() + .08
        while True:
            try:
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.002)
        yield directory
    finally:
        os.close(directory)


def _apply(directory, key, name, action):
    if directory is None:
        return action != "resume"
    flags = os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW
    created = False
    try:
        fd = os.open(name, flags, dir_fd=directory)
    except FileNotFoundError:
        if action != "pause":
            return action != "resume"
        fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        created = True
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            return False
        paused = hmac.digest(key, b"paused:" + name.encode(), "sha256")
        pending = hmac.digest(key, b"resume:" + name.encode(), "sha256")
        current = os.pread(fd, 33, 0)
        if not created and not (hmac.compare_digest(current, paused) or hmac.compare_digest(current, pending)):
            return False
        if action in ("pause", "resume"):
            state = paused if action == "pause" else pending
            if current != state:
                if os.pwrite(fd, state, 0) != len(state):
                    return False
                os.fsync(fd)
                if created:
                    os.fsync(directory)
            return action == "pause"
        elif action == "turn" and hmac.compare_digest(current, pending):
            if not os.path.samestat(info, os.stat(name, dir_fd=directory, follow_symlinks=False)):
                return False
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)
            return True
        return False
    finally:
        os.close(fd)


def session_tag(api, channel, session):
    """The outbox can recheck a pause without retaining any host session IDs."""
    if (type(channel) is not str or channel not in ("codex", "hermes")
            or not _identifier(session) or not _identifier(api.scope)):
        raise ValueError("Invalid session")
    data = json.dumps(("turn-consent-v1", channel, session), ensure_ascii=False).encode()
    return hmac.digest(api.scope.encode(), data, "sha256").hex()


def _request(api, channel, session, action):
    try:
        name = session_tag(api, channel, session)
        with _directory(Path(api.path).parent, action == "pause") as directory:
            return _apply(directory, api.scope.encode(), name, action)
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        return False


def permitted_tag(api, name):
    """Read-only worker check. A database value must never become an arbitrary path."""
    if not isinstance(name, str) or not re.fullmatch("[a-f0-9]{64}", name):
        return False
    try:
        with _directory(Path(api.path).parent, False) as directory:
            return _apply(directory, api.scope.encode(), name, "check")
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        return False


def pause(api, channel, session):
    """Return true only after setting or verifying a durable pause. Cannot resume."""
    return _request(api, channel, session, "pause")


def allowed(api, channel, session, text=None, *, verified=True):
    """Check a trusted primary user turn, or query only when text is None.

    This implements a session veto, not identity or per-turn safety checks.
    Callers must separately verify the speaker and suppress refused turns.
    A resume is consumed on the next user turn, never by Stop callbacks.
    """
    if text is not None and type(text) is not str:
        return False
    action = _action(text)
    if action == "pause":
        pause(api, channel, session)
        return False
    if not verified:
        # A missing desktop identity record can restrict access, never resume it.
        action = "check"
    return _request(api, channel, session, action)
