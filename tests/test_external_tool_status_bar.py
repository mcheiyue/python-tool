"""ExternalToolStatusBar 单元测试：覆盖状态切换、主题同步、pre_check、ready_formatter、代际校验、关闭失效与设置跳转。"""

from types import SimpleNamespace

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication, QMainWindow, QSpacerItem, QVBoxLayout, QWidget
from qfluentwidgets import Theme, setTheme

from core.external_tools.manager import ExternalToolManager
from ui.design_system import Colors
from ui.widgets import ExternalToolStatusBar


class _ManualTool:
    """手动触发异步回调的测试外部工具替身。"""

    def __init__(self, name: str = "demo"):
        self.name = name
        self.callbacks = []

    def refresh_status_async(self, cb):
        self.callbacks.append(cb)
        return None


def test_layout_and_initial_state(qtbot):
    tool = _ManualTool("ghostscript")
    bar = ExternalToolStatusBar("Ghostscript", lambda: tool)
    qtbot.addWidget(bar)

    assert bar.status_icon.width() == 18
    assert bar.status_icon.height() == 18
    assert bar.status_label.text() == "Ghostscript 状态检查中..."
    assert bar.action_btn.text() == "管理组件"
    assert bar.action_btn.isHidden()
    assert bar.is_available is False

    layout = bar.layout()
    assert layout.contentsMargins().left() == 0
    assert layout.contentsMargins().top() == 0
    assert layout.contentsMargins().right() == 0
    assert layout.contentsMargins().bottom() == 0
    # 图标与标签之间保留 10px 间距
    spacer = layout.itemAt(1)
    assert isinstance(spacer, QSpacerItem)
    assert spacer.sizeHint().width() == 10


def test_visual_state_transitions_and_theme_sync(qtbot):
    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    tool = _ManualTool("pandoc")
    bar = ExternalToolStatusBar("Pandoc", lambda: tool)
    qtbot.addWidget(bar)

    try:
        # busy 态
        bar.set_busy("正在准备 Pandoc…")
        assert bar.status_label.text() == "正在准备 Pandoc…"
        assert bar.action_btn.isHidden()
        assert Colors.TEXT_MUTED_LIGHT in bar.status_icon.styleSheet()

        setTheme(Theme.DARK)
        QApplication.processEvents()
        assert Colors.TEXT_MUTED_DARK in bar.status_icon.styleSheet()

        # ready 态
        bar.set_ready("Pandoc 已就绪 (便携版)")
        assert bar.status_label.text() == "Pandoc 已就绪 (便携版)"
        assert bar.action_btn.isHidden()
        assert Colors.SUCCESS_DARK in bar.status_icon.styleSheet()

        setTheme(Theme.LIGHT)
        QApplication.processEvents()
        assert Colors.SUCCESS_LIGHT in bar.status_icon.styleSheet()

        # error 态 (show_btn=True / False)
        bar.set_error("缺少 Pandoc 组件 (点击管理安装)", show_btn=True)
        assert bar.status_label.text() == "缺少 Pandoc 组件 (点击管理安装)"
        assert not bar.action_btn.isHidden()
        assert Colors.ERROR_LIGHT in bar.status_icon.styleSheet()

        setTheme(Theme.DARK)
        QApplication.processEvents()
        assert Colors.ERROR_DARK in bar.status_icon.styleSheet()

        bar.set_error("内部错误: 未找到组件管理器", show_btn=False)
        assert bar.action_btn.isHidden()
    finally:
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


def test_theme_listener_disconnects_cleanly_on_destroy(qapp):
    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    tool = _ManualTool("ghostscript")
    bar = ExternalToolStatusBar("Ghostscript", lambda: tool)
    bar.set_ready("Ghostscript 已就绪 (系统版)")

    bar.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()

    # 控件销毁后切换主题不应抛出 RuntimeError
    try:
        setTheme(Theme.DARK)
        QApplication.processEvents()
    finally:
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


def test_refresh_status_states_and_cached_availability(qtbot):
    tool = _ManualTool("ghostscript")
    current_tool = tool
    bar = ExternalToolStatusBar("Ghostscript", lambda: current_tool)
    qtbot.addWidget(bar)

    emitted = []
    bar.availability_changed.connect(emitted.append)

    # 1. 便携版就绪
    bar.refresh_status()
    assert bar.status_label.text() == "正在准备 Ghostscript…"
    assert bar.is_available is False
    assert emitted[-1] is False

    tool.callbacks[-1]({"installed": True, "disabled": False, "source": "portable"})
    assert bar.is_available is True
    assert bar.status_label.text() == "Ghostscript 已就绪 (便携版)"
    assert bar.action_btn.isHidden()
    assert emitted[-1] is True

    # 2. 已就绪时重新刷新，不得在等待回调期间清空缓存的 is_available
    bar.refresh_status()
    assert bar.is_available is True
    assert emitted[-1] is True
    assert bar.status_label.text() == "正在准备 Ghostscript…"

    # 系统版就绪
    tool.callbacks[-1]({"installed": True, "disabled": False, "source": "system"})
    assert bar.is_available is True
    assert bar.status_label.text() == "Ghostscript 已就绪 (系统版)"

    # 3. 禁用态
    bar.refresh_status()
    tool.callbacks[-1]({"installed": True, "disabled": True})
    assert bar.is_available is False
    assert bar.status_label.text() == "Ghostscript 组件已禁用 (点击管理启用)"
    assert not bar.action_btn.isHidden()
    assert emitted[-1] is False

    # 4. 缺失态
    bar.refresh_status()
    tool.callbacks[-1]({"installed": False, "disabled": False})
    assert bar.is_available is False
    assert bar.status_label.text() == "缺少 Ghostscript 组件 (点击管理安装)"
    assert not bar.action_btn.isHidden()

    # 5. tool_getter 返回 None 时置为 False
    bar.is_available = True
    current_tool = None
    bar.refresh_status()
    assert bar.is_available is False
    assert bar.status_label.text() == "内部错误: 未找到组件管理器"
    assert bar.action_btn.isHidden()
    assert emitted[-1] is False


def test_pre_check_short_circuits_async_probe(qtbot):
    tool = _ManualTool("pandoc")
    pre_check_result = "缺少 PDF 引擎 (xelatex/pdflatex/lualatex/wkhtmltopdf)"
    bar = ExternalToolStatusBar(
        "Pandoc",
        lambda: tool,
        pre_check=lambda: pre_check_result,
    )
    qtbot.addWidget(bar)

    emitted = []
    bar.availability_changed.connect(emitted.append)

    # 返回字符串错误：短路且不触发异步探测
    bar.refresh_status()
    assert len(tool.callbacks) == 0
    assert bar.status_label.text() == pre_check_result
    assert bar.action_btn.isHidden()
    assert len(emitted) == 1

    # 返回 (text, True) 元组：短路并展示按钮
    pre_check_result = ("前置检查失败", True)
    bar.refresh_status()
    assert len(tool.callbacks) == 0
    assert bar.status_label.text() == "前置检查失败"
    assert not bar.action_btn.isHidden()

    # 返回 None：放行异步探测
    pre_check_result = None
    bar.refresh_status()
    assert len(tool.callbacks) == 1
    assert bar.status_label.text() == "正在准备 Pandoc…"


def test_ready_formatter_custom_text(qtbot):
    tool = _ManualTool("libreoffice")

    def _fmt(status: dict) -> str:
        version = status.get("version") or "未知版本"
        source = "便携版" if status.get("source") == "portable" else "系统版"
        return f"LibreOffice 已就绪 ({source} {version})"

    bar = ExternalToolStatusBar("LibreOffice", lambda: tool, ready_formatter=_fmt)
    qtbot.addWidget(bar)

    bar.refresh_status()
    tool.callbacks[-1]({"installed": True, "disabled": False, "source": "portable", "version": "24.8.1"})
    assert bar.status_label.text() == "LibreOffice 已就绪 (便携版 24.8.1)"

    bar.refresh_status()
    tool.callbacks[-1]({"installed": True, "disabled": False, "source": "system", "version": None})
    assert bar.status_label.text() == "LibreOffice 已就绪 (系统版 未知版本)"


def test_verify_ready_generation_guards_and_stale_rejection(qtbot):
    tool = _ManualTool("ghostscript")
    current_tool = tool
    bar = ExternalToolStatusBar("Ghostscript", lambda: current_tool)
    qtbot.addWidget(bar)

    results = []
    # 先发起 refresh_status，再发起 verify_ready：旧 refresh_status 回调必须被丢弃
    bar.refresh_status()
    stale_refresh_cb = tool.callbacks[-1]

    bar.verify_ready(lambda status, ready: results.append(("v1", status, ready)))
    v1_cb = tool.callbacks[-1]

    stale_refresh_cb({"installed": True, "disabled": False, "source": "portable"})
    assert bar.is_available is False  # 旧 refresh 回调未生效

    # 再发起 v2：v1 回调必须被丢弃
    bar.verify_ready(lambda status, ready: results.append(("v2", status, ready)))
    v2_cb = tool.callbacks[-1]

    v1_cb({"installed": True, "disabled": False, "path": "/old"})
    assert results == []

    v2_cb({"installed": True, "disabled": False, "path": "/new"})
    assert results == [("v2", {"installed": True, "disabled": False, "path": "/new"}, True)]
    assert bar.is_available is True

    # tool_getter 返回 None 时安全回调 (None, False)
    current_tool = None
    bar.verify_ready(lambda status, ready: results.append(("none", status, ready)))
    assert results[-1] == ("none", None, False)
    assert bar.is_available is False


def test_invalidate_and_close_event_discard_late_callbacks(qtbot):
    tool = _ManualTool("libreoffice")
    bar = ExternalToolStatusBar("LibreOffice", lambda: tool)
    qtbot.addWidget(bar)

    # invalidate() 使待返回回调失效
    bar.refresh_status()
    cb_inv = tool.callbacks[-1]
    bar.invalidate()
    cb_inv({"installed": True, "disabled": False, "source": "portable"})
    assert bar.is_available is False

    # closeEvent() 使待返回回调失效
    verify_calls = []
    bar.verify_ready(lambda status, ready: verify_calls.append(ready))
    cb_close = tool.callbacks[-1]
    bar.close()
    cb_close({"installed": True, "disabled": False})
    assert verify_calls == []
    assert bar.is_available is False


def test_open_settings_routing(qtbot):
    class _FakeMainWindow(QMainWindow):
        def __init__(self):
            super().__init__()
            self.switched = 0

        def switch_to_settings(self):
            self.switched += 1

    win = _FakeMainWindow()
    container = QWidget(win)
    layout = QVBoxLayout(container)
    bar = ExternalToolStatusBar("Ghostscript", lambda: None, container)
    layout.addWidget(bar)
    win.setCentralWidget(container)
    qtbot.addWidget(win)

    bar.set_error("缺少组件", show_btn=True)
    bar.action_btn.click()
    assert win.switched == 1

    bar.open_settings()
    assert win.switched == 2

    # 顶层窗口不含 switch_to_settings 时安全无操作
    standalone = ExternalToolStatusBar("Ghostscript", lambda: None)
    qtbot.addWidget(standalone)
    standalone.open_settings()


def test_three_batch_pages_sync_status_bar_theme(qtbot, monkeypatch):
    import shutil
    import ui.interfaces.office.libreoffice_batch_interface as lo_mod
    import ui.interfaces.pdf.pdf_compress_interface as compress_mod
    import ui.interfaces.text.markdown_pdf_batch_interface as mdpdf_mod

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    tools = {
        "ghostscript": _ManualTool("ghostscript"),
        "pandoc": _ManualTool("pandoc"),
        "libreoffice": _ManualTool("libreoffice"),
    }
    manager = ExternalToolManager()
    monkeypatch.setattr(manager, "get_tool", lambda name: tools.get(name))
    fake_container = SimpleNamespace(external_tool_manager=manager)
    for mod in (compress_mod, lo_mod, mdpdf_mod):
        monkeypatch.setattr(mod, "AppContainer", lambda: fake_container)

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    pages = [
        compress_mod.PDFCompressInterface(),
        mdpdf_mod.MarkdownPdfBatchInterface(),
        lo_mod.LibreOfficeBatchInterface(),
    ]
    for page in pages:
        qtbot.addWidget(page)

    try:
        # 初始处于 busy 态
        for page in pages:
            assert isinstance(page.status_bar, ExternalToolStatusBar)
            assert Colors.TEXT_MUTED_LIGHT in page.status_bar.status_icon.styleSheet()

        setTheme(Theme.DARK)
        QApplication.processEvents()
        for page in pages:
            assert Colors.TEXT_MUTED_DARK in page.status_bar.status_icon.styleSheet()

        # 切换到 ready 态并验证主题切换
        tools["ghostscript"].callbacks[-1]({"installed": True, "disabled": False, "source": "portable"})
        tools["pandoc"].callbacks[-1]({"installed": True, "disabled": False, "source": "system"})
        tools["libreoffice"].callbacks[-1]({"installed": True, "disabled": False, "source": "portable", "version": "24.8"})

        for page in pages:
            assert Colors.SUCCESS_DARK in page.status_bar.status_icon.styleSheet()

        setTheme(Theme.LIGHT)
        QApplication.processEvents()
        for page in pages:
            assert Colors.SUCCESS_LIGHT in page.status_bar.status_icon.styleSheet()
    finally:
        setTheme(Theme.LIGHT)
        QApplication.processEvents()
