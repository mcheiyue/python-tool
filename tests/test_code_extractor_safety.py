import os
from pathlib import Path

import pytest

from core.features.text.code_extractor import CodeExtractor


@pytest.mark.parametrize("linked_output", [False, True])
def test_extract_rejects_output_that_is_an_input(tmp_path, linked_output):
    root = tmp_path / "src"
    root.mkdir()
    source = root / "main.py"
    source.write_text("print('keep source')\n", encoding="utf-8")
    output = tmp_path / "alias.txt" if linked_output else source
    if linked_output:
        os.link(source, output)
    events = []

    CodeExtractor().extract(
        str(root), [".py"], str(output),
        on_finished=lambda ok, message: events.append(ok),
    )

    assert events == [False]
    assert source.read_text(encoding="utf-8") == "print('keep source')\n"
    assert output.read_text(encoding="utf-8") == "print('keep source')\n"


def test_extract_read_failure_preserves_previous_output(tmp_path, monkeypatch):
    root = tmp_path / "src"
    root.mkdir()
    source = root / "main.py"
    source.write_text("print(1)", encoding="utf-8")
    output = tmp_path / "merged.txt"
    output.write_text("previous export", encoding="utf-8")
    original_open = open

    def deny_source(file, mode="r", *args, **kwargs):
        if Path(file) == source and mode == "r":
            raise PermissionError("source is unreadable")
        return original_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", deny_source)
    events = []

    CodeExtractor().extract(
        str(root), [".py"], str(output),
        on_finished=lambda ok, message: events.append(ok),
    )

    assert events == [False]
    assert output.read_text(encoding="utf-8") == "previous export"


def _symlink_or_skip(target: Path, link_path: Path, *, target_is_directory: bool = False):
    try:
        os.symlink(target, link_path, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        if getattr(exc, "winerror", None) == 1314 or isinstance(exc, NotImplementedError):
            pytest.skip(f"当前环境不支持创建符号链接: {exc}")
        raise


def test_extract_skips_external_file_symlink_and_keeps_legit_file(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text("INERT_OUTSIDE_SECRET_MARKER_CWE59\n", encoding="utf-8")

    project = tmp_path / "project"
    project.mkdir()
    legit = project / "legit.py"
    legit.write_text('print("INERT_LEGIT_SOURCE_MARKER")\n', encoding="utf-8")
    _symlink_or_skip(secret, project / "linked.py")

    output = tmp_path / "merged.txt"
    logs = []
    results = []

    CodeExtractor().extract(
        str(project),
        [".py"],
        str(output),
        on_log=logs.append,
        on_finished=lambda ok, msg: results.append((ok, msg)),
    )

    assert len(results) == 1
    assert results[0][0] is True
    merged = output.read_text(encoding="utf-8")
    assert "INERT_LEGIT_SOURCE_MARKER" in merged
    assert "INERT_OUTSIDE_SECRET_MARKER_CWE59" not in merged
    assert any("跳过符号链接" in entry for entry in logs)


def test_extract_skips_directory_symlink_outside_root(tmp_path):
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "leaked.py").write_text("SECRET_FROM_LINKED_DIR\n", encoding="utf-8")

    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("NORMAL_APP_CODE\n", encoding="utf-8")
    _symlink_or_skip(outside_dir, project / "linked_dir", target_is_directory=True)

    output = tmp_path / "merged.txt"
    logs = []
    results = []

    CodeExtractor().extract(
        str(project),
        [".py"],
        str(output),
        on_log=logs.append,
        on_finished=lambda ok, msg: results.append((ok, msg)),
    )

    assert results and results[0][0] is True
    merged = output.read_text(encoding="utf-8")
    assert "NORMAL_APP_CODE" in merged
    assert "SECRET_FROM_LINKED_DIR" not in merged
    assert any("跳过符号链接目录" in entry for entry in logs)


def test_extract_skips_dangling_symlink_without_failing(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "good.py").write_text("GOOD_FILE_CONTENT\n", encoding="utf-8")
    _symlink_or_skip(tmp_path / "does_not_exist.py", project / "broken.py")

    output = tmp_path / "merged.txt"
    logs = []
    results = []

    CodeExtractor().extract(
        str(project),
        [".py"],
        str(output),
        on_log=logs.append,
        on_finished=lambda ok, msg: results.append((ok, msg)),
    )

    assert results and results[0][0] is True
    merged = output.read_text(encoding="utf-8")
    assert "GOOD_FILE_CONTENT" in merged
    assert any("跳过符号链接" in entry for entry in logs)


def test_extract_returns_failure_when_only_symlinks_match(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.py"
    secret.write_text("OUTSIDE_ONLY_SECRET\n", encoding="utf-8")

    project = tmp_path / "project"
    project.mkdir()
    _symlink_or_skip(secret, project / "linked.py")
    _symlink_or_skip(tmp_path / "missing.py", project / "dangling.py")

    output = tmp_path / "merged.txt"
    results = []

    CodeExtractor().extract(
        str(project),
        [".py"],
        str(output),
        on_finished=lambda ok, msg: results.append((ok, msg)),
    )

    assert len(results) == 1
    assert results[0][0] is False
    assert not output.exists()


def test_extract_skips_path_resolving_outside_root(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    escaped_target = outside / "escaped.py"
    escaped_target.write_text("ESCAPED_SECRET\n", encoding="utf-8")

    project = tmp_path / "project"
    project.mkdir()
    normal = project / "normal.py"
    normal.write_text("SAFE_NORMAL_CODE\n", encoding="utf-8")
    escaped = project / "escaped.py"
    escaped.write_text("SHOULD_NOT_BE_READ\n", encoding="utf-8")

    original_resolve = Path.resolve

    def fake_resolve(self, strict=False):
        if self == escaped:
            return original_resolve(escaped_target, strict=strict)
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    output = tmp_path / "merged.txt"
    logs = []
    results = []

    CodeExtractor().extract(
        str(project),
        [".py"],
        str(output),
        on_log=logs.append,
        on_finished=lambda ok, msg: results.append((ok, msg)),
    )

    assert results and results[0][0] is True
    merged = output.read_text(encoding="utf-8")
    assert "SAFE_NORMAL_CODE" in merged
    assert "SHOULD_NOT_BE_READ" not in merged
    assert "ESCAPED_SECRET" not in merged
    assert any("跳过根目录外路径" in entry for entry in logs)


def test_extract_works_without_o_nofollow_on_windows_compat(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("WINDOWS_COMPAT_OK\n", encoding="utf-8")

    if hasattr(os, "O_NOFOLLOW"):
        monkeypatch.delattr(os, "O_NOFOLLOW")

    output = tmp_path / "merged.txt"
    results = []

    CodeExtractor().extract(
        str(project),
        [".py"],
        str(output),
        on_finished=lambda ok, msg: results.append((ok, msg)),
    )

    assert results and results[0][0] is True
    assert "WINDOWS_COMPAT_OK" in output.read_text(encoding="utf-8")
