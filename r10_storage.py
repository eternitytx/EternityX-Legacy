"""Trusted whole-installation maintenance. No actor, route, scheduler or active switch."""
import os
from pathlib import Path
import stat
import tempfile

import snapshots
import storage_capacity
import r10_storage_chain as chain
from r10_storage_chain import destination, folder, require


def _source(store):
    root = folder(store.root)
    main = (root / "recall.sqlite").lstat()
    require(stat.S_ISREG(main.st_mode) and main.st_nlink == 1)
    return root, [str(root), main.st_dev, main.st_ino]


def _export(store, path):
    info = snapshots.export_json(store, path)
    require(path.stat().st_size <= chain.LIMIT)
    data = chain.read(path)
    require(chain.digest(data) == info["sha256"])
    return data, sum(info.get("excluded_learning", {}).values())


def backup(store, repo, *, scratch, key, pin=None, keep=3, volume=None):
    """Append to a private local directory or an explicitly mounted POSIX volume."""
    root, identity = _source(store)
    scratch = folder(scratch)
    repo = destination(repo)
    require(type(keep) is int and 2 <= keep <= 32 and type(key) is bytes and len(key) == 32)
    require(not repo.is_relative_to(root) and not root.is_relative_to(repo)
            and not scratch.is_relative_to(root) and not scratch.is_relative_to(repo))
    chain.check_volume(repo, volume)
    if volume is not None:
        require(not scratch.is_relative_to(volume))
    if pin is None:
        require(not os.path.lexists(repo))
    else:
        folder(repo)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        data, excluded = _export(store, Path(tmp) / "new")
    require(_source(store) == (root, identity))
    chain.check_volume(repo, volume)
    created = None
    if pin is None:
        require(storage_capacity.disk_status(repo.parent, required_bytes=len(data))["status"] != "insufficient")
        repo.mkdir(mode=0o700)
        created = repo.lstat()
    try:
        with chain.locked(repo, key) as cipher:
            chain.check_volume(repo, volume)
            result = chain.append(repo, cipher, pin, identity, data, keep, excluded)
            chain.check_volume(repo, volume)
            return result
    except Exception:
        # Allow retry after a failed first write. Never remove a populated repository.
        if created is not None:
            try:
                chain.check_volume(repo, volume)
                if os.path.samestat(created, repo.lstat()):
                    repo.rmdir()
            except (OSError, ValueError):
                pass
        raise
