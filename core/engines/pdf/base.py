from abc import abstractmethod
import threading
from PyQt6.QtCore import QObject, pyqtSignal

class BasePdfCompressor(QObject):
    """PDF 压缩引擎抽象基类"""
    
    # 定义标准信号
    progress = pyqtSignal(int, int, str)  # 当前索引(1-based), 总数, 当前文件名
    log = pyqtSignal(str)                 # 日志消息
    finished = pyqtSignal(int, int)       # 成功数量, 失败数量
    
    def __init__(self):
        super().__init__()
        self._is_running = False
        self._process_lock = threading.Lock()
        self._active_processes = set()

    @abstractmethod
    def compress(self, files: list, quality: str, **kwargs):
        """
        执行压缩任务
        :param files: PDF 文件路径列表
        :param quality: 压缩质量设置
        :param kwargs: 其他引擎特定参数
        """
        pass

    def stop(self):
        """停止任务"""
        with self._process_lock:
            self._is_running = False
        self._terminate_process()

    def _register_process(self, process) -> bool:
        """线程安全地登记活跃子进程；若任务已停止则立即终止该子进程并返回 False。"""
        with self._process_lock:
            if not self._is_running:
                should_kill = True
            else:
                self._active_processes.add(process)
                should_kill = False
        if should_kill:
            self._kill_process(process)
            return False
        return True

    def _unregister_process(self, process) -> None:
        """线程安全地注销已结束的子进程。"""
        with self._process_lock:
            self._active_processes.discard(process)

    @staticmethod
    def _kill_process(process) -> None:
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    def _terminate_process(self):
        with self._process_lock:
            processes = list(self._active_processes)
        for process in processes:
            self._kill_process(process)
