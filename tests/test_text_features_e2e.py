"""Text 家族功能级 E2E（真实输入 → 跑一遍 → 断言产出物）。

清单：.omo/feature-e2e-plan.md 批 2。本批全部四个模块此前零测试覆盖。

铁律：这批模块全部把异常吞进回调，必须断言载荷。
本机实测：pandoc 3.12.1 可用、xelatex 缺失、fpdf2 已装。
"""
import shutil

import pytest

from core.features.text.code_extractor import CodeExtractor
from core.features.text.markdown_converter import MarkdownConverter
from core.features.text.markdown_pdf_pandoc import PandocMarkdownToPdf
from core.features.text.txt_converter import TxtConverter


def _has_pandoc() -> bool:
    tool = __import__(
        "core.external_tools.manager", fromlist=["ExternalToolManager"]
    ).ExternalToolManager().get_tool("pandoc")
    return bool(tool) and tool.check_installed()


# ---------- 6. CodeExtractor：目录树递归合并到单文件 ----------


def test_code_extractor_merges_only_requested_extensions(tmp_path):
    root = tmp_path / "src"
    (root / "sub").mkdir(parents=True)
    (root / "a.py").write_text("print(1)\n", encoding="utf-8")
    (root / "sub" / "b.c").write_text("int main(){}\n", encoding="utf-8")
    (root / "c.txt").write_text("IGNORED\n", encoding="utf-8")
    out = tmp_path / "merged.txt"

    events = []
    CodeExtractor().extract(
        str(root),
        [".py", ".c"],
        str(out),
        on_finished=lambda ok, msg: events.append((ok, msg)),
    )

    assert len(events) == 1, "on_finished 必须恰好一次"
    assert events[0][0] is True, f"载荷异常：{events}"

    text = out.read_text(encoding="utf-8", errors="replace")
    assert "print(1)" in text and "int main" in text, "两个 .py/.c 内容都应合入"
    assert "IGNORED" not in text, ".txt 不在 extensions 内，不应被合入"
    assert "=" * 50 in text and "File: " in text, "缺少分隔符契约"


def test_code_extractor_zero_match_reports_failure(tmp_path):
    root = tmp_path / "only_txt"
    root.mkdir()
    (root / "x.txt").write_text("n\n", encoding="utf-8")
    out = tmp_path / "out.txt"

    events = []
    CodeExtractor().extract(
        str(root), [".py"], str(out), on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert len(events) == 1
    assert events[0][0] is False, f"0 匹配必须报失败，实得：{events[0]}"
    assert "未找到匹配的文件" in events[0][1], f"失败需说明原因，实得：{events[0][1]}"


def test_code_extractor_zero_match_preserves_existing_output(tmp_path):
    root = tmp_path / "only_txt"
    root.mkdir()
    (root / "x.txt").write_text("n\n", encoding="utf-8")
    out = tmp_path / "out.txt"
    out.write_text("PRECIOUS USER CONTENT\n", encoding="utf-8")

    events = []
    CodeExtractor().extract(
        str(root), [".py"], str(out), on_finished=lambda ok, msg: events.append((ok, msg))
    )

    assert events[0][0] is False
    assert out.read_text(encoding="utf-8") == "PRECIOUS USER CONTENT\n", (
        "0 匹配不得截断用户已有的输出文件"
    )


def test_code_extract_rejects_empty_extensions(qapp, monkeypatch, tmp_path):
    import importlib

    mod = importlib.import_module("ui.interfaces.text.code_extract_interface")
    calls = []

    import ui.widgets.notifications as notif_mod

    class _Rec:
        @staticmethod
        def error(title, content="", **kwargs):
            calls.append(content)

        @staticmethod
        def success(title, content="", **kwargs):
            calls.append(content)

    monkeypatch.setattr(notif_mod, "InfoBar", _Rec)

    page = mod.CodeExtractInterface()
    root = tmp_path / "src"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    page.dir_edit.setText(str(root))
    page.ext_edit.setText("  ,  ")
    page.out_edit.setText(str(tmp_path / "out.txt"))

    page.start_extract()

    assert any("扩展名" in m for m in calls), f"空扩展名必须前置报错，实得：{calls}"
    assert page.thread is None, "空扩展名不得启动线程"
    page.deleteLater()


def _cleanup_qt_widget(qapp, widget):
    from PyQt6.QtCore import QEvent

    thread = getattr(widget, "thread", None)
    if thread is not None and thread.isRunning():
        thread.wait(5000)
    widget.close()
    widget.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def test_code_extract_batches_5000_logs_and_caps_blocks(qapp, qtbot, monkeypatch, tmp_path):
    """5,000 条日志必须通过定时器批处理写入，UI append 次数下降 >= 95%，保留末尾日志并遵守 2,000 块上限。"""
    import importlib
    import time
    import ui.widgets.notifications as notif_mod

    mod = importlib.import_module("ui.interfaces.text.code_extract_interface")
    notifications = []

    class _Rec:
        @staticmethod
        def error(title, content="", **kwargs):
            notifications.append(("error", content))

        @staticmethod
        def success(title, content="", **kwargs):
            notifications.append(("success", content))

    monkeypatch.setattr(notif_mod, "InfoBar", _Rec)

    page = mod.CodeExtractInterface()
    try:
        assert not hasattr(mod.CodeExtractInterface, "_log_bridged")
        assert page.log_text.document().maximumBlockCount() == 2000

        root = tmp_path / "src"
        root.mkdir()
        out = tmp_path / "merged.txt"
        total_logs = 5000

        def fake_extract(root_dir, exts, output_path, *, on_log=None, on_finished=None):
            for i in range(total_logs):
                if on_log:
                    on_log(f"处理: file_{i:04d}.py")
                # 周期性轻微让出时间片，模拟真实大目录提取并允许定时器触发多次批刷
                if i % 500 == 499:
                    time.sleep(0.025)
            if on_finished:
                on_finished(True, f"已合并 {total_logs} 个文件到 {output_path}")

        monkeypatch.setattr(page.extractor, "extract", fake_extract)

        append_calls = 0
        orig_append = page.log_text.append

        def spy_append(text):
            nonlocal append_calls
            append_calls += 1
            return orig_append(text)

        monkeypatch.setattr(page.log_text, "append", spy_append)

        page.dir_edit.setText(str(root))
        page.ext_edit.setText(".py")
        page.out_edit.setText(str(out))

        page.start_extract()
        qtbot.waitUntil(lambda: page.start_btn.isEnabled(), timeout=10000)

        assert not page._log_timer.isActive(), "完成后刷新定时器必须停止"
        assert notifications and notifications[-1][0] == "success", f"应触发成功通知：{notifications}"
        assert append_calls >= 1, "应至少刷新一次日志"
        reduction = 1.0 - (append_calls / total_logs)
        assert reduction >= 0.95, (
            f"TextEdit.append 调用次数应下降 >= 95%，实测 {append_calls}/{total_logs} ({reduction:.2%})"
        )

        text = page.log_text.toPlainText()
        assert f"处理: file_{total_logs - 1:04d}.py" in text, "完成后必须保留末尾日志行"
        assert f"处理: file_{total_logs - 2:04d}.py" in text, "完成后必须保留倒数第二条日志行"
        assert page.log_text.document().blockCount() <= 2000, (
            f"文档块数超限：{page.log_text.document().blockCount()}"
        )
    finally:
        _cleanup_qt_widget(qapp, page)


def test_code_extract_flushes_on_error_and_clears_stale_logs_on_rerun(qapp, qtbot, monkeypatch, tmp_path):
    """验证 thread.error 失败路径也会停止定时器并刷完残留日志，且重复运行不会残留旧日志。"""
    import importlib
    import ui.widgets.notifications as notif_mod

    mod = importlib.import_module("ui.interfaces.text.code_extract_interface")
    notifications = []

    class _Rec:
        @staticmethod
        def error(title, content="", **kwargs):
            notifications.append(("error", content))

        @staticmethod
        def success(title, content="", **kwargs):
            notifications.append(("success", content))

    monkeypatch.setattr(notif_mod, "InfoBar", _Rec)

    page = mod.CodeExtractInterface()
    try:
        root = tmp_path / "src"
        root.mkdir()
        out = tmp_path / "merged.txt"
        page.dir_edit.setText(str(root))
        page.ext_edit.setText(".py")
        page.out_edit.setText(str(out))

        # 第一次运行：在写入日志后抛出未捕获异常，走 WorkerThread.error -> on_finished(False, msg)
        def failing_extract(root_dir, exts, output_path, *, on_log=None, on_finished=None):
            if on_log:
                on_log("OLD_RUN_BEFORE_CRASH_1")
                on_log("OLD_RUN_BEFORE_CRASH_2")
            raise RuntimeError("boom during extract")

        monkeypatch.setattr(page.extractor, "extract", failing_extract)
        page.start_extract()
        qtbot.waitUntil(lambda: page.start_btn.isEnabled(), timeout=10000)

        assert not page._log_timer.isActive(), "异常完成后刷新定时器必须停止"
        assert notifications and notifications[-1] == ("error", "boom during extract")
        first_text = page.log_text.toPlainText()
        assert "OLD_RUN_BEFORE_CRASH_1" in first_text
        assert "OLD_RUN_BEFORE_CRASH_2" in first_text

        # 人为向待刷缓冲注入脏数据，验证第二次 start_extract 会同时清空 log_text 与 deque
        page._enqueue_log("STALE_BUFFERED_LINE")

        def second_extract(root_dir, exts, output_path, *, on_log=None, on_finished=None):
            if on_log:
                on_log("SECOND_RUN_LINE_1")
                on_log("SECOND_RUN_LINE_2")
            if on_finished:
                on_finished(True, "第二次提取完成")

        monkeypatch.setattr(page.extractor, "extract", second_extract)
        page.start_extract()
        qtbot.waitUntil(lambda: page.start_btn.isEnabled(), timeout=10000)

        assert not page._log_timer.isActive()
        assert notifications[-1] == ("success", "第二次提取完成")
        second_text = page.log_text.toPlainText()
        assert "OLD_RUN_BEFORE_CRASH_1" not in second_text, "重复运行不得残留上一次 UI 日志"
        assert "STALE_BUFFERED_LINE" not in second_text, "重复运行不得残留旧缓冲日志"
        assert "SECOND_RUN_LINE_1" in second_text
        assert "SECOND_RUN_LINE_2" in second_text
    finally:
        _cleanup_qt_widget(qapp, page)


# ---------- 7. TxtConverter：txt → PDF（fpdf2，纯 Python） ----------


def test_txt_to_pdf_produces_pdf(tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()  # 产品不自动建输出目录，fpdf 会抛异常并计入 fail
    src = tmp_path / "sample.txt"
    src.write_text("中文测试 English line\n第二行\n", encoding="utf-8")

    events = []
    TxtConverter().convert(
        [str(src)],
        output_dir=str(out_dir),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)], f"载荷异常：{events}"
    pdf = out_dir / "sample.pdf"
    assert pdf.exists(), "未产出 PDF"
    assert pdf.read_bytes()[:4] == b"%PDF", "魔数应为 %PDF"


def test_txt_to_pdf_reports_missing_output_dir(tmp_path):
    """负向：输出目录不存在必须计入失败，而不是静默产出到别处。"""
    src = tmp_path / "s.txt"
    src.write_text("x\n", encoding="utf-8")
    missing = tmp_path / "nope"

    events = []
    TxtConverter().convert(
        [str(src)],
        output_dir=str(missing),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(0, 1)], f"输出目录缺失应报 (0,1)：{events}"


def test_txt_to_pdf_batch_disjoint_cjk_subsets_isolated(tmp_path):
    """多文件互不相交 CJK 字符集：验证各 PDF 的 SubsetMap 与字体子集完全隔离，不缺失字形。"""
    from pypdf import PdfReader
    from core.features.text.font_finder import FontFinder

    if FontFinder.find_cjk_font() is None:
        pytest.skip("系统未找到可用 CJK 字体")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    samples = [
        ("doc1.txt", "春眠不觉晓"),
        ("doc2.txt", "处处闻啼鸟"),
        ("doc3.txt", "夜来风雨声"),
        ("doc4.txt", "花落知多少"),
    ]
    files = []
    for name, text in samples:
        p = tmp_path / name
        p.write_text(text + "\n", encoding="utf-8")
        files.append(str(p))

    events = []
    TxtConverter().convert(
        files,
        output_dir=str(out_dir),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(len(samples), 0)], f"载荷异常：{events}"

    all_texts = [text for _, text in samples]
    for name, expected_text in samples:
        pdf_path = out_dir / name.replace(".txt", ".pdf")
        assert pdf_path.exists(), f"未产出 PDF: {pdf_path}"
        assert pdf_path.read_bytes()[:4] == b"%PDF", "魔数应为 %PDF"

        reader = PdfReader(str(pdf_path))
        extracted = "".join(page.extract_text() or "" for page in reader.pages)
        for ch in expected_text:
            assert ch in extracted, f"{pdf_path.name} 缺失字符 {ch!r}，提取内容：{extracted!r}"
        for other_text in all_texts:
            if other_text != expected_text:
                for ch in other_text:
                    assert ch not in extracted, f"{pdf_path.name} 混入了其他文件字符 {ch!r}"


def test_txt_to_pdf_batch_parses_ttf_font_only_once(tmp_path, monkeypatch):
    """同一批次内 TTFFont.__init__ 仅调用一次；空批次跳过预加载。"""
    from fpdf.fonts import TTFFont
    from core.features.text.font_finder import FontFinder

    if FontFinder.find_cjk_font() is None:
        pytest.skip("系统未找到可用 CJK 字体")

    init_count = 0
    orig_init = TTFFont.__init__

    def spy_init(self, *args, **kwargs):
        nonlocal init_count
        init_count += 1
        return orig_init(self, *args, **kwargs)

    monkeypatch.setattr(TTFFont, "__init__", spy_init)

    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # 空批次不应触发字体预加载
    empty_events = []
    TxtConverter().convert(
        [],
        output_dir=str(out_dir),
        on_finished=lambda ok, fail: empty_events.append((ok, fail)),
    )
    assert empty_events == [(0, 0)]
    assert init_count == 0, f"空批次不应解析字体，实际调用次数：{init_count}"

    # 4 个文件同批转换仅应初始化 TTFFont 一次
    files = []
    for i in range(4):
        p = tmp_path / f"batch_{i}.txt"
        p.write_text(f"批次测试文档 {i}：山高月小，水落石出。\n", encoding="utf-8")
        files.append(str(p))

    events = []
    TxtConverter().convert(
        files,
        output_dir=str(out_dir),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(4, 0)], f"载荷异常：{events}"
    assert init_count == 1, f"同一批次内 TTFFont.__init__ 应仅调用一次，实际：{init_count}"


def test_txt_to_pdf_fallbacks_on_template_and_clone_errors(tmp_path, monkeypatch):
    """验证模板加载失败回退 Arial、克隆失败回退 pdf.add_font。"""
    import core.features.text.txt_converter as txt_mod
    from core.features.text.font_finder import FontFinder

    if FontFinder.find_cjk_font() is None:
        pytest.skip("系统未找到可用 CJK 字体")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    src = tmp_path / "ascii.txt"
    src.write_text("Hello fallback\n", encoding="utf-8")

    # 1. 克隆失败时安全回退至 pdf.add_font
    def boom_clone(*args, **kwargs):
        raise RuntimeError("mock clone failure")

    monkeypatch.setattr(txt_mod, "_attach_cloned_font", boom_clone)
    clone_events = []
    TxtConverter().convert(
        [str(src)],
        output_dir=str(out_dir),
        on_finished=lambda ok, fail: clone_events.append((ok, fail)),
    )
    assert clone_events == [(1, 0)], f"克隆失败应回退 add_font 并成功：{clone_events}"
    assert (out_dir / "ascii.pdf").read_bytes()[:4] == b"%PDF"

    # 2. 模板预加载失败时仅记一次日志并回退至 Arial
    def boom_template(*args, **kwargs):
        raise OSError("mock font read error")

    src2 = tmp_path / "ascii_2.txt"
    src2.write_text("Hello fallback 2\n", encoding="utf-8")
    monkeypatch.setattr(txt_mod, "_load_font_template", boom_template)
    logs, tpl_events = [], []
    TxtConverter().convert(
        [str(src), str(src2)],
        output_dir=str(out_dir),
        on_log=logs.append,
        on_finished=lambda ok, fail: tpl_events.append((ok, fail)),
    )
    assert tpl_events == [(2, 0)], f"模板失败应回退 Arial 并成功：{tpl_events}"
    fail_logs = [m for m in logs if "字体加载失败" in m]
    assert len(fail_logs) == 1, f"模板加载失败应仅记录一次日志，实得：{fail_logs}"


def test_txt_to_pdf_batch_benchmark_faster_than_uncached(tmp_path, monkeypatch):
    """可复现的性能对比基准：字体加载/注册阶段显著提速，端到端输出正确且 TTFFont.__init__ 仅调用 1 次。"""
    import time
    from fpdf import FPDF
    from fpdf.fonts import TTFFont
    from core.features.text.font_finder import FontFinder
    from core.features.text.txt_converter import _attach_cloned_font, _load_font_template

    font_info = FontFinder.find_cjk_font()
    if font_info is None:
        pytest.skip("系统未找到可用 CJK 字体")
    font_path, font_name = font_info
    font_key = font_name.lower()

    file_count = 10
    files = []
    for i in range(file_count):
        p = tmp_path / f"bench_{i}.txt"
        p.write_text(f"性能基准测试文档第 {i + 1} 份：落霞与孤鹜齐飞，秋水共长天一色。\n", encoding="utf-8")
        files.append(str(p))

    warmup_dir = tmp_path / "warmup"
    baseline_dir = tmp_path / "baseline"
    optimized_dir = tmp_path / "optimized"
    warmup_dir.mkdir()
    baseline_dir.mkdir()
    optimized_dir.mkdir()

    # 预热操作系统文件缓存与 fontTools/fpdf2 模块状态，降低 CI 虚拟化冷启动抖动
    warmup_pdf = FPDF()
    warmup_pdf.add_page()
    warmup_pdf.add_font(font_name, "", font_path)
    warmup_pdf.set_font(font_name, size=12)
    warmup_pdf.multi_cell(0, 10, text="预热\n")
    warmup_pdf.output(str(warmup_dir / "warmup.pdf"))

    # 1. 聚焦本次优化消除的字体加载/注册阶段：file_count 次 add_font vs 1 次模板加载 + file_count 次克隆挂载
    baseline_load_pdfs = []
    try:
        t_load_base = time.perf_counter()
        for _ in range(file_count):
            pdf = FPDF()
            pdf.add_font(font_name, "", font_path)
            baseline_load_pdfs.append(pdf)
        load_baseline_elapsed = time.perf_counter() - t_load_base
    finally:
        for pdf in baseline_load_pdfs:
            font = pdf.fonts.get(font_key)
            if font is not None and hasattr(font, "close"):
                font.close()

    optimized_load_pdfs = []
    try:
        t_load_opt = time.perf_counter()
        font_cache = _load_font_template(font_name, font_path)
        for _ in range(file_count):
            pdf = FPDF()
            _attach_cloned_font(pdf, font_cache)
            optimized_load_pdfs.append(pdf)
        load_optimized_elapsed = time.perf_counter() - t_load_opt
    finally:
        for pdf in optimized_load_pdfs:
            font = pdf.fonts.get(font_key)
            if font is not None and hasattr(font, "close"):
                font.close()

    load_speedup = (
        load_baseline_elapsed / load_optimized_elapsed
        if load_optimized_elapsed > 0
        else float("inf")
    )

    # 2. 端到端批处理基准与正确性 + TTFFont.__init__ 调用次数验证
    init_calls = 0
    orig_init = TTFFont.__init__

    def spy_init(self, *args, **kwargs):
        nonlocal init_calls
        init_calls += 1
        return orig_init(self, *args, **kwargs)

    monkeypatch.setattr(TTFFont, "__init__", spy_init)

    # 优化前基线：每个文件独立调用 pdf.add_font
    init_calls = 0
    t0 = time.perf_counter()
    for file_path in files:
        pdf = FPDF()
        pdf.add_page()
        pdf.add_font(font_name, "", font_path)
        pdf.set_font(font_name, size=12)
        with open(file_path, "r", encoding="utf-8") as f:
            pdf.multi_cell(0, 10, text=f.read())
        out_name = baseline_dir / (tmp_path.joinpath(file_path).stem + ".pdf")
        pdf.output(str(out_name))
    baseline_elapsed = time.perf_counter() - t0
    baseline_init_calls = init_calls

    # 优化后：TxtConverter.convert 按批次缓存模板并克隆 TTFFont
    init_calls = 0
    events = []
    t1 = time.perf_counter()
    TxtConverter().convert(
        files,
        output_dir=str(optimized_dir),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )
    optimized_elapsed = time.perf_counter() - t1
    optimized_init_calls = init_calls

    assert events == [(file_count, 0)], f"优化路径载荷异常：{events}"
    for i in range(file_count):
        assert (optimized_dir / f"bench_{i}.pdf").read_bytes()[:4] == b"%PDF"
    assert baseline_init_calls == file_count, (
        f"基线路径 TTFFont.__init__ 应调用 {file_count} 次，实际：{baseline_init_calls}"
    )
    assert optimized_init_calls == 1, (
        f"优化路径 TTFFont.__init__ 应从 {file_count} 次降至 1 次，实际：{optimized_init_calls}"
    )

    e2e_speedup = baseline_elapsed / optimized_elapsed if optimized_elapsed > 0 else float("inf")
    print(
        f"\n[TxtConverter font-load benchmark ({file_count} files)] "
        f"baseline={load_baseline_elapsed:.3f}s, optimized={load_optimized_elapsed:.3f}s, "
        f"speedup={load_speedup:.2f}x"
    )
    print(
        f"[TxtConverter e2e benchmark ({file_count} files)] "
        f"baseline={baseline_elapsed:.3f}s, optimized={optimized_elapsed:.3f}s, "
        f"speedup={e2e_speedup:.2f}x, ttf_init={baseline_init_calls}->{optimized_init_calls}"
    )
    assert load_optimized_elapsed < load_baseline_elapsed, (
        f"字体加载/注册阶段优化后 ({load_optimized_elapsed:.3f}s) "
        f"应快于逐文件 add_font 基线 ({load_baseline_elapsed:.3f}s)"
    )


# ---------- 8. PandocMarkdownToPdf：xelatex 缺失分支 ----------


def test_pandoc_pdf_reports_missing_pdf_engine(tmp_path):
    if shutil.which("xelatex"):
        pytest.skip("本机有 xelatex，本负向用例不适用")

    src = tmp_path / "doc.md"
    src.write_text("# 标题\n\n内容\n", encoding="utf-8")
    logs, events = [], []
    PandocMarkdownToPdf().convert_batch(
        [str(src)],
        output_dir=str(tmp_path),
        on_log=logs.append,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(0, 1)], f"缺 xelatex 应报 (0,1)：{events}"
    assert any("PDF 引擎" in m for m in logs), f"缺少引擎缺失日志：{logs}"
    assert not (tmp_path / "doc.pdf").exists(), "引擎缺失时不应产出文件"


def test_pandoc_pdf_reports_missing_pandoc(tmp_path, monkeypatch):
    """负向双保险：pandoc 缺席路径与 xelatex 缺席路径必须是不同日志。"""
    converter = PandocMarkdownToPdf()
    monkeypatch.setattr(converter, "is_available", lambda: False)

    src = tmp_path / "d.md"
    src.write_text("x\n", encoding="utf-8")
    logs, events = [], []
    converter.convert_batch(
        [str(src)],
        output_dir=str(tmp_path),
        on_log=logs.append,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(0, 1)], f"缺 pandoc 应报 (0,1)：{events}"
    assert any("Pandoc 未安装" in m for m in logs), f"日志：{logs}"


def test_pandoc_pdf_converts_markdown_when_engine_installed(tmp_path):
    if not shutil.which("xelatex") or not _has_pandoc():
        pytest.skip("xelatex/pandoc 缺失，正向用例不适用")

    src = tmp_path / "doc.md"
    src.write_text("# Title\n\nhello **world**\n", encoding="utf-8")
    events = []
    PandocMarkdownToPdf().convert_batch(
        [str(src)],
        output_dir=str(tmp_path),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(1, 0)], f"载荷异常：{events}"
    out = tmp_path / "doc.pdf"
    assert out.exists(), "未产出 pdf"
    assert out.read_bytes()[:4] == b"%PDF", "不是合法 PDF"


# ---------- 9. MarkdownConverter：pandoc 分支（此前只测了纯 Python 分支） ----------


def _convert_md(conv, src, out_dir, use_pandoc):
    events = []
    conv.convert_markdown_to_html(
        [str(src)],
        output_dir=str(out_dir),
        use_pandoc=use_pandoc,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )
    assert events == [(1, 0)], f"载荷异常（use_pandoc={use_pandoc}）：{events}"
    return (out_dir / "doc.html").read_text(encoding="utf-8", errors="replace")


def test_markdown_pandoc_branch_differs_from_basic(tmp_path):
    """两分支都产完整 HTML 且载荷都是 (1,0)——必须靠内容判别分支真的换了。

    实测判别标记（本机 pandoc 3.12.1）：
      basic  → 含 `<main id="main-content">` 与自定义 CSS `-apple-system`，无 pandoc 标记
      pandoc → 含 `<meta name="generator" content="pandoc ...">`、受信任应用 CSS 与统一 `<main id="main-content">` 骨架
    """
    if not _has_pandoc():
        pytest.skip("pandoc 缺失")

    src = tmp_path / "doc.md"
    src.write_text("# 标题\n\n正文 **粗体**\n\n```python\nprint(1)\n```\n", encoding="utf-8")

    basic_dir = tmp_path / "basic"
    pandoc_dir = tmp_path / "pandoc"
    basic_dir.mkdir()
    pandoc_dir.mkdir()

    converter = MarkdownConverter()
    basic_html = _convert_md(converter, src, basic_dir, use_pandoc=False)
    pandoc_html = _convert_md(converter, src, pandoc_dir, use_pandoc=True)

    assert "pandoc" not in basic_html, "basic 分支不应引入 pandoc 标记"
    assert "-apple-system" in basic_html, "basic 分支应含自定义 CSS 模板"
    assert '<main id="main-content">' in basic_html, "basic 分支应包含 build_html_document 的 <main id=\"main-content\"> 结构"

    assert 'content="pandoc' in pandoc_html, (
        f"pandoc 分支未走 pandoc，产出与 basic 同源：{pandoc_html[:200]!r}"
    )
    assert "-apple-system" in pandoc_html, "pandoc 分支应注入受信任的应用 CSS 样式表"
    assert '<main id="main-content">' in pandoc_html, "pandoc 分支应共享统一 HTML5 <main id=\"main-content\"> 文档骨架"


def test_markdown_pandoc_branch_reports_failure_when_binary_missing(tmp_path, monkeypatch):
    """负向：勾了 pandoc 但路径取不到时应计入 fail，而不是静默成功。"""
    converter = MarkdownConverter()
    monkeypatch.setattr(converter, "is_pandoc_available", lambda: True)
    monkeypatch.setattr(converter.pandoc_tool, "get_path", lambda: None)

    src = tmp_path / "x.md"
    src.write_text("x\n", encoding="utf-8")
    events = []
    converter.convert_markdown_to_html(
        [str(src)],
        output_dir=str(tmp_path),
        use_pandoc=True,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(0, 1)], f"pandoc 路径取不到应计入 fail：{events}"
