"""共享 Pandoc 执行辅助函数与核心转换器批处理行为单元测试。"""

from __future__ import annotations

import importlib
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from core.features.office.word_converter import WordConverter
from core.features.text.markdown_pdf_pandoc import PandocMarkdownToPdf
from core.features.text.txt_converter import TxtConverter
from core.utils.pandoc_runner import run_pandoc


class _StubPandocTool:
    def __init__(self, path: str | None, installed: bool = True):
        self._path = path
        self._installed = installed
        self.is_disabled = False

    def check_installed(self) -> bool:
        return self._installed

    def get_path(self) -> str | None:
        return self._path


class TestRunPandoc:
    def test_success_invokes_subprocess_with_stubbed_tool(self, monkeypatch):
        captured = {}

        def fake_run(cmd, check=True, capture_output=True):
            captured["cmd"] = list(cmd)
            captured["check"] = check
            captured["capture_output"] = capture_output
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        monkeypatch.setattr(subprocess, "run", fake_run)

        logs = []
        ok = run_pandoc(
            _StubPandocTool("/usr/bin/pandoc"),
            ["-f", "markdown", "-o", "out.docx", "--", "in.md"],
            on_log=logs.append,
        )

        assert ok is True
        assert captured == {
            "cmd": ["/usr/bin/pandoc", "-f", "markdown", "-o", "out.docx", "--", "in.md"],
            "check": True,
            "capture_output": True,
        }
        assert logs == []

    def test_returns_false_when_tool_or_path_missing(self, monkeypatch):
        called = False

        def fake_run(*args, **kwargs):
            nonlocal called
            called = True

        monkeypatch.setattr(subprocess, "run", fake_run)

        assert run_pandoc(None, ["-v"]) is False
        assert run_pandoc(_StubPandocTool(None), ["-v"]) is False
        assert run_pandoc(_StubPandocTool(""), ["-v"]) is False
        assert called is False

    def test_called_process_error_decodes_utf8_stderr_and_logs(self, monkeypatch):
        def fake_run(cmd, check=True, capture_output=True):
            raise subprocess.CalledProcessError(
                returncode=1,
                cmd=cmd,
                stderr=b"pandoc \xe9\x94\x99\xe8\xaf\xaf: \xffbad input",
            )

        monkeypatch.setattr(subprocess, "run", fake_run)

        logs = []
        ok = run_pandoc(_StubPandocTool("/usr/bin/pandoc"), ["in.md"], on_log=logs.append)

        assert ok is False
        assert len(logs) == 1
        assert logs[0] == "Pandoc Error: pandoc 错误: bad input"

    def test_generic_exception_logs_execution_error(self, monkeypatch):
        def fake_run(cmd, check=True, capture_output=True):
            raise OSError("permission denied")

        monkeypatch.setattr(subprocess, "run", fake_run)

        logs = []
        ok = run_pandoc(_StubPandocTool("/usr/bin/pandoc"), ["in.md"], on_log=logs.append)

        assert ok is False
        assert logs == ["Pandoc Execution Error: permission denied"]

    def test_errors_without_on_log_do_not_raise(self, monkeypatch):
        def fake_run(cmd, check=True, capture_output=True):
            raise subprocess.CalledProcessError(returncode=2, cmd=cmd, stderr=b"boom")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert run_pandoc(_StubPandocTool("/usr/bin/pandoc"), ["in.md"]) is False


class TestMigratedConvertersBatchBehavior:
    def test_word_converter_1_based_progress_and_stop(self, tmp_path, monkeypatch):
        files = []
        for idx in range(3):
            p = tmp_path / f"doc_{idx}.md"
            p.write_text(f"# doc {idx}\n", encoding="utf-8")
            files.append(str(p))

        monkeypatch.setattr(
            subprocess,
            "run",
            lambda cmd, check=True, capture_output=True: SimpleNamespace(returncode=0),
        )

        converter = WordConverter()
        converter.pandoc_tool = _StubPandocTool("/usr/bin/pandoc", installed=True)

        progress = []
        finished = []

        def on_progress(cur, total, msg):
            progress.append((cur, total, msg))
            if cur == 1:
                converter.stop()

        converter.convert_markdown_to_docx(
            files,
            output_dir=str(tmp_path),
            max_workers=1,
            on_progress=on_progress,
            on_finished=lambda ok, fail: finished.append((ok, fail)),
        )

        assert progress == [
            (0, 3, "正在处理: doc_0.md"),
            (1, 3, "已完成: doc_0.md"),
        ]
        assert finished == [(1, 0)]

    def test_txt_converter_reports_1_based_progress(self, tmp_path):
        src = tmp_path / "note.txt"
        src.write_text("hello world\n", encoding="utf-8")

        progress = []
        finished = []
        TxtConverter().convert(
            [str(src)],
            output_dir=str(tmp_path),
            on_progress=lambda cur, total, msg: progress.append((cur, total, msg)),
            on_finished=lambda ok, fail: finished.append((ok, fail)),
        )

        assert progress == [(1, 1, "note.txt")]
        assert finished == [(1, 0)]
        assert (tmp_path / "note.pdf").exists()

    def test_pandoc_pdf_converter_1_based_progress_and_stop(self, tmp_path, monkeypatch):
        files = []
        for idx in range(2):
            p = tmp_path / f"p_{idx}.md"
            p.write_text("# hi\n", encoding="utf-8")
            files.append(str(p))

        converter = PandocMarkdownToPdf()
        converter.pandoc_tool = _StubPandocTool("/usr/bin/pandoc", installed=True)
        monkeypatch.setattr(converter, "_check_pdf_engine", lambda _engine: True)
        monkeypatch.setattr(converter, "_convert_single", lambda *args, **kwargs: True)

        progress = []
        finished = []

        def on_progress(cur, total, msg):
            progress.append((cur, total, msg))
            if cur == 1:
                converter.stop()

        converter.convert_batch(
            files,
            output_dir=str(tmp_path),
            max_workers=1,
            on_progress=on_progress,
            on_finished=lambda ok, fail: finished.append((ok, fail)),
        )

        assert progress == [
            (0, 2, "正在处理: p_0.md"),
            (1, 2, "已完成: p_0.md"),
        ]
        assert finished == [(1, 0)]

    def test_doc_to_docx_converter_batch_and_com_cleanup(self, tmp_path, monkeypatch):
        state = {"co_init": 0, "co_uninit": 0, "quit": 0, "closed": 0, "saved": []}

        class _FakeDoc:
            def SaveAs2(self, out_path, fmt):
                state["saved"].append((out_path, fmt))

            def Close(self, flag):
                state["closed"] += 1

        class _FakeDocuments:
            def Open(self, path, *args):
                if "bad.doc" in path:
                    raise RuntimeError("corrupt doc")
                return _FakeDoc()

        class _FakeWordApp:
            def __init__(self):
                self.Visible = True
                self.AutomationSecurity = 1
                self.Documents = _FakeDocuments()

            def Quit(self):
                state["quit"] += 1

        fake_comtypes = ModuleType("comtypes")
        fake_comtypes.CoInitialize = lambda: state.__setitem__("co_init", state["co_init"] + 1)
        fake_comtypes.CoUninitialize = lambda: state.__setitem__("co_uninit", state["co_uninit"] + 1)
        fake_client = ModuleType("comtypes.client")
        fake_client.CreateObject = lambda *args, **kwargs: _FakeWordApp()
        fake_comtypes.client = fake_client

        monkeypatch.setitem(sys.modules, "comtypes", fake_comtypes)
        monkeypatch.setitem(sys.modules, "comtypes.client", fake_client)
        sys.modules.pop("core.features.office.doc_to_docx_converter", None)

        mod = importlib.import_module("core.features.office.doc_to_docx_converter")
        converter = mod.DocToDocxConverter()

        ok_doc = tmp_path / "good.doc"
        bad_doc = tmp_path / "bad.doc"
        ok_doc.write_bytes(b"doc")
        bad_doc.write_bytes(b"bad")

        progress = []
        finished = []
        converter.convert(
            [str(ok_doc), str(bad_doc)],
            output_dir=str(tmp_path),
            on_progress=lambda cur, total, name: progress.append((cur, total, name)),
            on_finished=lambda ok, fail: finished.append((ok, fail)),
        )

        assert progress == [(1, 2, "good.doc"), (2, 2, "bad.doc")]
        assert finished == [(1, 1)]
        assert state["co_init"] == 1
        assert state["co_uninit"] == 1
        assert state["quit"] == 1
        assert state["closed"] == 1
        assert len(state["saved"]) == 1

        # 验证 COM 启动失败仍报 (0, len(files))
        fake_client.CreateObject = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("Word unavailable")
        )
        finished_fail = []
        converter.convert(
            [str(ok_doc), str(bad_doc)],
            output_dir=str(tmp_path),
            on_finished=lambda ok, fail: finished_fail.append((ok, fail)),
        )
        assert finished_fail == [(0, 2)]
