"""Read-only disk preflight for a local recovery destination."""
import shutil


def disk_status(directory, *, required_bytes=0, reserve_bytes=2 * 1024**3, reserve_percent=10):
    if (any(type(n) is not int or n < 0 for n in (required_bytes, reserve_bytes, reserve_percent))
            or reserve_percent > 100):
        raise ValueError("磁盘预警参数无效")
    total, _, free = shutil.disk_usage(directory)
    reserve = max(reserve_bytes, total * reserve_percent // 100)
    remaining = free - required_bytes
    return dict(free=free, reserve=reserve, remaining=remaining,
                status="insufficient" if remaining < 0 else "warning" if remaining < reserve else "ok")


def warn_low(directory):
    import logging
    if disk_status(directory)["status"] != "ok":
        logging.getLogger(__name__).warning("迁移目标可用空间低于预警阈值")


class DiskWatch:
    """One instance per store. Call poll from an existing maintenance tick."""
    def __init__(self, store, interval=300):
        import threading
        if type(interval) is not int or interval < 1:
            raise ValueError("无效预警间隔")
        self.directory = store.root
        self.interval = interval
        self.next_check = 0
        self.state = None
        self.lock = threading.Lock()

    def poll(self):
        import logging
        import time
        with self.lock:
            now = time.monotonic()
            if now >= self.next_check:
                current = disk_status(self.directory)["status"]
                if current != self.state and current != "ok":
                    logging.getLogger(__name__).warning("存储可用空间低于预警阈值")
                self.state = current
                self.next_check = now + self.interval
            return self.state
