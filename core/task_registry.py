from collections.abc import Callable
import threading
from typing import Any, Optional, TypeVar

from PyQt6.QtCore import QObject, QThread, QThreadPool, QTimer, pyqtSignal


class TaskRegistry(QObject):
    """主线程登记执行器，保留引用直到原生线程和线程池确实退出。"""

    idle = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.closing = False
        self._threads: dict[QThread, Callable[[], None]] = {}
        self._pools: dict[QThreadPool, set[Callable[[], None]]] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._reap)

    def add_thread(self, thread: QThread, cancel: Callable[[], None]) -> bool:
        if self.closing:
            cancel()
            return False
        self._threads[thread] = cancel
        self._timer.start()
        return True

    def add_pool(self, pool: QThreadPool, cancel: Callable[[], None]) -> bool:
        if self.closing:
            cancel()
            return False
        self._pools.setdefault(pool, set()).add(cancel)
        self._timer.start()
        return True

    def has_active(self) -> bool:
        self._reap()
        return bool(self._threads or self._pools)

    def begin_shutdown(self) -> None:
        if self.closing:
            return
        self.closing = True
        for cancel in list(self._threads.values()):
            cancel()
        for callbacks in list(self._pools.values()):
            for cancel in list(callbacks):
                cancel()
        self._reap()

    def _reap(self) -> None:
        had_tasks = bool(self._threads or self._pools)
        for thread in list(self._threads):
            if thread.wait(0):
                del self._threads[thread]
        for pool in list(self._pools):
            if pool.waitForDone(0):
                del self._pools[pool]
        if not self._threads and not self._pools:
            self._timer.stop()
            if had_tasks:
                self.idle.emit()


registry = TaskRegistry()


class ManagedThread(QThread):
    def start(self, priority=QThread.Priority.InheritPriority):
        if registry.add_thread(self, self.cancel):
            super().start(priority)

    def cancel(self):
        self.requestInterruption()


class AsyncCallbackResolver(ManagedThread):
    """常驻后台探针线程：在工作线程执行探针，结果在主线程扇出给所有等待中的回调。

    线程由宿主对象持有（不随调用结束回收），因此不存在“运行中被析构”的致命错误；
    调用方只需传回调，无需持有线程引用。
    """

    resolved = pyqtSignal(object)

    def __init__(self, probe: Callable[[], Any]):
        super().__init__()
        self._probe = probe
        self._waiters: list[Callable[[Any], None]] = []
        self._waiters_lock = threading.Lock()
        self.finished.connect(self._restart_pending)
        self.resolved.connect(self._fan_out)

    def _restart_pending(self):
        with self._waiters_lock:
            if registry.closing:
                self._waiters.clear()
                return
            pending = bool(self._waiters)
        if pending and not self.isRunning():
            self.start()

    def add_callback(self, callback: Callable[[Any], None]):
        with self._waiters_lock:
            self._waiters.append(callback)

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            result = self._probe()
        except Exception:
            result = None
        if not self.isInterruptionRequested():
            self.resolved.emit(result)

    def _fan_out(self, result):
        with self._waiters_lock:
            waiters, self._waiters = self._waiters, []
        if registry.closing:
            return
        for callback in waiters:
            try:
                callback(result)
            except Exception:
                pass


_ResolverT = TypeVar("_ResolverT", bound=AsyncCallbackResolver)


def launch_async_resolver(
    owner: Any,
    lock: Any,
    attr_name: str,
    factory: Callable[[], _ResolverT],
    callback: Callable[[Any], None],
) -> Optional[_ResolverT]:
    """延迟创建并启动常驻异步解析器，将回调加入扇出队列；关闭阶段返回 None。"""
    if registry.closing:
        return None
    with lock:
        resolver = getattr(owner, attr_name, None)
        if resolver is None:
            resolver = factory()
            setattr(owner, attr_name, resolver)

    resolver.add_callback(callback)
    if not resolver.isRunning():
        resolver.start()
    return resolver
