"""回归与性能测试：验证 MarkdownInterface 与插件层在主线程零同步探测外部工具与 PDF 引擎。"""

import shutil
import time
from threading import Event, current_thread, main_thread
from types import SimpleNamespace

from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
from PyQt6.QtWidgets import QApplication, QFileDialog
from qfluentwidgets import Theme, setTheme

from core.external_tools.base import ExternalTool
from core.external_tools.manager import ExternalToolManager
from core.features.text.markdown_to_pdf import MarkdownToPdf
from core.plugins import PluginManager
from core.plugins.base import PluginBase
from core.plugins.highlight_plugin import HighlightPlugin
from core.plugins.mathjax_plugin import MathJaxPlugin
from core.plugins.pandoc_plugin import PandocPlugin


class _InstrumentedPandocTool(ExternalTool):
    """记录 _find() 调用线程并支持门控/延迟模拟的 Pandoc 外部工具测试桩。"""

    def __init__(
        self,
        *,
        installed: bool = True,
        disabled: bool = False,
        delay: float = 0.0,
        gate: Event | None = None,
    ):
        self.name = "pandoc"
        self.display_name = "Pandoc"
        self._installed = installed
        self._disabled = disabled
        self._delay = delay
        self._gate = gate
        self.started = Event()
        self.main_thread_find_calls = 0
        self.worker_thread_find_calls = 0
        self.status_info_calls = 0
        self.is_available_calls = 0
        self.get_version_calls = 0
        self.get_executable_path_calls = 0

    @property
    def is_disabled(self) -> bool:
        return self._disabled

    def _find(self) -> dict:
        if current_thread() is main_thread():
            self.main_thread_find_calls += 1
        else:
            self.worker_thread_find_calls += 1
        self.started.set()
        if self._gate is not None:
            self._gate.wait(timeout=3)
        if self._delay > 0:
            time.sleep(self._delay)
        if self._disabled or not self._installed:
            return {"found": False, "path": None, "version": None, "source": None}
        return {
            "found": True,
            "path": "/fake/bin/pandoc",
            "version": "3.1.0",
            "source": "portable",
        }

    def get_status_info(self):
        self.status_info_calls += 1
        info = self._find()
        installed = bool(info["found"])
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "features": self.features,
            "installed": installed,
            "disabled": self.is_disabled,
            "version": info["version"] if installed else None,
            "path": info["path"] if installed else None,
            "source": info["source"] if installed else None,
            "download_url": self.download_url,
            "is_required": self.is_required,
        }

    def is_available(self) -> bool:
        self.is_available_calls += 1
        return super().is_available()

    def get_version(self):
        self.get_version_calls += 1
        return super().get_version()

    def get_executable_path(self):
        self.get_executable_path_calls += 1
        return super().get_executable_path()


def _wait_resolvers(tool: ExternalTool, plugin: PandocPlugin | None = None):
    resolver = getattr(tool, "_resolver", None)
    if resolver is not None:
        assert resolver.wait(3000)
    if plugin is not None:
        pdf_resolver = getattr(plugin, "_pdf_engine_resolver", None)
        if pdf_resolver is not None:
            assert pdf_resolver.wait(3000)


def _cleanup_widget(widget):
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    setTheme(Theme.LIGHT)
    QApplication.processEvents()


def _make_isolated_plugin_manager(*plugins: PluginBase) -> PluginManager:
    """构造不污染全局单例的独立 PluginManager 实例。"""
    pm = object.__new__(PluginManager)
    pm._plugins = {}
    pm._discovered = True
    for plugin in plugins:
        pm.register(plugin)
    return pm


def _patch_pandoc_env(monkeypatch, pandoc_tool: ExternalTool):
    import app.container as container_mod

    tool_manager = ExternalToolManager()
    monkeypatch.setattr(
        tool_manager,
        "get_tool",
        lambda name: pandoc_tool if name == "pandoc" else None,
    )
    fake_app_container = SimpleNamespace(external_tool_manager=tool_manager)
    monkeypatch.setattr(container_mod, "AppContainer", lambda: fake_app_container)
    return tool_manager


def test_plugin_base_single_status_lookup_optimization(monkeypatch):
    """PluginBase._check_external_tool_availability 应通过单次 get_status_info 查询获取状态。"""
    pandoc_tool = _InstrumentedPandocTool(installed=True)
    _patch_pandoc_env(monkeypatch, pandoc_tool)

    plugin = PandocPlugin()
    result = plugin.check_availability()

    assert result["available"] is True
    assert result["version"] == "3.1.0"
    assert result["path"] == "/fake/bin/pandoc"
    assert pandoc_tool.status_info_calls == 1
    assert pandoc_tool.is_available_calls == 0
    assert pandoc_tool.get_version_calls == 0
    assert pandoc_tool.get_executable_path_calls == 0
    assert plugin.is_available_cached() is True
    assert plugin.get_cached_availability()["version"] == "3.1.0"


def test_pandoc_plugin_has_pdf_engine_caches_and_refreshes_on_async_refresh(qtbot, monkeypatch):
    """PandocPlugin.has_pdf_engine 应缓存 PATH 扫描结果，并在异步刷新时更新。"""
    pandoc_tool = _InstrumentedPandocTool(installed=True)
    _patch_pandoc_env(monkeypatch, pandoc_tool)

    which_calls: list[tuple[str, bool]] = []
    available_engines = {"xelatex"}

    def _fake_which(cmd: str):
        which_calls.append((cmd, current_thread() is main_thread()))
        return f"/usr/bin/{cmd}" if cmd in available_engines else None

    monkeypatch.setattr(shutil, "which", _fake_which)

    plugin = PandocPlugin()

    # 1. 首次同步读取触发一次 PATH 扫描并缓存
    assert plugin.has_pdf_engine is True
    assert len(which_calls) == 1
    # 重复读取直接命中缓存，不再扫描 PATH
    assert plugin.has_pdf_engine is True
    assert plugin.has_pdf_engine is True
    assert len(which_calls) == 1

    # 2. 环境变化后，异步刷新 Pandoc 状态会在后台线程更新 PDF 引擎缓存
    available_engines.clear()
    which_calls.clear()
    done = []
    plugin.refresh_availability_async(lambda status: done.append(status))
    _wait_resolvers(pandoc_tool, plugin)
    qtbot.waitUntil(lambda: len(done) == 1)

    assert done[0]["available"] is True
    assert done[0]["has_pdf_engine"] is False
    assert plugin.cached_has_pdf_engine is False
    assert plugin.has_pdf_engine is False
    # 异步刷新期间的 shutil.which 全部发生在工作线程，主线程为 0
    assert all(not on_main for _, on_main in which_calls)
    assert len(which_calls) == 3  # xelatex, pdflatex, wkhtmltopdf


def test_markdown_interface_zero_main_thread_probes_across_lifecycle(qtbot, monkeypatch, tmp_path):
    """MarkdownInterface 初始化、切换格式、导出与工具状态变更均不得在主线程调用 _find 或 shutil.which。"""
    from ui.interfaces.text import markdown_interface as mi

    gate = Event()
    pandoc_tool = _InstrumentedPandocTool(installed=True, gate=gate)
    tool_manager = _patch_pandoc_env(monkeypatch, pandoc_tool)

    main_thread_which_calls: list[str] = []
    worker_thread_which_calls: list[str] = []

    def _tracking_which(cmd: str):
        if current_thread() is main_thread():
            main_thread_which_calls.append(cmd)
        else:
            worker_thread_which_calls.append(cmd)
        return "/usr/bin/xelatex" if cmd == "xelatex" else None

    monkeypatch.setattr(shutil, "which", _tracking_which)

    pandoc_plugin = PandocPlugin()
    pm = _make_isolated_plugin_manager(pandoc_plugin, HighlightPlugin(), MathJaxPlugin())
    container = SimpleNamespace(
        plugin_manager=pm,
        config=None,
        external_tool_manager=tool_manager,
    )

    out_pdf = tmp_path / "out.pdf"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_a, **_kw: (str(out_pdf), "PDF Files (*.pdf)"),
    )
    monkeypatch.setattr(mi, "notify_info", lambda *_a, **_kw: None)
    monkeypatch.setattr(mi, "notify_warning", lambda *_a, **_kw: None)
    monkeypatch.setattr(mi, "notify_error", lambda *_a, **_kw: None)

    page = None
    try:
        page = mi.MarkdownInterface(container=container)
        # 1. 初始化期间主线程零同步探测
        assert pandoc_tool.main_thread_find_calls == 0
        assert main_thread_which_calls == []
        assert "正在检测" in page.engine_status_label.text()

        # 2. 切换格式（触发 update_ui_state）主线程零同步探测
        page.format_combo.setCurrentIndex(1)  # docx
        page.format_combo.setCurrentIndex(0)  # pdf
        page.update_ui_state()
        assert pandoc_tool.main_thread_find_calls == 0
        assert main_thread_which_calls == []

        # 确认事件循环保持响应
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(True))
        qtbot.waitUntil(lambda: bool(ticks))
    finally:
        gate.set()
        _wait_resolvers(pandoc_tool, pandoc_plugin)

    assert page is not None
    try:
        qtbot.waitUntil(lambda: page._capabilities_resolved and page.pdf_converter is pandoc_plugin)
        assert page.docx_converter is pandoc_plugin
        assert page._pdf_has_engine is True
        assert pandoc_tool.main_thread_find_calls == 0
        assert main_thread_which_calls == []
        assert pandoc_tool.worker_thread_find_calls >= 1
        assert len(worker_thread_which_calls) >= 1

        # 3. 解析完成后再次切换格式，仍保持主线程零同步探测
        page.format_combo.setCurrentIndex(1)  # docx
        assert "Pandoc" in page.engine_status_label.text()
        assert page.export_btn.isEnabled()
        page.format_combo.setCurrentIndex(0)  # pdf
        assert "Pandoc" in page.engine_status_label.text()
        assert page.export_btn.isEnabled()

        # 4. export_file() 的 PDF 分支读取缓存状态，主线程零同步探测
        started_workers = []

        class _FakeWorker:
            def __init__(self, fn, *args, **kwargs):
                self.fn = fn
                self.args = args
                self.finished = SimpleNamespace(connect=lambda cb: None)
                self.error = SimpleNamespace(connect=lambda cb: None)

            def start(self):
                started_workers.append(self)

        monkeypatch.setattr(mi, "WorkerThread", _FakeWorker)
        page.export_file()
        assert len(started_workers) == 1
        assert pandoc_tool.main_thread_find_calls == 0
        assert main_thread_which_calls == []

        # 5. 工具状态变更触发异步刷新，主线程零同步探测
        page.on_tool_status_changed("pandoc")
        _wait_resolvers(pandoc_tool, pandoc_plugin)
        qtbot.waitUntil(lambda: not page._capabilities_checking)
        assert pandoc_tool.main_thread_find_calls == 0
        assert main_thread_which_calls == []
    finally:
        _cleanup_widget(page)


def test_markdown_interface_200ms_cold_pandoc_probe_does_not_block_main_thread(qtbot, monkeypatch):
    """模拟 200 ms 冷启动 Pandoc 探测延迟，主线程初始化与状态更新耗时应远低于阻塞阈值。"""
    from ui.interfaces.text import markdown_interface as mi

    pandoc_tool = _InstrumentedPandocTool(installed=True, delay=0.2)
    tool_manager = _patch_pandoc_env(monkeypatch, pandoc_tool)
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    pandoc_plugin = PandocPlugin()
    pm = _make_isolated_plugin_manager(pandoc_plugin, HighlightPlugin(), MathJaxPlugin())
    container = SimpleNamespace(
        plugin_manager=pm,
        config=None,
        external_tool_manager=tool_manager,
    )

    page = None
    try:
        t0 = time.perf_counter()
        page = mi.MarkdownInterface(container=container)
        init_elapsed = time.perf_counter() - t0
        # 200 ms 后台探测绝不能阻塞主线程初始化
        assert init_elapsed < 0.15, f"MarkdownInterface.__init__ took {init_elapsed:.3f}s"

        t1 = time.perf_counter()
        page.update_ui_state()
        page.format_combo.setCurrentIndex(1)
        page.format_combo.setCurrentIndex(0)
        page.on_tool_status_changed("pandoc")
        status_elapsed = time.perf_counter() - t1
        assert status_elapsed < 0.02, f"Status/format update took {status_elapsed:.3f}s"
    finally:
        _wait_resolvers(pandoc_tool, pandoc_plugin)
        if page is not None:
            _cleanup_widget(page)

    assert pandoc_tool.main_thread_find_calls == 0
    assert pandoc_tool.worker_thread_find_calls >= 1


def test_markdown_interface_ignores_unrelated_tool_status_signals(qtbot, monkeypatch):
    """无关工具（ghostscript、libreoffice 等）的 tool_status_changed 信号应被忽略。"""
    from ui.interfaces.text import markdown_interface as mi

    pandoc_tool = _InstrumentedPandocTool(installed=True)
    tool_manager = _patch_pandoc_env(monkeypatch, pandoc_tool)
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    pandoc_plugin = PandocPlugin()
    pm = _make_isolated_plugin_manager(pandoc_plugin, HighlightPlugin(), MathJaxPlugin())

    resolve_calls: list[tuple[str, ...]] = []
    orig_resolve = pm.resolve_capabilities_async

    def _spy_resolve(capabilities, callback, config=None):
        resolve_calls.append(tuple(capabilities))
        return orig_resolve(capabilities, callback, config=config)

    monkeypatch.setattr(pm, "resolve_capabilities_async", _spy_resolve)

    container = SimpleNamespace(
        plugin_manager=pm,
        config=None,
        external_tool_manager=tool_manager,
    )

    page = mi.MarkdownInterface(container=container)
    try:
        _wait_resolvers(pandoc_tool, pandoc_plugin)
        qtbot.waitUntil(lambda: page._capabilities_resolved)
        assert len(resolve_calls) == 1

        # 发送无关工具信号：不应触发新的异步能力刷新
        page.on_tool_status_changed("ghostscript")
        page.on_tool_status_changed("libreoffice")
        page.on_tool_status_changed("unknown_tool")
        assert len(resolve_calls) == 1

        # 发送 pandoc 信号：应触发异步能力刷新
        page.on_tool_status_changed("pandoc")
        assert len(resolve_calls) == 2
        _wait_resolvers(pandoc_tool, pandoc_plugin)
        qtbot.waitUntil(lambda: not page._capabilities_checking)
    finally:
        _cleanup_widget(page)


def test_stale_callbacks_and_close_event_are_safely_ignored(qtbot, monkeypatch):
    """过期代际回调与组件关闭后到达的异步回调必须被安全忽略，且重检期间不闪烁禁用按钮。"""
    from ui.interfaces.text import markdown_interface as mi

    pending_callbacks = []

    class _ManualPluginManager:
        def get_preferred_plugin(self, cap, _config=None):
            return None

        def get_required_external_tools(self, _caps):
            return {"pandoc"}

        def resolve_capabilities_async(self, capabilities, callback, config=None):
            pending_callbacks.append(callback)

    fake_pandoc = SimpleNamespace(
        name="pandoc",
        display_name="Pandoc 转换引擎",
        cached_has_pdf_engine=True,
    )

    container = SimpleNamespace(
        plugin_manager=_ManualPluginManager(),
        config=None,
        external_tool_manager=None,
    )

    page = mi.MarkdownInterface(container=container)
    try:
        assert len(pending_callbacks) == 1
        cb1 = pending_callbacks[-1]

        # 发起更新的刷新 -> cb1 变为过期
        page.on_tool_status_changed("pandoc")
        assert len(pending_callbacks) == 2
        cb2 = pending_callbacks[-1]

        # 新回调先完成：就绪状态生效
        cb2({"markdown_to_docx": fake_pandoc, "markdown_to_pdf": fake_pandoc})
        assert page.docx_converter is fake_pandoc
        assert page.pdf_converter is fake_pandoc
        assert page._pdf_has_engine is True
        assert page.export_btn.isEnabled() is True

        # 旧回调后完成：必须被忽略，不能覆盖为 None
        cb1({"markdown_to_docx": None, "markdown_to_pdf": None})
        assert page.docx_converter is fake_pandoc
        assert page.pdf_converter is fake_pandoc
        assert page.export_btn.isEnabled() is True

        # 已就绪状态下再次触发刷新：后台刷新期间不提前清空状态，按钮不闪烁禁用
        page.format_combo.setCurrentIndex(1)  # docx
        assert page.export_btn.isEnabled() is True
        page.on_tool_status_changed("pandoc")
        assert len(pending_callbacks) == 3
        cb_late = pending_callbacks[-1]
        assert page.docx_converter is fake_pandoc
        assert page.export_btn.isEnabled() is True

        # 关闭窗口后晚到的回调必须被安全忽略
        page.close()
        cb_late({"markdown_to_docx": None, "markdown_to_pdf": None})
        assert page.docx_converter is fake_pandoc
    finally:
        _cleanup_widget(page)


def test_sync_cli_markdown_to_pdf_contracts_preserved(monkeypatch):
    """CLI 同步契约（is_available、get_preferred_plugin、has_pdf_engine、MarkdownToPdf）保持不变。"""
    pandoc_tool = _InstrumentedPandocTool(installed=True)
    _patch_pandoc_env(monkeypatch, pandoc_tool)
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    pandoc_plugin = PandocPlugin()
    pm = _make_isolated_plugin_manager(pandoc_plugin)

    assert pandoc_plugin.is_available is True
    assert pm.get_preferred_plugin("markdown_to_pdf") is pandoc_plugin
    assert pandoc_plugin.has_pdf_engine is True

    cli = MarkdownToPdf(plugin_manager=pm)
    assert cli.get_converter() is pandoc_plugin
    assert cli.is_pandoc_ready() is True

    # 禁用 Pandoc 后同步契约立即可见
    pandoc_tool._disabled = True
    assert pandoc_plugin.is_available is False
    assert pm.get_preferred_plugin("markdown_to_pdf") is None
    assert pandoc_plugin.has_pdf_engine is False
    assert cli.is_pandoc_ready() is False
