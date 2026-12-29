"""LibreOffice 批处理执行器、引擎与格式转换器的单元测试与回归测试。

覆盖：
- 同目录多文件合并为单次 subprocess.run 调用（防退化为逐文件启动）
- 多目录分组与原始输入顺序保留
- 按最大文件数、命令行长度上限（低于 Windows 32,767 字符）及同名 stem 拆分分块
- 前置格式校验：不支持格式立即失败，不传入 LibreOffice
- 分块失败/超时/缺失输出时的单文件回退与错误隔离
- 取消（stop()）在分块间与回退前干净停止并发出最终完成事件
- 隔离临时 -env:UserInstallation 目录在正常/失败/超时/取消后均被清理
- Windows 窗口隐藏参数（STARTUPINFO / CREATE_NO_WINDOW）与单文件 command[-1] 兼容
"""

from __future__ import annotations

import importlib.util
import os
import platform
import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest

from core.features.office.libreoffice_converter import LibreOfficeFormatConverter
from core.utils.libreoffice_batch import (
    DEFAULT_BASE_TIMEOUT,
    DEFAULT_MAX_CMD_LENGTH,
    LibreOfficeBatchItem,
    calculate_chunk_timeout,
    plan_libreoffice_chunks,
    run_libreoffice_batch,
)


def _import_libreoffice_engine():
    try:
        from core.engines.office.libreoffice import LibreOfficeEngine

        return LibreOfficeEngine
    except ModuleNotFoundError as exc:
        if exc.name != "comtypes" or sys.platform == "win32":
            raise
        # 非 Windows 环境未安装 comtypes；直接按文件路径加载零 COM 依赖的 libreoffice.py
        module_path = (
            Path(__file__).resolve().parent.parent
            / "core"
            / "engines"
            / "office"
            / "libreoffice.py"
        )
        spec = importlib.util.spec_from_file_location("_libreoffice_engine_direct", module_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module.LibreOfficeEngine


LibreOfficeEngine = _import_libreoffice_engine()


def _extract_inputs(cmd: list[str]) -> list[str]:
    outdir_idx = cmd.index("--outdir")
    return list(cmd[outdir_idx + 2 :])


def _extract_outdir(cmd: list[str]) -> Path:
    return Path(cmd[cmd.index("--outdir") + 1])


def _extract_format(cmd: list[str]) -> str:
    return cmd[cmd.index("--convert-to") + 1]


def _extract_profile_dir(cmd: list[str]) -> Path:
    arg = next(a for a in cmd if a.startswith("-env:UserInstallation="))
    uri = arg.split("=", 1)[1]
    parsed = urlparse(uri)
    path_str = unquote(parsed.path)
    # Windows file:///C:/... 会在 path 头部带一个 '/'
    if os.name == "nt" and path_str.startswith("/") and len(path_str) > 2 and path_str[2] == ":":
        path_str = path_str[1:]
    return Path(path_str)


def _make_stub_tool_manager(soffice_path: str = "/usr/bin/soffice"):
    tool = SimpleNamespace(
        is_available=lambda: True,
        get_executable_path=lambda: soffice_path,
    )
    return SimpleNamespace(get_tool=lambda name: tool if name == "libreoffice" else None)


def _make_files(directory: Path, names: list[str]) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in names:
        p = directory / name
        p.write_text(f"content of {name}", encoding="utf-8")
        paths.append(str(p))
    return paths


class TestLibreOfficeBatchRegression:
    """核心批处理回归测试：多文件必须合并为单次 subprocess.run。"""

    def test_engine_batches_20_files_in_single_subprocess(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, [f"doc_{i:02d}.docx" for i in range(20)])
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), kwargs))
            outdir = _extract_outdir(cmd)
            fmt = _extract_format(cmd)
            for inp in _extract_inputs(cmd):
                (outdir / f"{Path(inp).stem}.{fmt}").write_bytes(b"%PDF-1.4")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        engine = LibreOfficeEngine(_make_stub_tool_manager())
        progress_events = []
        finished_events = []
        engine.progress.connect(lambda c, t, m: progress_events.append((c, t, m)))
        engine.finished.connect(lambda s, f: finished_events.append((s, f)))

        result = engine.convert(files)

        assert result == (20, 0)
        assert finished_events == [(20, 0)]
        assert len(calls) == 1, f"期望 20 个同目录文件合并为 1 次调用，实际 {len(calls)} 次"
        assert len(_extract_inputs(calls[0][0])) == 20
        assert calls[0][1]["timeout"] == calculate_chunk_timeout(20)
        assert calls[0][1]["timeout"] > DEFAULT_BASE_TIMEOUT
        assert len(progress_events) == 20
        assert progress_events[-1][0] == 20 and progress_events[-1][1] == 20

    def test_format_converter_batches_multi_files_in_single_subprocess(self, tmp_path, monkeypatch):
        src_dir = tmp_path / "src"
        out_dir = tmp_path / "out"
        files = _make_files(src_dir, [f"file_{i}.odt" for i in range(10)])
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), kwargs))
            outdir = _extract_outdir(cmd)
            fmt = _extract_format(cmd)
            for inp in _extract_inputs(cmd):
                (outdir / f"{Path(inp).stem}.{fmt}").write_bytes(b"PK\x03\x04")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        converter = LibreOfficeFormatConverter()
        converter._tool_manager = _make_stub_tool_manager()

        finished_events = []
        progress_events = []
        converter.convert_batch(
            files,
            "docx",
            output_dir=str(out_dir),
            on_progress=lambda c, t, m: progress_events.append((c, t, m)),
            on_finished=lambda s, f: finished_events.append((s, f)),
        )

        assert finished_events == [(10, 0)]
        assert len(calls) == 1
        assert _extract_outdir(calls[0][0]) == out_dir.resolve()
        assert len(progress_events) == 10
        for i in range(10):
            assert (out_dir / f"file_{i}.docx").exists()

    def test_single_file_command_ends_with_input_path(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["single.docx"])
        seen_cmds = []

        def fake_run(cmd, **kwargs):
            seen_cmds.append((list(cmd), kwargs))
            Path(cmd[-1]).with_suffix(".pdf").write_bytes(b"pdf")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        engine = LibreOfficeEngine(_make_stub_tool_manager("soffice.exe"))
        assert engine.convert(files) == (1, 0)
        assert len(seen_cmds) == 1
        assert seen_cmds[0][0][-1] == os.path.abspath(files[0])
        assert seen_cmds[0][1]["timeout"] == DEFAULT_BASE_TIMEOUT


class TestChunkPlanning:
    """分组与分块规则测试：目录分组、数量上限、命令行长度上限、同名 stem 互斥。"""

    def test_groups_by_target_dir_preserving_order(self, tmp_path):
        dir_a = tmp_path / "dir_a"
        dir_b = tmp_path / "dir_b"
        a1, a2 = _make_files(dir_a, ["a1.docx", "a2.docx"])
        b1, b2 = _make_files(dir_b, ["b1.docx", "b2.docx"])

        # 交错输入：dir_a 先出现，dir_b 后出现；各自内部顺序保持不变
        ordered_inputs = [a1, b1, a2, b2]
        items = [
            LibreOfficeBatchItem(
                input_path=p,
                abs_input=os.path.abspath(p),
                file_name=os.path.basename(p),
                target_dir=os.path.dirname(os.path.abspath(p)),
                output_format="pdf",
                expected_output=str(Path(p).with_suffix(".pdf")),
                stem_key=Path(p).stem.lower(),
            )
            for p in ordered_inputs
        ]

        chunks = plan_libreoffice_chunks(items, "/usr/bin/soffice")
        assert len(chunks) == 2
        assert [i.file_name for i in chunks[0]] == ["a1.docx", "a2.docx"]
        assert [i.file_name for i in chunks[1]] == ["b1.docx", "b2.docx"]

    def test_splits_by_max_files_per_chunk(self, tmp_path):
        files = _make_files(tmp_path, [f"f{i}.docx" for i in range(7)])
        items = [
            LibreOfficeBatchItem(
                input_path=p,
                abs_input=os.path.abspath(p),
                file_name=os.path.basename(p),
                target_dir=str(tmp_path),
                output_format="pdf",
                expected_output=str(Path(p).with_suffix(".pdf")),
                stem_key=Path(p).stem.lower(),
            )
            for p in files
        ]

        chunks = plan_libreoffice_chunks(items, "/usr/bin/soffice", max_files_per_chunk=3)
        assert [len(c) for c in chunks] == [3, 3, 1]
        assert [i.file_name for c in chunks for i in c] == [f"f{i}.docx" for i in range(7)]

    def test_splits_by_command_line_length_budget(self, tmp_path):
        files = _make_files(tmp_path, [f"document_{i:02d}_" + ("a" * 40) + ".docx" for i in range(6)])
        items = [
            LibreOfficeBatchItem(
                input_path=p,
                abs_input=os.path.abspath(p),
                file_name=os.path.basename(p),
                target_dir=str(tmp_path),
                output_format="pdf",
                expected_output=str(Path(p).with_suffix(".pdf")),
                stem_key=Path(p).stem.lower(),
            )
            for p in files
        ]

        # 预算仅够放 1-2 个长路径文件
        budget = 650
        chunks = plan_libreoffice_chunks(items, "/usr/bin/soffice", max_cmd_length=budget)
        assert len(chunks) > 1
        assert DEFAULT_MAX_CMD_LENGTH < 32767
        for chunk in chunks:
            cmd = [
                "/usr/bin/soffice",
                "-env:UserInstallation=file:///tmp/pytool_lo_profile_test",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(tmp_path),
                *[i.abs_input for i in chunk],
            ]
            assert len(subprocess.list2cmdline(cmd)) <= budget

    def test_separates_duplicate_output_stems_case_insensitively(self, tmp_path):
        files = _make_files(tmp_path, ["Report.docx", "other.docx", "report.doc", "REPORT.odt"])
        items = [
            LibreOfficeBatchItem(
                input_path=p,
                abs_input=os.path.abspath(p),
                file_name=os.path.basename(p),
                target_dir=str(tmp_path),
                output_format="pdf",
                expected_output=str(Path(p).with_suffix(".pdf")),
                stem_key=Path(p).stem.lower(),
            )
            for p in files
        ]

        chunks = plan_libreoffice_chunks(items, "/usr/bin/soffice")
        assert len(chunks) == 3
        assert [i.file_name for i in chunks[0]] == ["Report.docx", "other.docx"]
        assert [i.file_name for i in chunks[1]] == ["report.doc"]
        assert [i.file_name for i in chunks[2]] == ["REPORT.odt"]
        for chunk in chunks:
            stems = [i.stem_key for i in chunk]
            assert len(stems) == len(set(stems))


class TestFormatPreValidation:
    """前置格式校验测试：不支持的文件立即计入失败，不传入 LibreOffice。"""

    def test_unsupported_files_fail_immediately_and_never_reach_soffice(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["good1.docx", "bad.xyz", "good2.odt", "nope.pdf"])
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            outdir = _extract_outdir(cmd)
            fmt = _extract_format(cmd)
            for inp in _extract_inputs(cmd):
                (outdir / f"{Path(inp).stem}.{fmt}").write_bytes(b"%PDF")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        converter = LibreOfficeFormatConverter()
        converter._tool_manager = _make_stub_tool_manager()

        logs, finished = [], []
        converter.convert_batch(
            files,
            "pdf",
            on_log=logs.append,
            on_finished=lambda s, f: finished.append((s, f)),
        )

        assert finished == [(2, 2)]
        assert len(calls) == 1
        passed_names = [Path(p).name for p in _extract_inputs(calls[0])]
        assert passed_names == ["good1.docx", "good2.odt"]
        assert any("不支持" in m for m in logs)


class TestFallbackIsolation:
    """分块异常/超时/缺输出时的单文件回退与错误隔离测试。"""

    def test_nonzero_chunk_retries_only_unresolved_files(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["ok1.docx", "corrupt.docx", "ok2.docx"])
        calls = []

        def fake_run(cmd, **kwargs):
            inputs = _extract_inputs(cmd)
            calls.append([Path(p).name for p in inputs])
            outdir = _extract_outdir(cmd)
            if len(inputs) > 1:
                # 批处理中仅 ok1 生成了输出，随后遇到 corrupt 返回非零
                (outdir / "ok1.pdf").write_bytes(b"ok1")
                return CompletedProcess(cmd, 1, "", "corrupt file error")
            name = Path(inputs[0]).name
            if name == "corrupt.docx":
                return CompletedProcess(cmd, 1, "", "corrupt document")
            (outdir / f"{Path(inputs[0]).stem}.pdf").write_bytes(b"retried")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(files, "/usr/bin/soffice", "pdf")

        assert (success, fail) == (2, 1)
        # 1 次批处理 + 仅对 corrupt.docx 和 ok2.docx 的 2 次单文件回退（ok1 不重复执行）
        assert calls == [
            ["ok1.docx", "corrupt.docx", "ok2.docx"],
            ["corrupt.docx"],
            ["ok2.docx"],
        ]

    def test_timeout_chunk_retries_files_individually(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["fast.docx", "hang.docx"])
        calls = []

        def fake_run(cmd, **kwargs):
            inputs = _extract_inputs(cmd)
            calls.append([Path(p).name for p in inputs])
            if len(inputs) > 1:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            if Path(inputs[0]).name == "hang.docx":
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            (_extract_outdir(cmd) / "fast.pdf").write_bytes(b"pdf")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(files, "/usr/bin/soffice", "pdf")

        assert (success, fail) == (1, 1)
        assert calls == [["fast.docx", "hang.docx"], ["fast.docx"], ["hang.docx"]]

    def test_zero_exit_with_missing_output_retries_only_missing_file(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["a.docx", "b.docx", "c.docx"])
        calls = []

        def fake_run(cmd, **kwargs):
            inputs = _extract_inputs(cmd)
            calls.append([Path(p).name for p in inputs])
            outdir = _extract_outdir(cmd)
            if len(inputs) > 1:
                # 返回 0 但漏掉了 b.pdf
                (outdir / "a.pdf").write_bytes(b"a")
                (outdir / "c.pdf").write_bytes(b"c")
                return CompletedProcess(cmd, 0, "", "")
            (outdir / f"{Path(inputs[0]).stem}.pdf").write_bytes(b"b")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(files, "/usr/bin/soffice", "pdf")

        assert (success, fail) == (3, 0)
        assert calls == [["a.docx", "b.docx", "c.docx"], ["b.docx"]]

    def test_preexisting_output_not_falsely_counted_on_chunk_failure(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["stale.docx", "bad.docx"])
        stale_pdf = tmp_path / "stale.pdf"
        stale_pdf.write_bytes(b"old stale output")
        calls = []

        def fake_run(cmd, **kwargs):
            inputs = _extract_inputs(cmd)
            calls.append([Path(p).name for p in inputs])
            return CompletedProcess(cmd, 1, "", "boom")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(files, "/usr/bin/soffice", "pdf")

        assert (success, fail) == (0, 2)
        # 两个文件都必须经过单文件回退，旧文件不得被误判成功
        assert calls == [["stale.docx", "bad.docx"], ["stale.docx"], ["bad.docx"]]


class TestCancellationAndProfileCleanup:
    """取消中断、临时配置目录隔离与清理、Windows 窗口隐藏测试。"""

    def test_stop_between_chunks_halts_remaining_chunks_and_emits_finished(self, tmp_path, monkeypatch):
        dir1 = tmp_path / "d1"
        dir2 = tmp_path / "d2"
        files = _make_files(dir1, ["a.docx", "b.docx"]) + _make_files(dir2, ["c.docx", "d.docx"])
        calls = []

        engine = LibreOfficeEngine(_make_stub_tool_manager())
        finished_events = []
        engine.finished.connect(lambda s, f: finished_events.append((s, f)))

        def fake_run(cmd, **kwargs):
            calls.append(_extract_inputs(cmd))
            outdir = _extract_outdir(cmd)
            for inp in _extract_inputs(cmd):
                (outdir / f"{Path(inp).stem}.pdf").write_bytes(b"pdf")
            # 第一块执行期间/完成后请求停止
            engine.stop()
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        result = engine.convert(files)

        assert result == (2, 0)
        assert finished_events == [(2, 0)]
        assert len(calls) == 1

    def test_stop_during_fallback_retries_halts_cleanly(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["a.docx", "b.docx", "c.docx"])
        calls = []
        stop_flag = {"stopped": False}

        def fake_run(cmd, **kwargs):
            inputs = _extract_inputs(cmd)
            calls.append([Path(p).name for p in inputs])
            if len(inputs) > 1:
                return CompletedProcess(cmd, 1, "", "batch failed")
            # 第一次单文件重试成功后请求停止
            (_extract_outdir(cmd) / f"{Path(inputs[0]).stem}.pdf").write_bytes(b"pdf")
            stop_flag["stopped"] = True
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(
            files,
            "/usr/bin/soffice",
            "pdf",
            should_stop=lambda: stop_flag["stopped"],
        )

        assert (success, fail) == (1, 0)
        assert calls == [["a.docx", "b.docx", "c.docx"], ["a.docx"]]

    def test_isolated_profiles_unique_and_cleaned_up_on_success_failure_timeout_and_cancel(
        self, tmp_path, monkeypatch
    ):
        files = _make_files(tmp_path, ["a.docx", "b.docx"])
        seen_profiles: list[Path] = []
        stop_flag = {"stopped": False}

        def fake_run(cmd, **kwargs):
            profile_dir = _extract_profile_dir(cmd)
            assert profile_dir.exists(), "子进程运行期间临时配置目录应存在"
            seen_profiles.append(profile_dir)
            inputs = _extract_inputs(cmd)
            if len(inputs) > 1:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            stop_flag["stopped"] = True
            return CompletedProcess(cmd, 1, "", "failed")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(
            files,
            "/usr/bin/soffice",
            "pdf",
            should_stop=lambda: stop_flag["stopped"],
        )

        assert (success, fail) == (0, 1)
        assert len(seen_profiles) == 2
        assert len(set(seen_profiles)) == 2, "每次子进程调用应使用独立的用户配置目录"
        for profile_dir in seen_profiles:
            assert not profile_dir.exists(), f"临时配置目录未被清理: {profile_dir}"

    def test_windows_window_suppression_flags_passed(self, tmp_path, monkeypatch):
        files = _make_files(tmp_path, ["win.docx"])
        captured_kwargs = {}

        class _FakeStartupInfo:
            def __init__(self):
                self.dwFlags = 0

        monkeypatch.setattr(platform, "system", lambda: "Windows")
        monkeypatch.setattr(subprocess, "STARTUPINFO", _FakeStartupInfo, raising=False)
        monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001, raising=False)
        monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

        def fake_run(cmd, **kwargs):
            captured_kwargs.update(kwargs)
            Path(cmd[-1]).with_suffix(".pdf").write_bytes(b"pdf")
            return CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_run)

        success, fail = run_libreoffice_batch(files, "soffice.exe", "pdf")

        assert (success, fail) == (1, 0)
        assert isinstance(captured_kwargs["startupinfo"], _FakeStartupInfo)
        assert captured_kwargs["startupinfo"].dwFlags & 0x00000001
        assert captured_kwargs["creationflags"] == 0x08000000
