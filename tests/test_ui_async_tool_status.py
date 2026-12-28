"""回归测试：验证六个界面均通过异步状态刷新与缓存状态检测外部工具，不在主线程同步调用 check_installed()。"""

from threading import Event, current_thread, main_thread
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QFileDialog

from core.external_tools.base import ExternalTool
from core.external_tools.manager import ExternalToolManager


class _InstrumentedTool(ExternalTool):
    """记录 check_installed() 调用线程并支持阻塞/失败模拟的测试工具。"""

    def __init__(
        self,
        name: str,
        *,
        installed: bool = True,
        disabled: bool = False,
        fail: bool = False,
        delay: float = 0.0,
        gate: Event | None = None,
    ):
        self.name = name
        self.display_name = name.title()
        self._installed = installed
        self._disabled = disabled
        self._fail = fail
        self._delay = delay
        self._gate = gate
        self.started = Event()
        self.main_thread_calls = 0
        self.worker_thread_calls = 0

    @property
    def is_disabled(self) -> bool:
        return self._disabled

    def check_installed(self) -> bool:
        if current_thread() is main_thread():
            self.main_thread_calls += 1
        else:
            self.worker_thread_calls += 1
        self.started.set()
        if self._gate is not None:
            self._gate.wait(timeout=3)
        if self._delay > 0:
            time.sleep(self._delay)
        if self._fail:
            raise RuntimeError("simulated probe failure")
        return self._installed

    def get_version(self):
        return "1.0.0" if self._installed else None

    def get_path(self):
        return f"/fake/{self.name}" if self._installed else None

    def get_source(self):
        return "portable" if self._installed else None


def _wait_resolver(tool: ExternalTool):
    resolver = getattr(tool, "_resolver", None)
    if resolver is not None:
        assert resolver.wait(3000)


def _patch_tool_manager(monkeypatch, tools_by_name: dict[str, ExternalTool], modules=()):
    """注入测试工具到 ExternalToolManager 单例及各界面模块的 AppContainer。"""
    manager = ExternalToolManager()
    monkeypatch.setattr(manager, "get_tool", lambda name: tools_by_name.get(name))
    fake_container = SimpleNamespace(external_tool_manager=manager)
    for mod in modules:
        monkeypatch.setattr(mod, "AppContainer", lambda: fake_container)
    return manager


def test_pdf_render_interface_async_status_no_main_thread_probe(qtbot, monkeypatch, tmp_path):
    import ui.interfaces.pdf.pdf_render_interface as mod

    gate = Event()
    gs_tool = _InstrumentedTool("ghostscript", installed=True, gate=gate)
    _patch_tool_manager(monkeypatch, {"ghostscript": gs_tool})

    pdf_file = tmp_path / "sample.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(tmp_path))

    page = None
    try:
        page = mod.PDFRenderInterface()
        qtbot.addWidget(page)
        assert gs_tool.main_thread_calls == 0
        assert not page.gs_check.isEnabled()

        # 文件拖放、目录选择、清空、状态变更事件均不应在主线程调用 check_installed
        page.on_files_dropped([str(pdf_file)])
        page.browse_output()
        page.clear_files()
        page.on_tool_status_changed("ghostscript")
        assert gs_tool.main_thread_calls == 0

        # 确认主线程事件循环保持响应
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(True))
        qtbot.waitUntil(lambda: bool(ticks))
    finally:
        gate.set()
        _wait_resolver(gs_tool)

    assert page is not None
    qtbot.waitUntil(lambda: page.gs_check.isEnabled())
    assert page._gs_available is True
    assert gs_tool.main_thread_calls == 0
    assert gs_tool.worker_thread_calls >= 1


def test_word_markdown_interface_async_and_cached_start_convert(qtbot, monkeypatch, tmp_path):
    import ui.interfaces.office.word_markdown_interface as mod

    gate = Event()
    pandoc_tool = _InstrumentedTool("pandoc", installed=True, gate=gate)
    _patch_tool_manager(monkeypatch, {"pandoc": pandoc_tool})

    docx_file = tmp_path / "doc.docx"
    docx_file.write_bytes(b"fake docx")

    page = None
    try:
        page = mod.WordMarkdownInterface()
        qtbot.addWidget(page)
        assert pandoc_tool.main_thread_calls == 0
        assert not page.convert_btn.isEnabled()

        # 拖拽文件 & 检测未完成时点击 start_convert：不得同步检测
        page.add_dropped_files([str(docx_file)])
        page.start_convert()
        assert "正在检测" in page.status_label.text()
        assert pandoc_tool.main_thread_calls == 0

        page.file_list.clear()
        page.on_tool_status_changed("pandoc")
        assert pandoc_tool.main_thread_calls == 0
    finally:
        gate.set()
        _wait_resolver(pandoc_tool)

    assert page is not None
    qtbot.waitUntil(lambda: page.convert_btn.isEnabled())
    assert page._pandoc_available is True
    assert pandoc_tool.main_thread_calls == 0

    # 模拟工具变为禁用状态 -> 异步刷新后 start_convert 走缓存拒绝且不阻塞主线程
    pandoc_tool._disabled = True
    page.on_tool_status_changed("pandoc")
    _wait_resolver(pandoc_tool)
    qtbot.waitUntil(lambda: not page.convert_btn.isEnabled() and not page._pandoc_checking)
    assert page._pandoc_available is False

    page.add_dropped_files([str(docx_file)])
    page.start_convert()
    assert "Pandoc 未安装" in page.status_label.text()
    assert pandoc_tool.main_thread_calls == 0


def test_markdown_html_interface_async_status_no_main_thread_probe(qtbot, monkeypatch, tmp_path):
    import ui.interfaces.text.markdown_html_interface as mod

    gate = Event()
    pandoc_tool = _InstrumentedTool("pandoc", installed=True, gate=gate)
    _patch_tool_manager(monkeypatch, {"pandoc": pandoc_tool})

    md_file = tmp_path / "note.md"
    md_file.write_text("# hello", encoding="utf-8")

    page = None
    try:
        page = mod.MarkdownHtmlInterface()
        qtbot.addWidget(page)
        assert pandoc_tool.main_thread_calls == 0
        assert not page.use_pandoc_check.isEnabled()

        page.add_dropped_files([str(md_file)])
        page.file_list.clear()
        page.on_tool_status_changed("pandoc")
        assert pandoc_tool.main_thread_calls == 0
    finally:
        gate.set()
        _wait_resolver(pandoc_tool)

    assert page is not None
    qtbot.waitUntil(lambda: page.use_pandoc_check.isEnabled())
    assert page._pandoc_available is True
    assert pandoc_tool.main_thread_calls == 0


def test_pdf_compress_interface_uses_cached_state_in_check_state(qtbot, monkeypatch, tmp_path):
    import ui.interfaces.pdf.pdf_compress_interface as mod

    gate = Event()
    gs_tool = _InstrumentedTool("ghostscript", installed=True, gate=gate)
    _patch_tool_manager(monkeypatch, {"ghostscript": gs_tool}, modules=(mod,))

    pdf_file = tmp_path / "a.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n")

    page = None
    try:
        page = mod.PDFCompressInterface()
        qtbot.addWidget(page)
        assert gs_tool.main_thread_calls == 0
        assert not page.start_btn.isEnabled()

        # 未解析完成时拖放文件：仍禁用且零主线程同步探测
        page.on_files_dropped([str(pdf_file)])
        assert not page.start_btn.isEnabled()
        assert gs_tool.main_thread_calls == 0
    finally:
        gate.set()
        _wait_resolver(gs_tool)

    assert page is not None
    qtbot.waitUntil(lambda: page.start_btn.isEnabled())
    assert page._gs_available is True

    # 清空后再拖放，全部走缓存状态
    page.clear_files()
    assert not page.start_btn.isEnabled()
    page.on_files_dropped([str(pdf_file)])
    assert page.start_btn.isEnabled()
    assert gs_tool.main_thread_calls == 0


def test_libreoffice_batch_interface_uses_cached_state_in_check_state(qtbot, monkeypatch, tmp_path):
    import ui.interfaces.office.libreoffice_batch_interface as mod

    gate = Event()
    lo_tool = _InstrumentedTool("libreoffice", installed=True, gate=gate)
    _patch_tool_manager(monkeypatch, {"libreoffice": lo_tool}, modules=(mod,))

    docx_file = tmp_path / "a.docx"
    docx_file.write_bytes(b"fake docx")

    page = None
    try:
        page = mod.LibreOfficeBatchInterface()
        qtbot.addWidget(page)
        assert lo_tool.main_thread_calls == 0
        assert not page.start_btn.isEnabled()

        page.on_files_dropped([str(docx_file)])
        assert not page.start_btn.isEnabled()
        assert lo_tool.main_thread_calls == 0
    finally:
        gate.set()
        _wait_resolver(lo_tool)

    assert page is not None
    qtbot.waitUntil(lambda: page.start_btn.isEnabled())
    assert page._lo_available is True

    page.clear_files()
    assert not page.start_btn.isEnabled()
    page.on_files_dropped([str(docx_file)])
    assert page.start_btn.isEnabled()
    assert lo_tool.main_thread_calls == 0


def test_markdown_pdf_batch_interface_uses_cached_state_in_check_state(qtbot, monkeypatch, tmp_path):
    import shutil
    import ui.interfaces.text.markdown_pdf_batch_interface as mod

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(tmp_path))

    gate = Event()
    pandoc_tool = _InstrumentedTool("pandoc", installed=True, gate=gate)
    _patch_tool_manager(monkeypatch, {"pandoc": pandoc_tool}, modules=(mod,))

    md_file = tmp_path / "a.md"
    md_file.write_text("# title", encoding="utf-8")

    page = None
    try:
        page = mod.MarkdownPdfBatchInterface()
        qtbot.addWidget(page)
        assert pandoc_tool.main_thread_calls == 0
        assert not page.start_btn.isEnabled()

        page.on_files_dropped([str(md_file)])
        page.browse_output()
        assert not page.start_btn.isEnabled()
        assert pandoc_tool.main_thread_calls == 0
    finally:
        gate.set()
        _wait_resolver(pandoc_tool)

    assert page is not None
    qtbot.waitUntil(lambda: page.start_btn.isEnabled())
    assert page._pandoc_available is True

    page.clear_files()
    assert not page.start_btn.isEnabled()
    page.on_files_dropped([str(md_file)])
    page.browse_output()
    assert page.start_btn.isEnabled()
    assert pandoc_tool.main_thread_calls == 0


def test_failing_probe_disables_controls_without_main_thread_calls(qtbot, monkeypatch):
    import ui.interfaces.pdf.pdf_render_interface as render_mod
    import ui.interfaces.office.word_markdown_interface as wm_mod
    import ui.interfaces.text.markdown_html_interface as mh_mod

    gs_tool = _InstrumentedTool("ghostscript", installed=True, fail=True)
    pandoc_tool = _InstrumentedTool("pandoc", installed=True, fail=True)
    _patch_tool_manager(monkeypatch, {"ghostscript": gs_tool, "pandoc": pandoc_tool})

    render_page = render_mod.PDFRenderInterface()
    wm_page = wm_mod.WordMarkdownInterface()
    mh_page = mh_mod.MarkdownHtmlInterface()
    for w in (render_page, wm_page, mh_page):
        qtbot.addWidget(w)

    _wait_resolver(gs_tool)
    _wait_resolver(pandoc_tool)

    qtbot.waitUntil(lambda: "未启用" in render_page.gs_check.text())
    qtbot.waitUntil(lambda: not wm_page._pandoc_checking)
    qtbot.waitUntil(lambda: "未启用" in mh_page.use_pandoc_check.text())

    assert not render_page.gs_check.isEnabled()
    assert not wm_page.convert_btn.isEnabled()
    assert not mh_page.use_pandoc_check.isEnabled()
    assert gs_tool.main_thread_calls == 0
    assert pandoc_tool.main_thread_calls == 0


def test_generation_counter_and_close_discard_stale_callbacks(qtbot, monkeypatch):
    """过期代际回调和已关闭窗口回调必须被忽略，不能覆盖最新状态或抛错。"""
    import ui.interfaces.pdf.pdf_render_interface as render_mod
    import ui.interfaces.office.word_markdown_interface as wm_mod
    import ui.interfaces.text.markdown_html_interface as mh_mod
    import ui.interfaces.pdf.pdf_compress_interface as compress_mod
    import ui.interfaces.office.libreoffice_batch_interface as lo_mod
    import ui.interfaces.text.markdown_pdf_batch_interface as mdpdf_mod
    import shutil

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    callbacks = {}

    class _ManualTool:
        def __init__(self, name):
            self.name = name

        def refresh_status_async(self, cb):
            callbacks.setdefault(self.name, []).append(cb)
            return None

    gs_tool = _ManualTool("ghostscript")
    pandoc_tool = _ManualTool("pandoc")
    lo_tool = _ManualTool("libreoffice")
    _patch_tool_manager(
        monkeypatch,
        {"ghostscript": gs_tool, "pandoc": pandoc_tool, "libreoffice": lo_tool},
        modules=(compress_mod, lo_mod, mdpdf_mod),
    )

    # 1. PDFRenderInterface: 旧代际回调到达晚于新代际时必须被忽略
    render_page = render_mod.PDFRenderInterface()
    qtbot.addWidget(render_page)
    cb1 = callbacks["ghostscript"][-1]
    render_page.update_gs_ui()
    cb2 = callbacks["ghostscript"][-1]
    cb2({"installed": False, "disabled": False})
    cb1({"installed": True, "disabled": False})  # stale!
    assert render_page._gs_available is False
    assert not render_page.gs_check.isEnabled()

    # 关闭后收到晚到回调必须忽略
    render_page.update_gs_ui()
    cb_late = callbacks["ghostscript"][-1]
    render_page.close()
    cb_late({"installed": True, "disabled": False})
    assert render_page._gs_available is False

    # 2. WordMarkdownInterface
    wm_page = wm_mod.WordMarkdownInterface()
    qtbot.addWidget(wm_page)
    wm_cb1 = callbacks["pandoc"][-1]
    wm_page.update_pandoc_status()
    wm_cb2 = callbacks["pandoc"][-1]
    wm_cb2({"installed": False, "disabled": False})
    wm_cb1({"installed": True, "disabled": False})  # stale!
    assert wm_page._pandoc_available is False
    assert not wm_page.convert_btn.isEnabled()
    wm_page.update_pandoc_status()
    wm_late = callbacks["pandoc"][-1]
    wm_page.close()
    wm_late({"installed": True, "disabled": False})
    assert wm_page._pandoc_available is False

    # 3. MarkdownHtmlInterface
    mh_page = mh_mod.MarkdownHtmlInterface()
    qtbot.addWidget(mh_page)
    mh_cb1 = callbacks["pandoc"][-1]
    mh_page.update_pandoc_ui()
    mh_cb2 = callbacks["pandoc"][-1]
    mh_cb2({"installed": False, "disabled": False})
    mh_cb1({"installed": True, "disabled": False})  # stale!
    assert mh_page._pandoc_available is False
    mh_page.update_pandoc_ui()
    mh_late = callbacks["pandoc"][-1]
    mh_page.close()
    mh_late({"installed": True, "disabled": False})
    assert mh_page._pandoc_available is False

    # 4. PDFCompressInterface / LibreOfficeBatchInterface / MarkdownPdfBatchInterface
    compress_page = compress_mod.PDFCompressInterface()
    qtbot.addWidget(compress_page)
    c_cb1 = callbacks["ghostscript"][-1]
    compress_page.check_gs_status()
    c_cb2 = callbacks["ghostscript"][-1]
    c_cb2({"installed": False, "disabled": False})
    c_cb1({"installed": True, "disabled": False})
    assert compress_page._gs_available is False
    compress_page.close()

    lo_page = lo_mod.LibreOfficeBatchInterface()
    qtbot.addWidget(lo_page)
    l_cb1 = callbacks["libreoffice"][-1]
    lo_page.check_lo_status()
    l_cb2 = callbacks["libreoffice"][-1]
    l_cb2({"installed": False, "disabled": False})
    l_cb1({"installed": True, "disabled": False})
    assert lo_page._lo_available is False
    lo_page.close()

    mdpdf_page = mdpdf_mod.MarkdownPdfBatchInterface()
    qtbot.addWidget(mdpdf_page)
    m_cb1 = callbacks["pandoc"][-1]
    mdpdf_page.check_pandoc_status()
    m_cb2 = callbacks["pandoc"][-1]
    m_cb2({"installed": False, "disabled": False})
    m_cb1({"installed": True, "disabled": False})
    assert mdpdf_page._pandoc_available is False
    mdpdf_page.close()


def test_main_thread_latency_with_500ms_probe_delay(qtbot, monkeypatch):
    """模拟 500 ms 的 check_installed() 耗时，验证六个界面初始化与 check_state() 不受阻塞。"""
    import shutil
    import ui.interfaces.pdf.pdf_render_interface as render_mod
    import ui.interfaces.office.word_markdown_interface as wm_mod
    import ui.interfaces.text.markdown_html_interface as mh_mod
    import ui.interfaces.pdf.pdf_compress_interface as compress_mod
    import ui.interfaces.office.libreoffice_batch_interface as lo_mod
    import ui.interfaces.text.markdown_pdf_batch_interface as mdpdf_mod

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    gs_tool = _InstrumentedTool("ghostscript", installed=True, delay=0.5)
    pandoc_tool = _InstrumentedTool("pandoc", installed=True, delay=0.5)
    lo_tool = _InstrumentedTool("libreoffice", installed=True, delay=0.5)
    _patch_tool_manager(
        monkeypatch,
        {"ghostscript": gs_tool, "pandoc": pandoc_tool, "libreoffice": lo_tool},
        modules=(compress_mod, lo_mod, mdpdf_mod),
    )

    factories = [
        render_mod.PDFRenderInterface,
        wm_mod.WordMarkdownInterface,
        mh_mod.MarkdownHtmlInterface,
        compress_mod.PDFCompressInterface,
        lo_mod.LibreOfficeBatchInterface,
        mdpdf_mod.MarkdownPdfBatchInterface,
    ]

    pages = []
    try:
        for factory in factories:
            t0 = time.perf_counter()
            page = factory()
            init_elapsed = time.perf_counter() - t0
            qtbot.addWidget(page)
            pages.append(page)
            # 500 ms 后台探测绝不能阻塞主线程初始化
            assert init_elapsed < 0.25, f"{factory.__name__} init took {init_elapsed:.3f}s"

            if hasattr(page, "check_state"):
                t1 = time.perf_counter()
                page.check_state()
                check_elapsed = time.perf_counter() - t1
                assert check_elapsed < 0.05, f"{factory.__name__}.check_state took {check_elapsed:.3f}s"
    finally:
        for tool in (gs_tool, pandoc_tool, lo_tool):
            _wait_resolver(tool)

    assert gs_tool.main_thread_calls == 0
    assert pandoc_tool.main_thread_calls == 0
    assert lo_tool.main_thread_calls == 0


def test_checkbox_state_preserved_during_async_refresh(qtbot, monkeypatch):
    """用户勾选复选框后触发异步刷新：可用时保留勾选状态，不可用时取消勾选。"""
    import ui.interfaces.pdf.pdf_render_interface as render_mod
    import ui.interfaces.text.markdown_html_interface as mh_mod

    gs_tool = _InstrumentedTool("ghostscript", installed=True)
    pandoc_tool = _InstrumentedTool("pandoc", installed=True)
    _patch_tool_manager(monkeypatch, {"ghostscript": gs_tool, "pandoc": pandoc_tool})

    # 1. PDFRenderInterface
    render_page = render_mod.PDFRenderInterface()
    qtbot.addWidget(render_page)
    _wait_resolver(gs_tool)
    qtbot.waitUntil(lambda: render_page.gs_check.isEnabled())

    render_page.gs_check.setChecked(True)
    assert render_page.gs_check.isChecked()

    gs_gate = Event()
    gs_tool._gate = gs_gate
    try:
        render_page.on_tool_status_changed("ghostscript")
        # 探测期间禁用交互，但保留原勾选状态
        assert not render_page.gs_check.isEnabled()
        assert render_page.gs_check.isChecked()
        assert gs_tool.main_thread_calls == 0
    finally:
        gs_gate.set()
        _wait_resolver(gs_tool)
        gs_tool._gate = None

    qtbot.waitUntil(lambda: render_page.gs_check.isEnabled())
    assert render_page.gs_check.isChecked()

    # 工具变为不可用时才取消勾选
    gs_tool._disabled = True
    render_page.on_tool_status_changed("ghostscript")
    _wait_resolver(gs_tool)
    qtbot.waitUntil(lambda: "未启用" in render_page.gs_check.text())
    assert not render_page.gs_check.isEnabled()
    assert not render_page.gs_check.isChecked()
    assert gs_tool.main_thread_calls == 0

    # 2. MarkdownHtmlInterface
    mh_page = mh_mod.MarkdownHtmlInterface()
    qtbot.addWidget(mh_page)
    _wait_resolver(pandoc_tool)
    qtbot.waitUntil(lambda: mh_page.use_pandoc_check.isEnabled())

    mh_page.use_pandoc_check.setChecked(True)
    assert mh_page.use_pandoc_check.isChecked()

    pandoc_gate = Event()
    pandoc_tool._gate = pandoc_gate
    try:
        mh_page.on_tool_status_changed("pandoc")
        # 探测期间禁用交互，但保留原勾选状态
        assert not mh_page.use_pandoc_check.isEnabled()
        assert mh_page.use_pandoc_check.isChecked()
        assert pandoc_tool.main_thread_calls == 0
    finally:
        pandoc_gate.set()
        _wait_resolver(pandoc_tool)
        pandoc_tool._gate = None

    qtbot.waitUntil(lambda: mh_page.use_pandoc_check.isEnabled())
    assert mh_page.use_pandoc_check.isChecked()

    # 工具变为不可用时才取消勾选
    pandoc_tool._installed = False
    mh_page.on_tool_status_changed("pandoc")
    _wait_resolver(pandoc_tool)
    qtbot.waitUntil(lambda: "未启用" in mh_page.use_pandoc_check.text())
    assert not mh_page.use_pandoc_check.isEnabled()
    assert not mh_page.use_pandoc_check.isChecked()
    assert pandoc_tool.main_thread_calls == 0


def test_show_event_recheck_does_not_flicker_start_button_when_ready(qtbot, monkeypatch, tmp_path):
    """工具已就绪且已添加文件后触发 showEvent() 重新检测，start_btn 不应闪烁禁用且零主线程探测。"""
    import shutil
    from PyQt6.QtGui import QShowEvent
    import ui.interfaces.pdf.pdf_compress_interface as compress_mod
    import ui.interfaces.office.libreoffice_batch_interface as lo_mod
    import ui.interfaces.text.markdown_pdf_batch_interface as mdpdf_mod

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xelatex" if cmd == "xelatex" else None)

    gs_tool = _InstrumentedTool("ghostscript", installed=True)
    lo_tool = _InstrumentedTool("libreoffice", installed=True)
    pandoc_tool = _InstrumentedTool("pandoc", installed=True)
    _patch_tool_manager(
        monkeypatch,
        {"ghostscript": gs_tool, "libreoffice": lo_tool, "pandoc": pandoc_tool},
        modules=(compress_mod, lo_mod, mdpdf_mod),
    )

    pdf_file = tmp_path / "sample.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n")
    docx_file = tmp_path / "sample.docx"
    docx_file.write_bytes(b"fake docx")
    md_file = tmp_path / "sample.md"
    md_file.write_text("# title", encoding="utf-8")

    # 1. PDFCompressInterface
    compress_page = compress_mod.PDFCompressInterface()
    qtbot.addWidget(compress_page)
    _wait_resolver(gs_tool)
    qtbot.waitUntil(lambda: compress_page._gs_available is True)
    compress_page.on_files_dropped([str(pdf_file)])
    assert compress_page.start_btn.isEnabled()

    gs_gate = Event()
    gs_tool._gate = gs_gate
    try:
        compress_page.showEvent(QShowEvent())
        assert compress_page._gs_available is True
        assert compress_page.start_btn.isEnabled()
        assert gs_tool.main_thread_calls == 0
    finally:
        gs_gate.set()
        _wait_resolver(gs_tool)
        gs_tool._gate = None

    qtbot.waitUntil(lambda: "已就绪" in compress_page.status_label.text())
    assert compress_page.start_btn.isEnabled()

    # 探测返回不可用时更新缓存并禁用开始按钮
    gs_tool._disabled = True
    compress_page.showEvent(QShowEvent())
    _wait_resolver(gs_tool)
    qtbot.waitUntil(lambda: not compress_page.start_btn.isEnabled())
    assert compress_page._gs_available is False

    # 缺少组件管理器对象时仍置为 False
    compress_page._gs_available = True
    compress_page.gs_tool = None
    compress_page.check_gs_status()
    assert compress_page._gs_available is False
    assert not compress_page.start_btn.isEnabled()
    assert gs_tool.main_thread_calls == 0

    # 2. LibreOfficeBatchInterface
    lo_page = lo_mod.LibreOfficeBatchInterface()
    qtbot.addWidget(lo_page)
    _wait_resolver(lo_tool)
    qtbot.waitUntil(lambda: lo_page._lo_available is True)
    lo_page.on_files_dropped([str(docx_file)])
    assert lo_page.start_btn.isEnabled()

    lo_gate = Event()
    lo_tool._gate = lo_gate
    try:
        lo_page.showEvent(QShowEvent())
        assert lo_page._lo_available is True
        assert lo_page.start_btn.isEnabled()
        assert lo_tool.main_thread_calls == 0
    finally:
        lo_gate.set()
        _wait_resolver(lo_tool)
        lo_tool._gate = None

    qtbot.waitUntil(lambda: "已就绪" in lo_page.status_label.text())
    assert lo_page.start_btn.isEnabled()

    lo_tool._disabled = True
    lo_page.showEvent(QShowEvent())
    _wait_resolver(lo_tool)
    qtbot.waitUntil(lambda: not lo_page.start_btn.isEnabled())
    assert lo_page._lo_available is False

    lo_page._lo_available = True
    lo_page.lo_tool = None
    lo_page.check_lo_status()
    assert lo_page._lo_available is False
    assert not lo_page.start_btn.isEnabled()
    assert lo_tool.main_thread_calls == 0

    # 3. MarkdownPdfBatchInterface
    mdpdf_page = mdpdf_mod.MarkdownPdfBatchInterface()
    qtbot.addWidget(mdpdf_page)
    _wait_resolver(pandoc_tool)
    qtbot.waitUntil(lambda: mdpdf_page._pandoc_available is True)
    mdpdf_page.on_files_dropped([str(md_file)])
    assert bool(mdpdf_page.out_edit.text())
    assert mdpdf_page.start_btn.isEnabled()

    pandoc_gate = Event()
    pandoc_tool._gate = pandoc_gate
    try:
        mdpdf_page.showEvent(QShowEvent())
        assert mdpdf_page._pandoc_available is True
        assert mdpdf_page.start_btn.isEnabled()
        assert pandoc_tool.main_thread_calls == 0
    finally:
        pandoc_gate.set()
        _wait_resolver(pandoc_tool)
        pandoc_tool._gate = None

    qtbot.waitUntil(lambda: "已就绪" in mdpdf_page.status_label.text())
    assert mdpdf_page.start_btn.isEnabled()

    pandoc_tool._disabled = True
    mdpdf_page.showEvent(QShowEvent())
    _wait_resolver(pandoc_tool)
    qtbot.waitUntil(lambda: not mdpdf_page.start_btn.isEnabled())
    assert mdpdf_page._pandoc_available is False

    mdpdf_page._pandoc_available = True
    mdpdf_page.pandoc_tool = None
    mdpdf_page.check_pandoc_status()
    assert mdpdf_page._pandoc_available is False
    assert not mdpdf_page.start_btn.isEnabled()
    assert pandoc_tool.main_thread_calls == 0
