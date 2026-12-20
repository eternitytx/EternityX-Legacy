"""Descriptor-relative storage for Recall's private, disposable projections."""

import runtime_config
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import uuid


DIR = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
PAGE = re.compile(r"(?:[a-f0-9]{32}|index)\.md")


def require(ok):
    if not ok:
        raise OSError("archive_unavailable")


def identity(info):
    return f"{info.st_dev}:{info.st_ino}"


@contextmanager
def root(path):
    home = runtime_config.profile()
    require(path == home / "Recall" / "archives" and path.is_absolute()
            and ".." not in path.parts and not any(
                re.search(r"icloud|mobile documents|cloudstorage|dropbox|onedrive|google drive|syncthing|synologydrive",
                          part, re.I) for part in home.parts))
    with ExitStack() as stack:
        fd = os.open("/", DIR)
        stack.callback(os.close, fd)
        for i, part in enumerate(path.parts[1:], 1):
            if i >= len(home.parts):
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(part, DIR, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if i == len(home.parts) - 1:
                require(info.st_uid == os.geteuid() and not info.st_mode & 0o022)
                device = info.st_dev
            if i >= len(home.parts):
                require(info.st_dev == device and info.st_uid == os.geteuid()
                        and not info.st_mode & 0o022)
        require(stat.S_IMODE(info.st_mode) == 0o700)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd


@contextmanager
def directory(parent, name, expected):
    require(re.fullmatch("[0-9a-f]{32}", name))
    if not expected:
        os.mkdir(name, 0o700, dir_fd=parent)
    fd = os.open(name, DIR, dir_fd=parent)
    try:
        info = os.fstat(fd)
        require(info.st_dev == os.fstat(parent).st_dev and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o700
                and (not expected or identity(info) == expected))
        yield fd
    finally:
        os.close(fd)


def _stat(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600)
    return info


def _check(fd, name, info, inode, digest):
    require(info and info.st_nlink == 1 and inode == identity(info))
    # Never read a foreign file, even if it was swapped after lstat.
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
        current = os.fstat(f.fileno())
        require(current == info and hashlib.file_digest(f, "sha256").hexdigest() == digest)
    after = _stat(fd, name)
    require(after and identity(after) == inode and after.st_nlink == 1
            and after.st_ctime_ns == info.st_ctime_ns)


class Pages:
    """Durable ownership journal. Record the staging inode before it can contain text."""

    def __init__(self, db, fd, who):
        self.db, self.fd, self.who = db, fd, who

    def remember(self, name, inode="", digest="", temp="", staged="", target=""):
        with self.db:
            if inode or staged:
                self.db.execute("INSERT OR REPLACE INTO managed_pages VALUES(?,?,?,?,?,?,?,?)",
                                (*self.who, name, inode, digest, temp, staged, target))
            else:
                self.db.execute("DELETE FROM managed_pages WHERE project=? AND owner=? AND name=?",
                                (*self.who, name))

    def inspect(self, name, row):
        require(PAGE.fullmatch(name))
        fd = self.fd
        inode, digest, temp, staged, target = row or ("",) * 5
        if staged:
            require(re.fullmatch(r"\.stage-[a-f0-9]{32}", temp))
            pending = _stat(fd, temp)
            if pending:
                require(identity(pending) == staged)
                if pending.st_nlink == 2:  # interrupted between link and unlink
                    final = _stat(fd, name)
                    require(final and identity(final) == staged)
                else:
                    require(pending.st_nlink == 1)
                os.unlink(temp, dir_fd=fd)
            final = _stat(fd, name)
            if final and identity(final) == staged:
                inode, digest = staged, target
            self.remember(name, inode, digest)
        old = _stat(fd, name)
        if old:
            _check(fd, name, old, inode, digest)
        return old, inode, digest

    def reconcile(self, name, content, inspected, validate):
        fd = self.fd
        old, inode, digest = inspected
        if content is None:
            if old:
                current = _stat(fd, name)
                require(current and identity(current) == inode and current.st_nlink == 1
                        and current.st_ctime_ns == old.st_ctime_ns)
                os.unlink(name, dir_fd=fd)
                os.fsync(fd)
            self.remember(name)
            return
        target = hashlib.sha256(content).hexdigest()
        if old and digest == target:
            return
        temp = ".stage-" + uuid.uuid4().hex
        raw = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(raw, "wb") as f:
            staged = identity(os.fstat(raw))
            try:
                self.remember(name, inode, digest, temp, staged, target)
            except Exception:
                os.unlink(temp, dir_fd=fd)
                raise
            f.write(content)
            f.flush()
            os.fsync(raw)
        _check(fd, temp, _stat(fd, temp), staged, target)
        # A short publication transaction serializes against membership and note
        # changes. Text rendering, staging and file fsync happen outside it.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            validate()
            if old:
                current = _stat(fd, name)
                require(current and current.st_ctime_ns == old.st_ctime_ns
                        and current.st_nlink == 1 and identity(current) == inode)
                os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
            else:
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                os.unlink(temp, dir_fd=fd)
        os.fsync(fd)
        self.remember(name, staged, target)
