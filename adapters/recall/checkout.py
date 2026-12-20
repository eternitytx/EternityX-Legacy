"""Bounded Git metadata reads shared by the desktop hook and native provider."""

import os
import stat
import threading
from pathlib import Path


def _git_line(path):
    """Only tiny, local, single-line Git control files. Never follow HEAD links."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or not 0 < info.st_size <= 4096):
            raise ValueError()
        data = os.read(fd, 4097)
        value = data.decode("utf-8").removesuffix("\n")
        if len(data) != info.st_size or not value or not value.isprintable():
            raise ValueError()
        return value
    finally:
        os.close(fd)


def _git_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError()


def _head(client, cwd):
    """Never climb above an authorized root or run project code or Git hooks."""
    from .learning import safe_branch

    directory = Path(cwd)
    roots = [Path(p) for p in client.cwds or [client.cwd]]
    root = max((p for p in roots if directory.is_relative_to(p)), key=lambda p: len(p.parts))
    while True:
        marker = directory / ".git"
        try:
            info = marker.lstat()
            break
        except FileNotFoundError:
            if directory == root:
                return ""
            directory = directory.parent
    _git_directory(directory)
    common = admin = marker
    if stat.S_ISREG(info.st_mode):
        # Only a reciprocal linked worktree. A generic gitdir file can point
        # anywhere on disk and does not establish ownership of another tree.
        line = _git_line(marker)
        if not line.startswith("gitdir: "):
            return None
        admin = Path(line[8:])
        common = admin.parent.parent
        if (not admin.is_absolute() or admin.parent.name != "worktrees" or common.name != ".git"
                or admin != admin.resolve(strict=True)):
            return None
        for path in (admin.parent, admin):
            _git_directory(path)
        if _git_line(admin / "gitdir") != str(marker) or _git_line(admin / "commondir") != "../..":
            return None
    for path in (common, common / "objects", common / "refs"):
        _git_directory(path)
    line = _git_line(admin / "HEAD")
    if not line.startswith("ref: refs/heads/"):
        return None
    value = line.removeprefix("ref: refs/heads/")
    return value if safe_branch(value) and client.token not in value else None


def read(client, cwd, reader=_head):
    """A slow checkout must not hold up the host. Never reuse a previous result."""
    result = []

    def inspect():
        try:
            result.append(reader(client, cwd))
        except (ImportError, ValueError, OSError, RuntimeError):
            pass

    try:
        worker = threading.Thread(target=inspect, daemon=True)
        worker.start()
        worker.join(.025)
    except RuntimeError:
        return None
    return result[0] if result else None


def _approved_head(client, cwd):
    directory = Path(cwd)
    home = Path.home()
    if not isinstance(client.cwds, list) or not client.cwds or len(client.cwds) > 64:
        raise ValueError()
    for raw in client.cwds:
        if not isinstance(raw, str):
            raise ValueError()
        root = Path(raw)
        if (not root.is_absolute() or str(root) != raw or home.is_relative_to(root)
                or root == Path(root.anchor) or ".." in root.parts):
            raise ValueError()
        if directory.is_relative_to(root):
            if root.resolve(strict=True) != root:
                raise ValueError()
            _git_directory(root)
    return _head(client, cwd)


def local(client, cwd):
    """Only the provider supplies os.getcwd(). Never use host or model path fields."""
    return read(client, cwd, _approved_head)
