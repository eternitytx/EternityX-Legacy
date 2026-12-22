"""One invocation per approved local backup run. No scheduler, network, or pruning."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile

import r10_storage as storage
import r10_storage_chain as chain
from r10_storage_chain import require


def _identity(path):
    info = path.stat()
    return [str(path), info.st_dev, info.st_ino]


def _apart(a, b):
    require(not (a.is_relative_to(b) or b.is_relative_to(a)))


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _exclusive(control):
    fd = os.open(control, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(os.fstat(fd), control.lstat()))
        yield
    finally:
        os.close(fd)


class Backup:
    """Local private control directory, separate from both the store and the target."""

    def __init__(self, store, *, control, repo, scratch, volume=None):
        self.store = store
        self.control = chain.folder(control)
        self.scratch = chain.folder(scratch)
        self.repo = chain.destination(repo)
        self.volume = Path(volume) if volume is not None else None
        self.head = self.control / "head.json"
        self.binding = self._locations()

    def _locations(self):
        root, source = storage._source(self.store)
        paths = [root, self.control, self.scratch, self.repo]
        for i, path in enumerate(paths):
            for other in paths[:i]:
                _apart(path, other)
        chain.destination(self.repo)
        chain.check_volume(self.repo, self.volume)
        if self.volume is not None:
            _apart(self.control, self.volume)
            _apart(self.scratch, self.volume)
            _apart(root, self.volume)
        return dict(source=source, control=_identity(chain.folder(self.control)),
                    parent=_identity(self.repo.parent), name=self.repo.name,
                    volume=_identity(self.volume) if self.volume else None,
                    scratch=_identity(chain.folder(self.scratch)))

    def _state(self):
        require(self.binding == self._locations())
        require(set(self.control.iterdir()) == {self.head})
        data = json.loads(chain.read(self.head))
        require(data["format"] == "recall-local-head/1" and data["binding"] == self.binding
                and data["directory"] == _identity(chain.folder(self.repo))
                and type(data["run"]) is int and data["run"] >= 1
                and type(data["sequence"]) is int and data["sequence"] >= 1)
        return data

    def _publish(self, prior, new):
        _sync(self.repo)
        if prior is None:
            _sync(self.repo.parent)
        require(self._locations() == self.binding)
        if prior is None:
            require(not any(self.control.iterdir()))
        else:
            require(self._state() == prior)
        with tempfile.TemporaryDirectory(dir=self.control) as temp:
            path = Path(temp) / "head"
            chain.create(path, chain.encode(new))
            if prior is None:
                os.link(path, self.head)
            else:
                os.replace(path, self.head)
        _sync(self.control)
        require(self._state() == new)

    def run_once(self, *, key, run, keep=3, initialize=False):
        """A repeated run number verifies the saved result without appending again."""
        require(type(initialize) is bool and type(run) is int and 0 < run < 2**63
                and type(keep) is int and 2 <= keep <= 32)
        with _exclusive(self.control):
            require(self.binding == self._locations())
            prior = None
            if initialize and not any(self.control.iterdir()):
                require(not os.path.lexists(self.repo))
            else:
                prior = self._state()
                require(prior["run"] <= run and prior["keep"] == keep)
                require(not initialize or prior["run"] == run and prior["sequence"] == 1)
                if prior["run"] == run:
                    report = self._verify(key, prior)
                    return dict(report, appended=False)
            result = storage.backup(self.store, self.repo, scratch=self.scratch, key=key,
                                    pin=prior["pin"] if prior else None, keep=keep, volume=self.volume)
            seq = result["sequence"]
            require(seq == (prior["sequence"] + 1 if prior else 1))
            record = dict(format="recall-local-head/1", binding=self.binding,
                          directory=_identity(chain.folder(self.repo)), run=run,
                          keep=keep, sequence=seq, pin=result["pin"])
            self._publish(prior, record)
            return dict(verified=True, sequence=seq, keep=keep, prunable=result["prunable"],
                        full=result["full"], excluded=result["excluded"], appended=True)

    def _verify(self, key, state, visit=None):
        with chain.locked(self.repo, key) as cipher:
            seq, head, _, extra = chain.load(self.repo, cipher, state["pin"], _inspect_point=visit)
            require(head["source"] == self.binding["source"] and head["keep"] == state["keep"]
                    and seq == state["sequence"] and self._state() == state)
            return dict(verified=True, sequence=seq, keep=head["keep"], prunable=len(extra),
                        full=(seq-1) % head["keep"] == 0, excluded=head["excluded"])

    def manifest(self, *, key):
        """Check all files present, including points eligible for manual pruning."""
        with _exclusive(self.control):
            return self._manifest(key)

    def _manifest(self, key, inspect=None):
        points = []

        def visit(seq, rows, prunable):
            item = dict(sequence=seq, prunable=prunable)
            if inspect is not None:
                item.update(inspect(rows))
            points.append(item)

        result = self._verify(key, self._state(), visit)
        return dict(result, points=points, coverage="selected_chain_only")
