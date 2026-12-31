"""Pandoc 有界并行批处理执行器及三大 Pandoc 转换器回归与基准测试。"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core.features.office.word_converter import WordConverter
from core.features.text.markdown_converter import MarkdownConverter
from core.features.text.markdown_pdf_pandoc import PandocMarkdownToPdf
from core.utils import pandoc_batch
from core.utils.pandoc_batch import (
    DEFAULT_MAX_WORKERS,
    PandocCancelToken,
    allocate_isolated_media_dirs,
    allocate_output_paths,
    resolve_max_workers,
    run_pandoc_batch,
)


class _CountingPandocTool:
    """记录 check_installed 与 get_path 调用次数的 Pandoc 工具替身。"""

    def __init__(self, path: str | None = "/fake/pandoc", installed: bool = True):
        self._path = path
        self._installed = installed
        self.is_disabled = False
        self.check_calls = 0
        self.get_path_calls = 0

    def check_installed(self) -> bool:
        self.check_calls += 1
        return self._installed

    def get_path(self) -> str | None:
        self.get_path_calls += 1
        return self._path


def _install_fake_pandoc_subprocess(monkeypatch, helper_script: Path) -> None:
    """将 subprocess.Popen 重定向至真实 Python 子进程执行测试脚本（跨 Linux/Windows）。"""
    orig_popen = subprocess.Popen

    def _redirect_popen(cmd, *args, **kwargs):
        rewritten = [sys.executable, str(helper_script), *cmd[1:]]
        return orig_popen(rewritten, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _redirect_popen)


# ---------- 1. 纯 Python / 零 Qt 与并发数解析 ----------


def test_pandoc_batch_has_no_qt_imports():
    source_path = Path(__file__).resolve().parents[1] / "core" / "utils" / "pandoc_batch.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)

    assert not any("PyQt" in name or "PySide" in name or name.startswith("ui.") for name in imported), (
        f"core/utils/pandoc_batch.py 不得依赖 Qt/UI，实际导入：{imported}"
    )


def test_resolve_max_workers_defaults_and_validation(monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    assert resolve_max_workers(None) == DEFAULT_MAX_WORKERS == 4

    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    assert resolve_max_workers(None) == 2

    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert resolve_max_workers(None) == 1

    assert resolve_max_workers(1) == 1
    assert resolve_max_workers(6) == 6

    with pytest.raises(ValueError):
        resolve_max_workers(0)


def test_serial_fallback_skips_thread_pool_for_single_file_or_single_worker(monkeypatch):
    def _forbid_pool(*args, **kwargs):
        raise AssertionError("len(items) <= 1 或 max_workers == 1 时不应创建 ThreadPoolExecutor")

    monkeypatch.setattr(pandoc_batch, "ThreadPoolExecutor", _forbid_pool)

    progress_1, finished_1 = [], []
    res_1 = run_pandoc_batch(
        ["only.md"],
        lambda item, log, _tok: log(f"ok:{item}"),
        max_workers=4,
        on_progress=lambda c, t, m: progress_1.append((c, t, m)),
        on_finished=lambda s, f: finished_1.append((s, f)),
    )
    assert res_1 == (1, 0)
    assert finished_1 == [(1, 0)]
    assert progress_1[0][:2] == (0, 1)
    assert progress_1[-1] == (1, 1, "完成")

    progress_2, finished_2 = [], []
    res_2 = run_pandoc_batch(
        ["a.md", "b.md", "c.md"],
        lambda item, log, _tok: log(f"ok:{item}"),
        max_workers=1,
        on_progress=lambda c, t, m: progress_2.append((c, t, m)),
        on_finished=lambda s, f: finished_2.append((s, f)),
    )
    assert res_2 == (3, 0)
    assert finished_2 == [(3, 0)]
    assert progress_2[0][:2] == (0, 3)
    assert progress_2[-1] == (3, 3, "完成")


# ---------- 2. 前置依赖检查提升（每批仅探测一次） ----------


def test_pandoc_pdf_missing_engine_probes_once_and_fails_immediately(tmp_path, monkeypatch):
    files = []
    for i in range(5):
        p = tmp_path / f"doc_{i}.md"
        p.write_text(f"# Doc {i}\n", encoding="utf-8")
        files.append(str(p))

    which_calls = []

    def _fake_which(name):
        which_calls.append(name)
        return None

    monkeypatch.setattr(shutil, "which", _fake_which)

    def _forbid_popen(*args, **kwargs):
        raise AssertionError("缺失 PDF 引擎时不应启动任何子进程")

    monkeypatch.setattr(subprocess, "Popen", _forbid_popen)

    converter = PandocMarkdownToPdf()
    tool = _CountingPandocTool()
    converter.pandoc_tool = tool

    logs, events = [], []
    converter.convert_batch(
        files,
        output_dir=str(tmp_path),
        pdf_engine="xelatex",
        on_log=logs.append,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(0, 5)]
    assert which_calls == ["xelatex"], f"shutil.which 应仅调用一次，实际：{which_calls}"
    assert tool.get_path_calls == 1, f"get_path 应仅调用一次，实际：{tool.get_path_calls}"
    engine_logs = [m for m in logs if "PDF 引擎" in m]
    assert len(engine_logs) == 1, f"缺失引擎日志应仅记录一次，实际：{engine_logs}"


def test_pandoc_converters_hoist_get_path_once_per_batch(tmp_path, monkeypatch):
    helper = tmp_path / "fake_pandoc_ok.py"
    helper.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "out_path = args[args.index('-o') + 1]\n"
        "if out_path.endswith('.html'):\n"
        "    Path(out_path).write_text('<!DOCTYPE html><html><head><title>t</title></head><body><p>ok</p></body></html>', encoding='utf-8')\n"
        "else:\n"
        "    Path(out_path).write_bytes(b'%PDF-1.4\\n' if out_path.endswith('.pdf') else b'ok')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    md_files = []
    html_files = []
    docx_files = []
    for i in range(4):
        md = tmp_path / f"f_{i}.md"
        md.write_text(f"# doc {i}\n", encoding="utf-8")
        md_files.append(str(md))

        ht = tmp_path / f"f_{i}.html"
        ht.write_text(f"<p>doc {i}</p>\n", encoding="utf-8")
        html_files.append(str(ht))

        dx = tmp_path / f"f_{i}.docx"
        dx.write_bytes(b"PK\x03\x04")
        docx_files.append(str(dx))

    # 1) PandocMarkdownToPdf
    which_calls = []
    monkeypatch.setattr(shutil, "which", lambda name: (which_calls.append(name), "/usr/bin/xelatex")[1])
    pdf_conv = PandocMarkdownToPdf()
    pdf_tool = _CountingPandocTool()
    pdf_conv.pandoc_tool = pdf_tool
    pdf_out = tmp_path / "pdf_out"
    pdf_out.mkdir()
    pdf_events = []
    pdf_conv.convert_batch(
        md_files,
        output_dir=str(pdf_out),
        on_finished=lambda s, f: pdf_events.append((s, f)),
    )
    assert pdf_events == [(4, 0)]
    assert pdf_tool.get_path_calls == 1
    assert which_calls == ["xelatex"]

    # 2) WordConverter (docx -> md & md -> docx)
    word_conv = WordConverter()
    word_tool = _CountingPandocTool()
    word_conv.pandoc_tool = word_tool
    word_out = tmp_path / "word_out"
    word_out.mkdir()
    word_events = []
    word_conv.convert_docx_to_markdown(
        docx_files,
        output_dir=str(word_out),
        on_finished=lambda s, f: word_events.append((s, f)),
    )
    assert word_events == [(4, 0)]
    assert word_tool.get_path_calls == 1
    assert word_tool.check_calls == 1

    word_tool.get_path_calls = 0
    word_tool.check_calls = 0
    word_events.clear()
    word_conv.convert_markdown_to_docx(
        md_files,
        output_dir=str(word_out),
        on_finished=lambda s, f: word_events.append((s, f)),
    )
    assert word_events == [(4, 0)]
    assert word_tool.get_path_calls == 1
    assert word_tool.check_calls == 1

    # 3) MarkdownConverter (use_pandoc=True: md -> html & html -> md)
    md_conv = MarkdownConverter()
    md_tool = _CountingPandocTool()
    md_conv.pandoc_tool = md_tool
    md_out = tmp_path / "md_out"
    md_out.mkdir()
    md_events = []
    md_conv.convert_markdown_to_html(
        md_files,
        output_dir=str(md_out),
        use_pandoc=True,
        on_finished=lambda s, f: md_events.append((s, f)),
    )
    assert md_events == [(4, 0)]
    assert md_tool.get_path_calls == 1
    assert md_tool.check_calls == 1

    md_tool.get_path_calls = 0
    md_tool.check_calls = 0
    md_events.clear()
    md_conv.convert_html_to_markdown(
        html_files,
        output_dir=str(md_out),
        use_pandoc=True,
        on_finished=lambda s, f: md_events.append((s, f)),
    )
    assert md_events == [(4, 0)]
    assert md_tool.get_path_calls == 1
    assert md_tool.check_calls == 1


# ---------- 3. 协调线程回调安全与进度语义 ----------


def test_callbacks_run_on_coordinator_thread_with_progress_semantics(tmp_path, monkeypatch):
    helper = tmp_path / "fake_pandoc_mixed.py"
    helper.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "out_path = args[args.index('-o') + 1]\n"
        "in_path = args[-1]\n"
        "time.sleep(0.03)\n"
        "if 'bad' in Path(in_path).name:\n"
        "    sys.stderr.write('simulated pandoc failure')\n"
        "    sys.exit(1)\n"
        "Path(out_path).write_text('ok', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    files = []
    for name in ("a.md", "bad.md", "c.md", "d.md"):
        p = tmp_path / name
        p.write_text("# hi\n", encoding="utf-8")
        files.append(str(p))

    out_dir = tmp_path / "out"
    out_dir.mkdir()

    converter = WordConverter()
    converter.pandoc_tool = _CountingPandocTool()

    coordinator_tid = threading.get_ident()
    callback_tids: set[int] = set()
    logs: list[str] = []
    progress: list[tuple[int, int, str]] = []
    finished: list[tuple[int, int]] = []

    def _on_log(msg: str):
        callback_tids.add(threading.get_ident())
        logs.append(msg)

    def _on_progress(cur: int, total: int, msg: str):
        callback_tids.add(threading.get_ident())
        progress.append((cur, total, msg))

    def _on_finished(ok: int, fail: int):
        callback_tids.add(threading.get_ident())
        finished.append((ok, fail))

    converter.convert_markdown_to_docx(
        files,
        output_dir=str(out_dir),
        max_workers=3,
        on_log=_on_log,
        on_progress=_on_progress,
        on_finished=_on_finished,
    )

    assert callback_tids == {coordinator_tid}, f"所有回调必须在协调线程触发，实际：{callback_tids}"
    assert finished == [(3, 1)]
    assert progress[0][:2] == (0, 4)
    assert progress[-1] == (4, 4, "完成")
    assert [c for c, _, _ in progress] == [0, 1, 2, 3, 4]
    assert any("Pandoc Error: simulated pandoc failure" in m for m in logs)


# ---------- 4. 取消（stop()）终止活动子进程并取消排队任务 ----------


def test_stop_cancels_queued_files_and_terminates_active_subprocesses(tmp_path, monkeypatch):
    markers_dir = tmp_path / "markers"
    markers_dir.mkdir()

    helper = tmp_path / "fake_pandoc_sleep.py"
    helper.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "in_path = args[-1]\n"
        "marker_dir = Path(os.environ['PYTOOL_TEST_MARKER_DIR'])\n"
        "(marker_dir / (Path(in_path).stem + '.started')).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTOOL_TEST_MARKER_DIR", str(markers_dir))
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/xelatex")
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    files = []
    for i in range(6):
        p = tmp_path / f"slow_{i}.md"
        p.write_text(f"# slow {i}\n", encoding="utf-8")
        files.append(str(p))

    out_dir = tmp_path / "out"
    out_dir.mkdir()

    converter = PandocMarkdownToPdf()
    converter.pandoc_tool = _CountingPandocTool()

    logs: list[str] = []
    finished: list[tuple[int, int]] = []

    def _trigger_stop():
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if len(list(markers_dir.glob("*.started"))) >= 2:
                break
            time.sleep(0.02)
        converter.stop()

    stopper = threading.Thread(target=_trigger_stop, daemon=True)
    stopper.start()

    t0 = time.monotonic()
    converter.convert_batch(
        files,
        output_dir=str(out_dir),
        max_workers=2,
        on_log=logs.append,
        on_finished=lambda ok, fail: finished.append((ok, fail)),
    )
    elapsed = time.monotonic() - t0
    stopper.join(timeout=2.0)

    launched = list(markers_dir.glob("*.started"))
    assert elapsed < 10.0, f"stop() 后应在数秒内退出，实际耗时 {elapsed:.2f}s"
    assert len(launched) <= 2, f"排队中的未启动文件不应被执行，实际启动数：{len(launched)}"
    assert finished == [(0, 0)], f"on_finished 应恰好调用一次并返回已完成计数，实际：{finished}"
    assert any("任务停止" in m for m in logs), f"缺少任务停止日志：{logs}"


# ---------- 5. 多文件 DOCX→Markdown 媒体目录隔离 ----------


def test_allocate_isolated_media_dirs_disambiguates_duplicate_stems(tmp_path):
    out_dir = tmp_path / "out"
    paths = [
        str(out_dir / "report.md"),
        str(out_dir / "report.md"),
        str(out_dir / "report_2.md"),
        str(out_dir / "summary.md"),
    ]
    media_dirs = allocate_isolated_media_dirs(paths)
    assert len({os.path.normcase(p) for p in media_dirs}) == 4
    assert Path(media_dirs[0]).name == "report"
    assert Path(media_dirs[1]).name == "report_2"
    assert Path(media_dirs[2]).name == "report_2_2"
    assert Path(media_dirs[3]).name == "summary"
    for mdir in media_dirs:
        assert Path(mdir).resolve().parent == (out_dir / "media").resolve()


def test_word_converter_multi_file_docx_to_md_isolates_media_without_overwrites(tmp_path, monkeypatch):
    helper = tmp_path / "fake_pandoc_media.py"
    helper.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "in_path = Path(args[-1])\n"
        "media_arg = next(a for a in args if a.startswith('--extract-media='))\n"
        "media_dir = Path(media_arg.split('=', 1)[1])\n"
        "media_dir.mkdir(parents=True, exist_ok=True)\n"
        "(media_dir / 'image1.png').write_text(f'IMG:{in_path.parent.name}/{in_path.name}', encoding='utf-8')\n"
        "out_path.write_text(f'![img]({media_dir}/image1.png)\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_c = tmp_path / "dir_c"
    out_dir = tmp_path / "out"
    for d in (dir_a, dir_b, dir_c, out_dir):
        d.mkdir()

    # 故意包含两个不同目录的同名 report.docx
    f1 = dir_a / "report.docx"
    f2 = dir_b / "report.docx"
    f3 = dir_c / "summary.docx"
    for f in (f1, f2, f3):
        f.write_bytes(b"PK\x03\x04")

    converter = WordConverter()
    converter.pandoc_tool = _CountingPandocTool()

    events = []
    converter.convert_docx_to_markdown(
        [str(f1), str(f2), str(f3)],
        output_dir=str(out_dir),
        max_workers=3,
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )

    assert events == [(3, 0)]
    assert (out_dir / "report.md").exists()
    assert (out_dir / "report_2.md").exists()
    assert (out_dir / "summary.md").exists()
    assert "report" in (out_dir / "report.md").read_text(encoding="utf-8")
    assert "report_2" in (out_dir / "report_2.md").read_text(encoding="utf-8")
    img_report = out_dir / "media" / "report" / "image1.png"
    img_report_2 = out_dir / "media" / "report_2" / "image1.png"
    img_summary = out_dir / "media" / "summary" / "image1.png"
    assert img_report.exists()
    assert img_report_2.exists()
    assert img_summary.exists()

    contents = {
        img_report.read_text(encoding="utf-8"),
        img_report_2.read_text(encoding="utf-8"),
        img_summary.read_text(encoding="utf-8"),
    }
    assert contents == {
        "IMG:dir_a/report.docx",
        "IMG:dir_b/report.docx",
        "IMG:dir_c/summary.docx",
    }


def test_word_converter_single_file_preserves_default_media_dir(tmp_path, monkeypatch):
    captured_cmds: list[list[str]] = []
    orig_popen = subprocess.Popen

    helper = tmp_path / "fake_pandoc_single.py"
    helper.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "Path(args[args.index('-o') + 1]).write_text('# ok\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    def _capture_popen(cmd, *args, **kwargs):
        captured_cmds.append(list(cmd))
        return orig_popen([sys.executable, str(helper), *cmd[1:]], *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _capture_popen)

    src = tmp_path / "only.docx"
    src.write_bytes(b"PK\x03\x04")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    converter = WordConverter()
    converter.pandoc_tool = _CountingPandocTool()

    events = []
    converter.convert_docx_to_markdown(
        [str(src)],
        output_dir=str(out_dir),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )
    assert events == [(1, 0)]
    media_args = [arg for arg in captured_cmds[0] if arg.startswith("--extract-media=")]
    assert len(media_args) == 1
    assert Path(media_args[0].split("=", 1)[1]).resolve() == (out_dir / "media").resolve()


# ---------- 6. 多文件并行相对串行（max_workers=1）加速基准 ----------


def test_multi_file_pandoc_batch_parallel_speedup_over_serial(tmp_path, monkeypatch):
    if (os.cpu_count() or 1) < 2:
        pytest.skip("单核主机无法验证多核并行加速")

    helper = tmp_path / "fake_pandoc_bench.py"
    helper.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "in_path = Path(args[-1])\n"
        "time.sleep(0.18)\n"
        "out_path.write_text(f'converted:{in_path.name}', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    files = []
    for i in range(8):
        p = tmp_path / f"bench_{i}.md"
        p.write_text(f"# Bench {i}\n", encoding="utf-8")
        files.append(str(p))

    serial_dir = tmp_path / "serial"
    parallel_dir = tmp_path / "parallel"
    serial_dir.mkdir()
    parallel_dir.mkdir()

    converter = WordConverter()
    converter.pandoc_tool = _CountingPandocTool()

    serial_events = []
    t0 = time.perf_counter()
    converter.convert_markdown_to_docx(
        files,
        output_dir=str(serial_dir),
        max_workers=1,
        on_finished=lambda ok, fail: serial_events.append((ok, fail)),
    )
    serial_elapsed = time.perf_counter() - t0

    parallel_events = []
    t1 = time.perf_counter()
    converter.convert_markdown_to_docx(
        files,
        output_dir=str(parallel_dir),
        on_finished=lambda ok, fail: parallel_events.append((ok, fail)),
    )
    parallel_elapsed = time.perf_counter() - t1

    assert serial_events == [(8, 0)]
    assert parallel_events == [(8, 0)]
    for i in range(8):
        assert (parallel_dir / f"bench_{i}.docx").read_text(encoding="utf-8") == f"converted:bench_{i}.md"

    speedup = serial_elapsed / parallel_elapsed if parallel_elapsed > 0 else float("inf")
    print(
        f"\n[Pandoc batch benchmark (8 files, workers={resolve_max_workers()})] "
        f"serial={serial_elapsed:.3f}s, parallel={parallel_elapsed:.3f}s, speedup={speedup:.2f}x"
    )
    assert parallel_elapsed < serial_elapsed, (
        f"并行耗时 ({parallel_elapsed:.3f}s) 应低于串行基线 ({serial_elapsed:.3f}s)"
    )


def test_stop_preserves_finished_count_on_word_and_markdown_converters(tmp_path, monkeypatch):
    markers_dir = tmp_path / "partial_markers"
    markers_dir.mkdir()

    # fast_0 立即完成，其余文件写入 started 标记后睡眠 30s
    helper = tmp_path / "fake_pandoc_partial.py"
    helper.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "in_path = Path(args[-1])\n"
        "marker_dir = Path(os.environ['PYTOOL_PARTIAL_MARKER_DIR'])\n"
        "if 'fast_' in in_path.name:\n"
        "    if out_path.suffix == '.html':\n"
        "        out_path.write_text('<!DOCTYPE html><html><head><title>t</title></head><body><p>ok</p></body></html>', encoding='utf-8')\n"
        "    else:\n"
        "        out_path.write_text('ok', encoding='utf-8')\n"
        "    (marker_dir / (in_path.stem + '.done')).write_text('1', encoding='utf-8')\n"
        "else:\n"
        "    (marker_dir / (in_path.stem + '.started')).write_text(str(os.getpid()), encoding='utf-8')\n"
        "    time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTOOL_PARTIAL_MARKER_DIR", str(markers_dir))
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    files = []
    for name in ("fast_0.md", "slow_1.md", "slow_2.md", "slow_3.md", "slow_4.md"):
        p = tmp_path / name
        p.write_text(f"# {name}\n", encoding="utf-8")
        files.append(str(p))

    for label, make_conv in (
        ("word", lambda: WordConverter()),
        ("markdown", lambda: MarkdownConverter()),
    ):
        for old in markers_dir.iterdir():
            old.unlink()
        out_dir = tmp_path / f"out_{label}"
        out_dir.mkdir()

        conv = make_conv()
        conv.pandoc_tool = _CountingPandocTool()
        finished: list[tuple[int, int]] = []
        logs: list[str] = []

        def _stopper(c=conv):
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if (markers_dir / "fast_0.done").exists() and len(list(markers_dir.glob("*.started"))) >= 1:
                    break
                time.sleep(0.02)
            # 稍微等待 fast_0 的回调在协调线程落账
            time.sleep(0.05)
            c.stop()

        t = threading.Thread(target=_stopper, daemon=True)
        t.start()
        t0 = time.monotonic()
        if label == "word":
            conv.convert_markdown_to_docx(
                files,
                output_dir=str(out_dir),
                max_workers=2,
                on_log=logs.append,
                on_finished=lambda ok, fail: finished.append((ok, fail)),
            )
        else:
            conv.convert_markdown_to_html(
                files,
                output_dir=str(out_dir),
                use_pandoc=True,
                max_workers=2,
                on_log=logs.append,
                on_finished=lambda ok, fail: finished.append((ok, fail)),
            )
        elapsed = time.monotonic() - t0
        t.join(timeout=2.0)

        assert elapsed < 10.0, f"{label} stop() 超时：{elapsed:.2f}s"
        assert len(finished) == 1, f"{label} on_finished 必须恰好一次：{finished}"
        assert finished[0][1] == 0, f"{label} 被取消任务不得误计为失败：{finished}"
        assert finished[0][0] <= 1, f"{label} 仅已完成文件应计入成功：{finished}"
        assert len(list(markers_dir.glob("*.started"))) <= 2
        assert any("任务停止" in m for m in logs)


def test_markdown_converter_pure_python_path_remains_serial(tmp_path, monkeypatch):
    def _forbid_pandoc_batch(*args, **kwargs):
        raise AssertionError("use_pandoc=False 纯 Python 路径不得进入 run_pandoc_batch")

    monkeypatch.setattr(pandoc_batch, "run_pandoc_batch", _forbid_pandoc_batch)
    monkeypatch.setattr("core.features.text.markdown_converter.run_pandoc_batch", _forbid_pandoc_batch)

    files = []
    for i in range(3):
        p = tmp_path / f"pure_{i}.md"
        p.write_text(f"# Pure {i}\n", encoding="utf-8")
        files.append(str(p))

    out_dir = tmp_path / "pure_out"
    out_dir.mkdir()

    converter = MarkdownConverter()
    converter.pandoc_tool = _CountingPandocTool()

    events, progress = [], []
    converter.convert_markdown_to_html(
        files,
        output_dir=str(out_dir),
        use_pandoc=False,
        on_progress=lambda c, t, m: progress.append((c, t)),
        on_finished=lambda ok, fail: events.append((ok, fail)),
    )
    assert events == [(3, 0)]
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_empty_file_list_returns_zero_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/xelatex")

    pdf_conv = PandocMarkdownToPdf()
    pdf_conv.pandoc_tool = _CountingPandocTool()
    pdf_events = []
    pdf_conv.convert_batch(
        [],
        output_dir=str(tmp_path),
        on_finished=lambda ok, fail: pdf_events.append((ok, fail)),
    )
    assert pdf_events == [(0, 0)]

    word_conv = WordConverter()
    word_conv.pandoc_tool = _CountingPandocTool()
    word_events = []
    word_conv.convert_docx_to_markdown(
        [],
        output_dir=str(tmp_path),
        on_finished=lambda ok, fail: word_events.append((ok, fail)),
    )
    assert word_events == [(0, 0)]


# ---------- 7. 同名输出路径去重与防冲突 ----------


def test_allocate_output_paths_disambiguates_collisions_and_preserves_unique_names(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_c = tmp_path / "dir_c"
    dir_d = tmp_path / "dir_d"

    # 1) 单文件与唯一文件名保持原样
    single = allocate_output_paths([str(dir_a / "report.md")], str(out_dir), ".pdf")
    assert [Path(p).name for p in single] == ["report.pdf"]

    unique = allocate_output_paths(
        [str(dir_a / "alpha.md"), str(dir_b / "beta.md")],
        str(out_dir),
        ".pdf",
    )
    assert [Path(p).name for p in unique] == ["alpha.pdf", "beta.pdf"]

    # 2) 不同子目录同名文件输出到同一 output_dir 时依次消歧
    colliding = allocate_output_paths(
        [
            str(dir_a / "report.md"),
            str(dir_b / "report.md"),
            str(dir_c / "report_2.md"),
            str(dir_d / "summary.md"),
        ],
        str(out_dir),
        ".pdf",
    )
    assert [Path(p).name for p in colliding] == [
        "report.pdf",
        "report_2.pdf",
        "report_2_2.pdf",
        "summary.pdf",
    ]
    assert len({os.path.normcase(p) for p in colliding}) == 4

    # 3) output_dir=None 输出到各自源文件目录时互不冲突，保持原名
    in_place = allocate_output_paths(
        [str(dir_a / "report.md"), str(dir_b / "report.md")],
        None,
        ".pdf",
    )
    assert Path(in_place[0]) == dir_a / "report.pdf"
    assert Path(in_place[1]) == dir_b / "report.pdf"

    # 4) 模拟 Windows 大小写不敏感路径判重（os.path.normcase）
    monkeypatch.setattr(os.path, "normcase", str.lower)
    case_colliding = allocate_output_paths(
        [str(dir_a / "Report.md"), str(dir_b / "report.md")],
        str(out_dir),
        ".pdf",
    )
    assert [Path(p).name for p in case_colliding] == ["Report.pdf", "report_2.pdf"]
    assert len({p.lower() for p in case_colliding}) == 2


def test_same_basename_parallel_batches_produce_distinct_outputs_without_overwrite(tmp_path, monkeypatch):
    helper = tmp_path / "fake_pandoc_distinct.py"
    helper.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "in_path = Path(args[-1])\n"
        "time.sleep(0.02)\n"
        "tag = f'{in_path.parent.name}/{in_path.name}'\n"
        "media_args = [a for a in args if a.startswith('--extract-media=')]\n"
        "if media_args:\n"
        "    media_dir = Path(media_args[0].split('=', 1)[1])\n"
        "    media_dir.mkdir(parents=True, exist_ok=True)\n"
        "    (media_dir / 'image1.png').write_text(f'MEDIA:{tag}', encoding='utf-8')\n"
        "if out_path.suffix == '.html':\n"
        "    out_path.write_text(\n"
        "        f'<!DOCTYPE html><html><head><title>t</title></head><body><p>{tag}</p></body></html>',\n"
        "        encoding='utf-8',\n"
        "    )\n"
        "else:\n"
        "    out_path.write_text(f'OUT:{tag}', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/xelatex")

    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_c = tmp_path / "dir_c"
    for d in (dir_a, dir_b, dir_c):
        d.mkdir()

    md_a = dir_a / "report.md"
    md_b = dir_b / "report.md"
    md_c = dir_c / "unique.md"
    for f in (md_a, md_b, md_c):
        f.write_text("# doc\n", encoding="utf-8")

    html_a = dir_a / "page.html"
    html_b = dir_b / "page.html"
    html_c = dir_c / "index.html"
    for f in (html_a, html_b, html_c):
        f.write_text("<p>hi</p>\n", encoding="utf-8")

    docx_a = dir_a / "report.docx"
    docx_b = dir_b / "report.docx"
    docx_c = dir_c / "unique.docx"
    for f in (docx_a, docx_b, docx_c):
        f.write_bytes(b"PK\x03\x04")

    # 1) PandocMarkdownToPdf
    pdf_out = tmp_path / "pdf_out"
    pdf_out.mkdir()
    pdf_conv = PandocMarkdownToPdf()
    pdf_conv.pandoc_tool = _CountingPandocTool()
    pdf_events = []
    pdf_conv.convert_batch(
        [str(md_a), str(md_b), str(md_c)],
        output_dir=str(pdf_out),
        max_workers=3,
        on_finished=lambda ok, fail: pdf_events.append((ok, fail)),
    )
    assert pdf_events == [(3, 0)]
    assert (pdf_out / "report.pdf").read_text(encoding="utf-8") == "OUT:dir_a/report.md"
    assert (pdf_out / "report_2.pdf").read_text(encoding="utf-8") == "OUT:dir_b/report.md"
    assert (pdf_out / "unique.pdf").read_text(encoding="utf-8") == "OUT:dir_c/unique.md"

    # 2) WordConverter.convert_docx_to_markdown (输出文件与隔离媒体目录 stem 对齐)
    docx_md_out = tmp_path / "docx_md_out"
    docx_md_out.mkdir()
    word_conv = WordConverter()
    word_conv.pandoc_tool = _CountingPandocTool()
    word_events = []
    word_conv.convert_docx_to_markdown(
        [str(docx_a), str(docx_b), str(docx_c)],
        output_dir=str(docx_md_out),
        max_workers=3,
        on_finished=lambda ok, fail: word_events.append((ok, fail)),
    )
    assert word_events == [(3, 0)]
    assert (docx_md_out / "report.md").read_text(encoding="utf-8") == "OUT:dir_a/report.docx"
    assert (docx_md_out / "report_2.md").read_text(encoding="utf-8") == "OUT:dir_b/report.docx"
    assert (docx_md_out / "unique.md").read_text(encoding="utf-8") == "OUT:dir_c/unique.docx"
    assert (docx_md_out / "media" / "report" / "image1.png").read_text(encoding="utf-8") == "MEDIA:dir_a/report.docx"
    assert (docx_md_out / "media" / "report_2" / "image1.png").read_text(encoding="utf-8") == "MEDIA:dir_b/report.docx"
    assert (docx_md_out / "media" / "unique" / "image1.png").read_text(encoding="utf-8") == "MEDIA:dir_c/unique.docx"

    # 3) WordConverter.convert_markdown_to_docx
    md_docx_out = tmp_path / "md_docx_out"
    md_docx_out.mkdir()
    word_events.clear()
    word_conv.convert_markdown_to_docx(
        [str(md_a), str(md_b), str(md_c)],
        output_dir=str(md_docx_out),
        max_workers=3,
        on_finished=lambda ok, fail: word_events.append((ok, fail)),
    )
    assert word_events == [(3, 0)]
    assert (md_docx_out / "report.docx").read_text(encoding="utf-8") == "OUT:dir_a/report.md"
    assert (md_docx_out / "report_2.docx").read_text(encoding="utf-8") == "OUT:dir_b/report.md"
    assert (md_docx_out / "unique.docx").read_text(encoding="utf-8") == "OUT:dir_c/unique.md"

    # 4) MarkdownConverter (use_pandoc=True: md -> html & html -> md)
    md_html_out = tmp_path / "md_html_out"
    md_html_out.mkdir()
    md_conv = MarkdownConverter()
    md_conv.pandoc_tool = _CountingPandocTool()
    md_events = []
    md_conv.convert_markdown_to_html(
        [str(md_a), str(md_b), str(md_c)],
        output_dir=str(md_html_out),
        use_pandoc=True,
        max_workers=3,
        on_finished=lambda ok, fail: md_events.append((ok, fail)),
    )
    assert md_events == [(3, 0)]
    assert "dir_a/report.md" in (md_html_out / "report.html").read_text(encoding="utf-8")
    assert "dir_b/report.md" in (md_html_out / "report_2.html").read_text(encoding="utf-8")
    assert "dir_c/unique.md" in (md_html_out / "unique.html").read_text(encoding="utf-8")

    html_md_out = tmp_path / "html_md_out"
    html_md_out.mkdir()
    md_events.clear()
    md_conv.convert_html_to_markdown(
        [str(html_a), str(html_b), str(html_c)],
        output_dir=str(html_md_out),
        use_pandoc=True,
        max_workers=3,
        on_finished=lambda ok, fail: md_events.append((ok, fail)),
    )
    assert md_events == [(3, 0)]
    assert (html_md_out / "page.md").read_text(encoding="utf-8") == "OUT:dir_a/page.html"
    assert (html_md_out / "page_2.md").read_text(encoding="utf-8") == "OUT:dir_b/page.html"
    assert (html_md_out / "index.md").read_text(encoding="utf-8") == "OUT:dir_c/index.html"

    # 5) 单文件输出名保持不变
    single_out = tmp_path / "single_out"
    single_out.mkdir()
    single_events = []
    pdf_conv.convert_batch(
        [str(md_a)],
        output_dir=str(single_out),
        on_finished=lambda ok, fail: single_events.append((ok, fail)),
    )
    assert single_events == [(1, 0)]
    assert [p.name for p in single_out.iterdir()] == ["report.pdf"]


# ---------- 8. cancel() / stop() 非阻塞（UI 线程安全） ----------


def test_cancel_token_returns_non_blockingly_and_escalates_stubborn_procs():
    class _StubbornProc:
        def __init__(self) -> None:
            self._killed = threading.Event()
            self.terminate_calls = 0
            self.kill_calls = 0

        def poll(self):
            return -9 if self._killed.is_set() else None

        def terminate(self):
            self.terminate_calls += 1

        def kill(self):
            self.kill_calls += 1
            self._killed.set()

        def wait(self, timeout=None):
            if self._killed.wait(timeout=timeout):
                return -9
            raise subprocess.TimeoutExpired(cmd="stub", timeout=timeout or 0.0)

    token = PandocCancelToken(grace_seconds=0.25, kill_wait_seconds=1.0)
    procs = [_StubbornProc() for _ in range(4)]
    for p in procs:
        assert token.register(p) is True

    t0 = time.monotonic()
    token.cancel()
    cancel_elapsed = time.monotonic() - t0

    assert token.is_cancelled() is True
    assert cancel_elapsed < 0.15, f"cancel() 不得阻塞调用线程，实际耗时 {cancel_elapsed:.3f}s"

    # 重复调用 cancel() 同样保持幂等与非阻塞
    t1 = time.monotonic()
    token.cancel()
    assert (time.monotonic() - t1) < 0.15

    # 后台守护线程应在宽限期后升级为 kill() 并终止全部顽固子进程
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if all(p.poll() is not None for p in procs):
            break
        time.sleep(0.02)

    for p in procs:
        assert p.terminate_calls == 1
        assert p.kill_calls == 1
        assert p.poll() == -9


def test_stop_returns_promptly_when_subprocess_ignores_sigterm(tmp_path, monkeypatch):
    markers_dir = tmp_path / "sigterm_markers"
    markers_dir.mkdir()

    helper = tmp_path / "fake_pandoc_ignore_sigterm.py"
    helper.write_text(
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        "if hasattr(signal, 'SIGTERM'):\n"
        "    try:\n"
        "        signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    except (OSError, ValueError):\n"
        "        pass\n"
        "args = sys.argv[1:]\n"
        "in_path = args[-1]\n"
        "marker_dir = Path(os.environ['PYTOOL_SIGTERM_MARKER_DIR'])\n"
        "(marker_dir / (Path(in_path).stem + '.ready')).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTOOL_SIGTERM_MARKER_DIR", str(markers_dir))
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/xelatex")
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    files = []
    for i in range(4):
        p = tmp_path / f"stubborn_{i}.md"
        p.write_text(f"# stubborn {i}\n", encoding="utf-8")
        files.append(str(p))

    out_dir = tmp_path / "out"
    out_dir.mkdir()

    converter = PandocMarkdownToPdf()
    converter.pandoc_tool = _CountingPandocTool()

    logs: list[str] = []
    finished: list[tuple[int, int]] = []
    stop_durations: list[float] = []

    def _trigger_stop():
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if len(list(markers_dir.glob("*.ready"))) >= 2:
                break
            time.sleep(0.02)
        t_stop = time.monotonic()
        converter.stop()
        stop_durations.append(time.monotonic() - t_stop)

    stopper = threading.Thread(target=_trigger_stop, daemon=True)
    stopper.start()

    t0 = time.monotonic()
    converter.convert_batch(
        files,
        output_dir=str(out_dir),
        max_workers=2,
        on_log=logs.append,
        on_finished=lambda ok, fail: finished.append((ok, fail)),
    )
    batch_elapsed = time.monotonic() - t0
    stopper.join(timeout=2.0)

    assert len(stop_durations) == 1
    assert stop_durations[0] < 0.25, (
        f"stop() 应立即返回而非阻塞等待子进程宽限期/强杀，实际耗时 {stop_durations[0]:.3f}s"
    )
    assert batch_elapsed < 10.0, f"批处理应在强杀顽固子进程后尽快结束，实际耗时 {batch_elapsed:.2f}s"
    assert finished == [(0, 0)]
    assert any("任务停止" in m for m in logs)


# ---------- 9. PandocPlugin 单次探测与 MarkdownToPdf 有界并行批处理 ----------


class _SimplePluginManager:
    """仅提供 get_preferred_plugin 契约的轻量插件管理器替身。"""

    def __init__(self, plugin):
        self._plugin = plugin
        self.preferred_calls = 0

    def get_preferred_plugin(self, capability: str, config=None):
        self.preferred_calls += 1
        if capability != "markdown_to_pdf" or self._plugin is None:
            return None
        if getattr(self._plugin, "is_available", True):
            return self._plugin
        return None


def _install_fake_container_tool(monkeypatch, tool) -> None:
    import types

    class _FakeToolManager:
        def get_tool(self, name: str):
            return tool if name == "pandoc" else None

    class _FakeAppContainer:
        external_tool_manager = _FakeToolManager()

    fake_mod = types.ModuleType("app.container")
    fake_mod.AppContainer = _FakeAppContainer
    monkeypatch.setitem(sys.modules, "app.container", fake_mod)


class _CountingPluginTool:
    """不实现 get_status_info，直接统计 tool.is_available 与 get_executable_path 调用次数。"""

    name = "pandoc"

    def __init__(self, *, available: bool = True, exe_path: str = "/fake/pandoc"):
        self._available = available
        self._exe_path = exe_path
        self.is_available_calls = 0
        self.get_executable_path_calls = 0
        self.get_version_calls = 0

    def is_available(self) -> bool:
        self.is_available_calls += 1
        return self._available

    def get_executable_path(self) -> str:
        self.get_executable_path_calls += 1
        return self._exe_path

    def get_version(self) -> str:
        self.get_version_calls += 1
        return "3.1.0"


def test_pandoc_plugin_resolve_pdf_runtime_priority_and_single_probe(monkeypatch):
    from core.plugins.pandoc_plugin import PandocPdfResolution, PandocPlugin

    # 1) 按 xelatex > pdflatex > wkhtmltopdf 优先级探测
    for available_engines, expected_engine, expected_which in (
        ({"xelatex", "pdflatex", "wkhtmltopdf"}, "xelatex", ["xelatex"]),
        ({"pdflatex", "wkhtmltopdf"}, "pdflatex", ["xelatex", "pdflatex"]),
        ({"wkhtmltopdf"}, "wkhtmltopdf", ["xelatex", "pdflatex", "wkhtmltopdf"]),
        (set(), None, ["xelatex", "pdflatex", "wkhtmltopdf"]),
    ):
        tool = _CountingPluginTool(available=True, exe_path="/opt/pandoc")
        _install_fake_container_tool(monkeypatch, tool)
        which_calls: list[str] = []
        monkeypatch.setattr(
            shutil,
            "which",
            lambda name, avail=available_engines, calls=which_calls: (
                calls.append(name),
                f"/usr/bin/{name}" if name in avail else None,
            )[1],
        )

        plugin = PandocPlugin()
        res = plugin.resolve_pdf_runtime()
        assert res == PandocPdfResolution(
            available=True,
            pandoc_exe="/opt/pandoc",
            pdf_engine=expected_engine,
        )
        assert res.ready is (expected_engine is not None)
        assert tool.is_available_calls == 1
        assert tool.get_executable_path_calls == 1
        assert which_calls == expected_which

    # 2) Pandoc 不可用时立即返回，不触发路径查找或 PATH 扫描
    tool_missing = _CountingPluginTool(available=False)
    _install_fake_container_tool(monkeypatch, tool_missing)
    which_calls = []
    monkeypatch.setattr(shutil, "which", lambda name: (which_calls.append(name), "/usr/bin/xelatex")[1])

    plugin_missing = PandocPlugin()
    res_missing = plugin_missing.resolve_pdf_runtime()
    assert res_missing == PandocPdfResolution(available=False, pandoc_exe=None, pdf_engine=None)
    assert res_missing.ready is False
    assert tool_missing.is_available_calls == 1
    assert tool_missing.get_executable_path_calls == 0
    assert which_calls == []


def test_pandoc_plugin_convert_preresolved_skips_probes_and_preserves_cli_args(monkeypatch, tmp_path):
    from core.plugins.pandoc_plugin import PandocPlugin

    tool = _CountingPluginTool(available=True, exe_path="/opt/pandoc")
    _install_fake_container_tool(monkeypatch, tool)
    which_calls: list[str] = []
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: (which_calls.append(name), "/usr/bin/xelatex" if name == "xelatex" else None)[1],
    )

    recorded_cmds: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        out_path = cmd[cmd.index("-o") + 1]
        Path(out_path).write_bytes(b"%PDF-1.4\n")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    plugin = PandocPlugin()
    for engine, expected_tail in (
        ("xelatex", ["--pdf-engine=xelatex", "-V", "CJKmainfont=Microsoft YaHei"]),
        ("pdflatex", []),
        ("wkhtmltopdf", ["--pdf-engine=wkhtmltopdf"]),
    ):
        out = tmp_path / f"out_{engine}.pdf"
        ok = plugin.convert(
            "# Hello",
            output_format="pdf",
            output_path=str(out),
            pandoc_exe="/pre/pandoc",
            pdf_engine=engine,
            skip_availability_check=True,
        )
        assert ok is True
        cmd = recorded_cmds[-1]
        assert cmd[:5] == ["/pre/pandoc", "-f", "markdown", "-t", "pdf"]
        assert cmd[5:-2] == expected_tail
        assert cmd[-2:] == ["-o", str(out)]

    # 预解析调用不得触发任何探测
    assert tool.is_available_calls == 0
    assert tool.get_executable_path_calls == 0
    assert which_calls == []

    # 单文件兼容调用（不传预解析参数）仍正常探测并生成相同参数
    out_single = tmp_path / "single.pdf"
    assert plugin.convert("# Single", output_format="pdf", output_path=str(out_single)) is True
    assert tool.is_available_calls == 1
    assert which_calls == ["xelatex"]
    assert "--pdf-engine=xelatex" in recorded_cmds[-1]
    assert "-V" in recorded_cmds[-1]
    assert "CJKmainfont=Microsoft YaHei" in recorded_cmds[-1]


def test_markdown_to_pdf_serial_fallback_for_single_file_and_max_workers_one(tmp_path, monkeypatch):
    from core.features.text.markdown_to_pdf import MarkdownToPdf
    from core.plugins.pandoc_plugin import PandocPlugin

    helper = tmp_path / "fake_pandoc_stdin.py"
    helper.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "data = sys.stdin.read()\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "out_path.write_text('PDF:' + data.strip(), encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    tool = _CountingPluginTool(available=True, exe_path="/fake/pandoc")
    _install_fake_container_tool(monkeypatch, tool)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/xelatex" if name == "xelatex" else None)

    def _forbid_pool(*args, **kwargs):
        raise AssertionError("单文件或 max_workers == 1 时不应创建 ThreadPoolExecutor")

    monkeypatch.setattr(pandoc_batch, "ThreadPoolExecutor", _forbid_pool)

    files = []
    for i in range(3):
        p = tmp_path / f"doc_{i}.md"
        p.write_text(f"# Doc {i}\n", encoding="utf-8")
        files.append(str(p))

    out_single = tmp_path / "out_single"
    conv = MarkdownToPdf(_SimplePluginManager(PandocPlugin()))
    res_single = conv.convert([files[0]], str(out_single), max_workers=4)
    assert res_single.ok is True
    assert conv.engine == "pandoc"
    assert res_single.outputs == (str(out_single / "doc_0.pdf"),)
    assert res_single.succeeded == 1
    assert res_single.failed == 0

    out_serial = tmp_path / "out_serial"
    res_serial = conv.convert(files, str(out_serial), max_workers=1)
    assert res_serial.ok is True
    assert res_serial.outputs == tuple(str(out_serial / f"doc_{i}.pdf") for i in range(3))
    assert res_serial.succeeded == 3
    assert res_serial.failed == 0


def test_markdown_to_pdf_parallel_deterministic_order_and_coordinator_callbacks(tmp_path, monkeypatch):
    from core.features.text.markdown_to_pdf import MarkdownToPdf
    from core.plugins.pandoc_plugin import PandocPlugin

    # 靠前的文件故意更慢，验证输出顺序仍严格按输入顺序收集
    helper = tmp_path / "fake_pandoc_order.py"
    helper.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "data = sys.stdin.read()\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "idx = int(out_path.stem.split('_')[-1])\n"
        "time.sleep(0.015 * (6 - idx))\n"
        "if 'FAIL_ME' in data:\n"
        "    sys.stderr.write('simulated error\\n')\n"
        "    sys.exit(1)\n"
        "out_path.write_text(f'PDF:{idx}:{data.strip()}', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    tool = _CountingPluginTool(available=True, exe_path="/fake/pandoc")
    _install_fake_container_tool(monkeypatch, tool)
    which_calls: list[str] = []
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: (which_calls.append(name), "/usr/bin/xelatex" if name == "xelatex" else None)[1],
    )

    files = []
    for i in range(6):
        p = tmp_path / f"item_{i}.md"
        p.write_text("FAIL_ME\n" if i == 3 else f"# Item {i}\n", encoding="utf-8")
        files.append(str(p))

    out_dir = tmp_path / "out_parallel"
    coord_tid = threading.get_ident()
    log_tids: set[int] = set()
    progress_tids: set[int] = set()
    logs: list[str] = []
    progress: list[tuple[int, int, str]] = []

    def _on_log(msg: str) -> None:
        log_tids.add(threading.get_ident())
        logs.append(msg)

    def _on_progress(cur: int, tot: int, msg: str) -> None:
        progress_tids.add(threading.get_ident())
        progress.append((cur, tot, msg))

    pm = _SimplePluginManager(PandocPlugin())
    conv = MarkdownToPdf(pm)
    res = conv.convert(
        files,
        str(out_dir),
        max_workers=4,
        on_log=_on_log,
        on_progress=_on_progress,
    )

    assert conv.engine == "pandoc"
    assert res.status.value == "failed"
    assert res.succeeded == 5
    assert res.failed == 1
    assert res.outputs == tuple(str(out_dir / f"item_{i}.pdf") for i in (0, 1, 2, 4, 5))
    assert log_tids == {coord_tid}, "on_log 回调必须全部在协调线程触发"
    assert progress_tids == {coord_tid}, "on_progress 回调必须全部在协调线程触发"
    assert progress[0][:2] == (0, 6)
    assert progress[-1] == (6, 6, "完成")
    assert pm.preferred_calls == 1
    assert tool.is_available_calls == 1
    assert tool.get_executable_path_calls == 1
    assert which_calls == ["xelatex"]


def test_markdown_to_pdf_custom_plugin_dispatch_preserved(tmp_path):
    from core.features.text.markdown_to_pdf import MarkdownToPdf

    class _CustomPdfPlugin:
        display_name = "Custom PDF Plugin"
        is_available = True
        has_pdf_engine = True

        def __init__(self):
            self.calls: list[tuple[str, str]] = []

        def convert(self, content: str, output_format: str = "pdf", output_path: str = None):
            assert output_format == "pdf"
            Path(output_path).write_text("CUSTOM:" + content.strip(), encoding="utf-8")
            self.calls.append((content.strip(), output_path))
            return True

    files = []
    for i in range(3):
        p = tmp_path / f"c_{i}.md"
        p.write_text(f"hello {i}\n", encoding="utf-8")
        files.append(str(p))

    custom = _CustomPdfPlugin()
    conv = MarkdownToPdf(_SimplePluginManager(custom))
    res = conv.convert(files, str(tmp_path / "custom_out"), max_workers=2)

    assert res.ok is True
    assert conv.engine == "pandoc"
    assert res.succeeded == 3
    assert res.failed == 0
    assert res.outputs == tuple(str(tmp_path / "custom_out" / f"c_{i}.pdf") for i in range(3))
    assert len(custom.calls) == 3


def test_markdown_to_pdf_mid_batch_cancellation_returns_cancelled_without_orphans(tmp_path, monkeypatch):
    from core.features.text.markdown_to_pdf import MarkdownToPdf
    from core.plugins.pandoc_plugin import PandocPlugin

    markers_dir = tmp_path / "md_cancel_markers"
    markers_dir.mkdir()

    helper = tmp_path / "fake_pandoc_cancel_md.py"
    helper.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "data = sys.stdin.read()\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "marker_dir = Path(os.environ['PYTOOL_MD_CANCEL_MARKER_DIR'])\n"
        "if 'FAST' in data:\n"
        "    out_path.write_text('PDF:FAST', encoding='utf-8')\n"
        "else:\n"
        "    tmp_marker = marker_dir / (out_path.stem + '.started.tmp')\n"
        "    final_marker = marker_dir / (out_path.stem + '.started')\n"
        "    tmp_marker.write_text(str(os.getpid()), encoding='utf-8')\n"
        "    os.replace(tmp_marker, final_marker)\n"
        "    time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTOOL_MD_CANCEL_MARKER_DIR", str(markers_dir))
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    tool = _CountingPluginTool(available=True, exe_path="/fake/pandoc")
    _install_fake_container_tool(monkeypatch, tool)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/xelatex" if name == "xelatex" else None)

    files = []
    for i in range(6):
        p = tmp_path / f"f_{i}.md"
        p.write_text("FAST\n" if i == 0 else f"SLOW {i}\n", encoding="utf-8")
        files.append(str(p))

    out_dir = tmp_path / "cancel_out"
    conv = MarkdownToPdf(_SimplePluginManager(PandocPlugin()))
    first_done = threading.Event()

    def _on_log(msg: str) -> None:
        if "f_0.pdf" in msg and "成功" in msg:
            first_done.set()

    def _trigger_stop():
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if first_done.is_set() and len(list(markers_dir.glob("*.started"))) >= 1:
                break
            time.sleep(0.02)
        conv.stop()

    stopper = threading.Thread(target=_trigger_stop, daemon=True)
    stopper.start()

    t0 = time.monotonic()
    res = conv.convert(files, str(out_dir), max_workers=2, on_log=_on_log)
    elapsed = time.monotonic() - t0
    stopper.join(timeout=2.0)

    assert elapsed < 10.0, f"取消后批处理应尽快返回，实际耗时 {elapsed:.2f}s"
    assert res.status.value == "cancelled"
    assert res.outputs == (str(out_dir / "f_0.pdf"),)
    assert res.succeeded == 1
    assert res.failed == 0

    # 验证所有已启动的慢子进程均已退出，无孤儿进程残留
    started_pids = [
        int(text)
        for p in markers_dir.glob("*.started")
        if (text := p.read_text(encoding="utf-8").strip())
    ]
    assert len(started_pids) >= 1
    if os.name != "nt":
        for pid in started_pids:
            alive = True
            for _ in range(20):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                except PermissionError:
                    break
                time.sleep(0.05)
            assert not alive, f"检测到孤儿 Pandoc 子进程 PID={pid}"


def test_markdown_to_pdf_parallel_speedup_benchmark(tmp_path, monkeypatch):
    from core.features.text.markdown_to_pdf import MarkdownToPdf
    from core.plugins.pandoc_plugin import PandocPlugin

    helper = tmp_path / "fake_pandoc_sleep50.py"
    helper.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "data = sys.stdin.read()\n"
        "out_path = Path(args[args.index('-o') + 1])\n"
        "time.sleep(0.05)\n"
        "out_path.write_text('PDF:' + data.strip(), encoding='utf-8')\n",
        encoding="utf-8",
    )
    _install_fake_pandoc_subprocess(monkeypatch, helper)

    tool = _CountingPluginTool(available=True, exe_path="/fake/pandoc")
    _install_fake_container_tool(monkeypatch, tool)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/xelatex" if name == "xelatex" else None)

    files = []
    for i in range(16):
        p = tmp_path / f"bench_{i:02d}.md"
        p.write_text(f"# Bench {i}\n", encoding="utf-8")
        files.append(str(p))

    conv = MarkdownToPdf(_SimplePluginManager(PandocPlugin()))
    serial_dir = tmp_path / "serial_16"
    parallel_dir = tmp_path / "parallel_16"

    t0 = time.perf_counter()
    res_serial = conv.convert(files, str(serial_dir), max_workers=1)
    serial_elapsed = time.perf_counter() - t0

    t1 = time.perf_counter()
    res_parallel = conv.convert(files, str(parallel_dir), max_workers=4)
    parallel_elapsed = time.perf_counter() - t1

    assert res_serial.ok is True and res_serial.succeeded == 16
    assert res_parallel.ok is True and res_parallel.succeeded == 16
    assert res_parallel.outputs == tuple(str(parallel_dir / f"bench_{i:02d}.pdf") for i in range(16))

    speedup = serial_elapsed / parallel_elapsed if parallel_elapsed > 0 else float("inf")
    print(
        f"\n[MarkdownToPdf batch benchmark (16 files, max_workers=4)] "
        f"serial={serial_elapsed:.3f}s, parallel={parallel_elapsed:.3f}s, speedup={speedup:.2f}x"
    )
    assert parallel_elapsed < serial_elapsed


# ---------- 10. 共享组合式辅助函数与转换器契约 ----------


def test_is_pandoc_tool_available_handles_disabled_and_minimal_stubs():
    class _MinimalStub:
        def __init__(self, installed: bool):
            self._installed = installed

        def check_installed(self) -> bool:
            return self._installed

    assert pandoc_batch.is_pandoc_tool_available(None) is False
    assert pandoc_batch.is_pandoc_tool_available(_MinimalStub(False)) is False
    assert pandoc_batch.is_pandoc_tool_available(_MinimalStub(True)) is True

    disabled_tool = _CountingPandocTool(installed=True)
    disabled_tool.is_disabled = True
    assert pandoc_batch.is_pandoc_tool_available(disabled_tool) is False
    assert pandoc_batch.is_pandoc_tool_available(disabled_tool, check_disabled=False) is True

    enabled_tool = _CountingPandocTool(installed=True)
    assert pandoc_batch.is_pandoc_tool_available(enabled_tool) is True


def test_exec_pandoc_command_handles_paths_cancellation_timeout_and_errors(monkeypatch):
    # 缺少工具或路径时不启动子进程
    called = False

    def _forbid_run(*args, **kwargs):
        nonlocal called
        called = True
        return pandoc_batch.PandocExecResult(returncode=0, stderr="")

    monkeypatch.setattr(pandoc_batch, "run_pandoc_process", _forbid_run)
    assert pandoc_batch.exec_pandoc_command(None, ["-v"]) is False
    assert pandoc_batch.exec_pandoc_command(_CountingPandocTool(path=""), ["-v"]) is False
    assert called is False

    # 取消语义：有 cancel_token 时重抛 PandocCancelledError，无 token 时返回 False
    monkeypatch.setattr(
        pandoc_batch,
        "run_pandoc_process",
        lambda *a, **kw: pandoc_batch.PandocExecResult(returncode=None, stderr="", cancelled=True),
    )
    assert pandoc_batch.exec_pandoc_command(_CountingPandocTool(), ["-v"]) is False
    with pytest.raises(pandoc_batch.PandocCancelledError):
        pandoc_batch.exec_pandoc_command(
            _CountingPandocTool(), ["-v"], cancel_token=PandocCancelToken()
        )

    # 超时、执行异常、非零退出码均保留前缀并触发 error_logger
    logs: list[str] = []
    err_logs: list[str] = []
    monkeypatch.setattr(
        pandoc_batch,
        "run_pandoc_process",
        lambda *a, **kw: pandoc_batch.PandocExecResult(
            returncode=None, stderr="", timed_out=True, error="转换超时 (>120秒)"
        ),
    )
    assert (
        pandoc_batch.exec_pandoc_command(
            _CountingPandocTool(),
            ["in.md"],
            on_log=logs.append,
            timeout=120,
            timeout_message="错误: 转换超时（超过 2 分钟）",
            error_logger=err_logs.append,
        )
        is False
    )
    assert logs == ["错误: 转换超时（超过 2 分钟）"]
    assert err_logs == ["Pandoc conversion timeout"]

    logs.clear()
    err_logs.clear()
    monkeypatch.setattr(
        pandoc_batch,
        "run_pandoc_process",
        lambda *a, **kw: pandoc_batch.PandocExecResult(
            returncode=None, stderr="", error="permission denied"
        ),
    )
    assert (
        pandoc_batch.exec_pandoc_command(
            _CountingPandocTool(),
            ["in.md"],
            on_log=logs.append,
            execution_error_prefix="执行异常: ",
            error_logger=err_logs.append,
        )
        is False
    )
    assert logs == ["执行异常: permission denied"]
    assert err_logs == ["Pandoc execution error: permission denied"]

    logs.clear()
    err_logs.clear()
    monkeypatch.setattr(
        pandoc_batch,
        "run_pandoc_process",
        lambda *a, **kw: pandoc_batch.PandocExecResult(returncode=1, stderr="bad syntax"),
    )
    assert (
        pandoc_batch.exec_pandoc_command(
            _CountingPandocTool(),
            ["in.md"],
            on_log=logs.append,
            process_error_prefix="Pandoc Error: ",
            error_logger=err_logs.append,
        )
        is False
    )
    assert logs == ["Pandoc Error: bad syntax"]
    assert err_logs == ["Pandoc error: bad syntax"]


def test_run_converter_pandoc_batch_wraps_errors_media_and_hooks(tmp_path):
    files = [str(tmp_path / "ok.md"), str(tmp_path / "fail_msg.md"), str(tmp_path / "fail_raw.md"), str(tmp_path / "boom.md")]
    seen_media: list[str | None] = []
    success_items: list[tuple[str, str]] = []
    error_items: list[tuple[str, str]] = []
    logs: list[str] = []
    finished: list[tuple[int, int]] = []

    def _convert(src, dst, item_log, ppath, media_dir, token):
        assert ppath == "/fake/pandoc"
        seen_media.append(media_dir)
        name = Path(src).name
        if name == "ok.md":
            return True
        if name == "fail_msg.md":
            item_log("自定义失败原因")
            return False
        if name == "fail_raw.md":
            return False
        raise ValueError("unexpected crash")

    res = pandoc_batch.run_converter_pandoc_batch(
        files,
        str(tmp_path / "out"),
        ".pdf",
        _convert,
        pandoc_path="/fake/pandoc",
        max_workers=1,
        isolate_media=True,
        success_arrow="→",
        on_log=logs.append,
        on_finished=lambda s, f: finished.append((s, f)),
        on_item_success=lambda name, out: success_items.append((name, Path(out).name)),
        on_item_error=lambda name, exc: error_items.append((name, str(exc))),
    )
    assert res == (1, 3)
    assert finished == [(1, 3)]
    assert all(m is not None for m in seen_media)
    assert success_items == [("ok.md", "ok.pdf")]
    assert error_items == [("boom.md", "unexpected crash")]
    assert any("✅ 成功: ok.md → ok.pdf" in m for m in logs)
    assert any("自定义失败原因" in m for m in logs)
    assert any("转换失败: fail_raw.md" in m for m in logs)


def test_converter_init_disabled_check_and_pdf_localized_logging(tmp_path, monkeypatch):
    # 三个转换器初始化 _is_running 均为 False
    assert WordConverter()._is_running is False
    assert MarkdownConverter()._is_running is False
    assert PandocMarkdownToPdf()._is_running is False

    # WordConverter 与 MarkdownConverter 均尊重 is_disabled，同时兼容精简替身
    disabled_tool = _CountingPandocTool(installed=True)
    disabled_tool.is_disabled = True
    for conv in (WordConverter(), MarkdownConverter()):
        conv.pandoc_tool = disabled_tool
        assert conv.is_pandoc_available() is False

    # PandocMarkdownToPdf._convert_single 保留 120 秒超时、中文日志与 AppLogger 调用
    captured_timeouts: list[float | None] = []

    def _fake_timeout(cmd, **kwargs):
        captured_timeouts.append(kwargs.get("timeout"))
        return pandoc_batch.PandocExecResult(
            returncode=None, stderr="", timed_out=True, error="转换超时 (>120秒)"
        )

    monkeypatch.setattr(pandoc_batch, "run_pandoc_process", _fake_timeout)
    pdf_conv = PandocMarkdownToPdf()
    pdf_conv.pandoc_tool = _CountingPandocTool()
    app_errors: list[str] = []
    monkeypatch.setattr(pdf_conv.logger, "error", app_errors.append)

    logs: list[str] = []
    src = tmp_path / "doc.md"
    src.write_text("# hi\n", encoding="utf-8")
    ok = pdf_conv._convert_single(
        str(src),
        str(tmp_path / "doc.pdf"),
        enable_math=False,
        enable_highlight=False,
        pdf_engine="xelatex",
        template=None,
        log=logs.append,
        pandoc_path="/fake/pandoc",
        skip_engine_check=True,
    )
    assert ok is False
    assert captured_timeouts == [120]
    assert logs == ["错误: 转换超时（超过 2 分钟）"]
    assert app_errors == ["Pandoc conversion timeout"]




