import os
import statistics
import time
import pytest
from datetime import datetime
from core.features.utils.batch_rename import BatchRenamer

class TestBatchRenamer:
    @pytest.fixture
    def renamer(self):
        return BatchRenamer()

    def test_template_parsing(self, renamer):
        """测试模板解析逻辑"""
        path = "test_file.txt"
        
        # 测试基本变量
        assert renamer._apply_template(path, "{name}_backup", 1) == "test_file_backup.txt"
        assert renamer._apply_template(path, "{name}.{ext}", 1) == "test_file.txt"
        
        # 测试序号
        assert renamer._apply_template(path, "{name}_{index}", 5) == "test_file_05.txt"
        
        # 测试日期时间 (仅验证格式长度)
        result = renamer._apply_template(path, "{date}_{time}", 1)
        # YYYYMMDD_HHMMSS (15) + .txt (4) = 19
        assert len(result) == 8 + 1 + 6 + 4
        
    def test_preview_generation(self, renamer):
        """测试预览生成"""
        files = ["/tmp/a.txt", "/tmp/b.jpg"]
        template = "file_{index}"
        
        results = renamer.preview(files, template, start_index=1)
        
        assert len(results) == 2
        assert results[0]['new_name'] == "file_01.txt"
        assert results[1]['new_name'] == "file_02.jpg"
        assert results[0]['original'] == "/tmp/a.txt"
    
    def test_index3_format(self, renamer):
        """测试三位数序号格式"""
        path = "file.txt"
        result = renamer._apply_template(path, "doc_{index3}", 99)
        assert result == "doc_099.txt"
        
        result = renamer._apply_template(path, "doc_{index3}", 1)
        assert result == "doc_001.txt"
    
    def test_datetime_combined(self, renamer):
        """测试日期时间组合变量"""
        path = "file.txt"
        result = renamer._apply_template(path, "backup_{datetime}", 1)
        # 格式: backup_YYYYMMDD_HHMMSS.txt
        # backup_ = 7, YYYYMMDD_HHMMSS = 15, .txt = 4, total = 26
        assert len(result) == 26
        assert result.startswith("backup_")
        assert result.endswith(".txt")
        # 验证格式
        assert "_" in result[7:]  # datetime 部分包含下划线
    
    def test_extension_handling(self, renamer):
        """测试扩展名处理"""
        # 无扩展名的文件
        path = "README"
        result = renamer._apply_template(path, "{name}_copy", 1)
        assert result == "README_copy"
        
        # 多点文件名
        path = "archive.tar.gz"
        result = renamer._apply_template(path, "{name}_backup", 1)
        assert result == "archive.tar_backup.gz"
    
    def test_special_characters_sanitization(self, renamer):
        """测试特殊字符清理"""
        # 包含非法字符的模板
        template = "{name}_<new>|version?"
        path = "file.txt"
        result = renamer._apply_template(path, template, 1)
        # 非法字符应被替换为下划线
        assert "<" not in result
        assert "|" not in result
        assert "?" not in result
    
    def test_empty_template(self, renamer):
        """测试空模板"""
        path = "file.txt"
        result = renamer._apply_template(path, "", 1)
        # 空模板应返回原扩展名
        assert result == ".txt"
    
    def test_no_variables_template(self, renamer):
        """测试无变量的固定模板"""
        path = "file.txt"
        result = renamer._apply_template(path, "static_name", 1)
        assert result == "static_name.txt"
    
    def test_preview_with_conflicts(self, renamer):
        """测试预览时的名称冲突检测"""
        # 两个文件会生成相同的新名称
        files = ["/tmp/a.txt", "/tmp/b.txt"]
        template = "same_name"
        
        results = renamer.preview(files, template, start_index=1)
        
        # 两个文件会生成相同的名称
        assert results[0]['new_name'] == results[1]['new_name']
    
    def test_execute_success(self, renamer, tmp_path):
        """测试实际重命名成功"""
        # 创建测试文件
        file1 = tmp_path / "old1.txt"
        file2 = tmp_path / "old2.txt"
        file1.write_text("content1")
        file2.write_text("content2")
        
        # 生成重命名计划（使用 preview 方法生成完整的数据结构）
        files = [str(file1), str(file2)]
        template = "new{index}"
        rename_plan = renamer.preview(files, template, start_index=1)
        
        # 执行重命名
        success, fail = renamer.execute(rename_plan)
        
        assert success == 2
        assert fail == 0
        assert (tmp_path / "new01.txt").exists()
        assert (tmp_path / "new02.txt").exists()
        assert not file1.exists()
        assert not file2.exists()
    
    def test_execute_partial_failure(self, renamer, tmp_path):
        """测试部分失败的情况"""
        # 创建一个存在的文件和一个不存在的文件路径
        file1 = tmp_path / "file1.txt"
        file1.write_text("content")
        file2_nonexist = tmp_path / "nonexistent.txt"
        
        # 使用 preview 生成计划
        files = [str(file1), str(file2_nonexist)]
        template = "renamed{index}"
        rename_plan = renamer.preview(files, template, start_index=1)
        
        success, fail = renamer.execute(rename_plan)
        
        # 第一个成功，第二个因为文件不存在而失败
        assert success == 1
        assert fail == 1
        assert (tmp_path / "renamed01.txt").exists()
    
    def test_unicode_filename(self, renamer):
        """测试 Unicode 文件名"""
        path = "测试文件.txt"
        result = renamer._apply_template(path, "{name}_副本", 1)
        assert result == "测试文件_副本.txt"
    
    def test_long_filename(self, renamer):
        """测试长文件名"""
        long_name = "a" * 200 + ".txt"
        result = renamer._apply_template(long_name, "{name}_{index}", 1)
        # 结果应包含所有字符
        assert "a" * 200 in result
        assert result.endswith(".txt")
    
    def test_start_index_custom(self, renamer):
        """测试自定义起始序号"""
        files = ["/tmp/a.txt", "/tmp/b.txt", "/tmp/c.txt"]
        template = "file_{index}"
        
        # 从 10 开始
        results = renamer.preview(files, template, start_index=10)
        
        assert results[0]['new_name'] == "file_10.txt"
        assert results[1]['new_name'] == "file_11.txt"
        assert results[2]['new_name'] == "file_12.txt"
    
    def test_mixed_extensions(self, renamer):
        """测试混合扩展名的文件"""
        files = [
            "/tmp/doc.pdf",
            "/tmp/image.png",
            "/tmp/data.xlsx",
            "/tmp/README"  # 无扩展名
        ]
        template = "file_{index}"
        
        results = renamer.preview(files, template, start_index=1)
        
        assert results[0]['new_name'] == "file_01.pdf"
        assert results[1]['new_name'] == "file_02.png"
        assert results[2]['new_name'] == "file_03.xlsx"
        assert results[3]['new_name'] == "file_04"  # 保持无扩展名

    def test_preview_lists_each_unique_directory_once(self, renamer, tmp_path, monkeypatch):
        """每个唯一目标目录仅调用一次 os.listdir，且无需逐文件调用 os.path.exists"""
        dir_a = tmp_path / "dir_a"
        dir_b = tmp_path / "dir_b"
        dir_a.mkdir()
        dir_b.mkdir()

        a1 = dir_a / "a1.txt"
        a2 = dir_a / "a2.txt"
        a_existing = dir_a / "item_02.txt"
        b1 = dir_b / "b1.txt"
        b2 = dir_b / "b2.txt"
        for p in (a1, a2, a_existing, b1, b2):
            p.write_text("x", encoding="utf-8")

        listdir_calls = []
        real_listdir = os.listdir

        def tracking_listdir(path="."):
            listdir_calls.append(path)
            return real_listdir(path)

        exists_calls = []

        def forbidden_exists(path):
            exists_calls.append(path)
            return False

        monkeypatch.setattr(os, "listdir", tracking_listdir)
        monkeypatch.setattr(os.path, "exists", forbidden_exists)

        files = [str(a1), str(a2), str(b1), str(b2)]
        results = renamer.preview(files, "item_{index}", start_index=1)

        assert len(listdir_calls) == 2
        assert exists_calls == []
        assert results[0]["conflict"] is False
        assert results[1]["conflict"] is True
        assert results[1]["conflict_msg"] == "目标文件已存在"
        assert results[2]["conflict"] is False
        assert results[3]["conflict"] is False

    def test_preview_same_name_conflict(self, renamer, tmp_path):
        """生成文件名与原文件名相同时应标记为与原文件名相同"""
        f1 = tmp_path / "same.txt"
        f1.write_text("x", encoding="utf-8")

        results = renamer.preview([str(f1)], "{name}", start_index=1)
        assert len(results) == 1
        assert results[0]["conflict"] is True
        assert results[0]["conflict_msg"] == "与原文件名相同"

    def test_preview_falls_back_to_exists_on_listdir_oserror(self, renamer, tmp_path, monkeypatch):
        """目录不存在或不可读导致 os.listdir 抛出 OSError 时应回退到 os.path.exists"""
        missing_dir = tmp_path / "missing_dir"
        f1 = missing_dir / "a.txt"
        f2 = missing_dir / "b.txt"

        target_existing = str(missing_dir / "out_02.txt")
        exists_calls = []

        def fake_exists(path):
            exists_calls.append(path)
            return path == target_existing

        monkeypatch.setattr(os.path, "exists", fake_exists)

        results = renamer.preview([str(f1), str(f2)], "out_{index}", start_index=1)

        assert len(exists_calls) == 2
        assert results[0]["conflict"] is False
        assert results[1]["conflict"] is True
        assert results[1]["conflict_msg"] == "目标文件已存在"

    def test_preview_case_normalized_conflict_detection(self, renamer, tmp_path, monkeypatch):
        """通过 os.path.normcase 归一化文件名以正确检测大小写不敏感冲突"""
        src = tmp_path / "source.txt"
        existing = tmp_path / "Target_01.txt"
        src.write_text("x", encoding="utf-8")
        existing.write_text("y", encoding="utf-8")

        monkeypatch.setattr(os.path, "normcase", lambda p: p.lower())

        results = renamer.preview([str(src)], "target_{index}", start_index=1)

        assert len(results) == 1
        assert results[0]["new_name"] == "target_01.txt"
        assert results[0]["conflict"] is True
        assert results[0]["conflict_msg"] == "目标文件已存在"

    def test_preview_isolates_single_item_exception(self, renamer, tmp_path, monkeypatch):
        """单文件预览异常不应中断其余文件的预览"""
        f1 = tmp_path / "good1.txt"
        f2 = tmp_path / "bad.txt"
        f3 = tmp_path / "good2.txt"
        for p in (f1, f2, f3):
            p.write_text("x", encoding="utf-8")

        real_dirname = os.path.dirname

        def flaky_dirname(p):
            if p == str(f2):
                raise RuntimeError("simulated path error")
            return real_dirname(p)

        monkeypatch.setattr(os.path, "dirname", flaky_dirname)

        results = renamer.preview([str(f1), str(f2), str(f3)], "ok_{index}", start_index=1)

        assert len(results) == 3
        assert results[0]["conflict"] is False
        assert results[0]["new_name"] == "ok_01.txt"
        assert results[1]["conflict"] is True
        assert "simulated path error" in results[1]["conflict_msg"]
        assert results[1]["new_path"] == ""
        assert results[2]["conflict"] is False
        assert results[2]["new_name"] == "ok_03.txt"

    def test_preview_empty_files_list(self, renamer, monkeypatch):
        """空文件列表应直接返回空结果且不触碰文件系统"""
        def fail_listdir(_path="."):
            raise AssertionError("os.listdir should not be called for empty file list")

        monkeypatch.setattr(os, "listdir", fail_listdir)
        assert renamer.preview([], "{name}_{index}") == []

    def test_preview_5000_files_benchmark(self, renamer, tmp_path):
        """5,000 文件规模预览基准测试：验证输出正确性与低延迟"""
        files = []
        for i in range(5000):
            p = tmp_path / f"sample_{i:04d}.txt"
            p.touch()
            files.append(str(p))

        # 制造 1 个目标文件已存在冲突
        (tmp_path / "sample_0000_01.txt").touch()

        for template in ("{name}_{index}", "{date}_{name}_{index3}"):
            timings_ms = []
            results = None
            for _ in range(3):
                t0 = time.perf_counter()
                results = renamer.preview(files, template, start_index=1)
                timings_ms.append((time.perf_counter() - t0) * 1000.0)

            assert results is not None
            assert len(results) == 5000
            if template == "{name}_{index}":
                assert results[0]["conflict"] is True
                assert results[0]["conflict_msg"] == "目标文件已存在"
                assert results[1]["conflict"] is False
            median_ms = statistics.median(timings_ms)
            # 宽松上限防止慢速 CI 抖动，同时防止性能回退到逐文件 stat 水平
            assert median_ms < 500.0, f"{template} 5000-file median={median_ms:.2f}ms"


class TestBatchRenameInterfaceUI:
    @pytest.fixture
    def interface(self, qapp, monkeypatch):
        import ui.interfaces.utils.batch_rename_interface as mod

        # 屏蔽弹窗通知，避免无头环境下 InfoBar 干扰测试
        monkeypatch.setattr(mod, "notify_success", lambda *a, **kw: None)
        monkeypatch.setattr(mod, "notify_warning", lambda *a, **kw: None)
        monkeypatch.setattr(mod, "notify_error", lambda *a, **kw: None)
        monkeypatch.setattr(mod, "notify_info", lambda *a, **kw: None)

        page = mod.BatchRenameInterface()
        page._template_change_timer.setInterval(20)
        yield page
        page._template_change_timer.stop()
        page.deleteLater()

    def test_consecutive_edits_reset_table_once_and_reuse_items(self, interface, qtbot, tmp_path, monkeypatch):
        """有效预览后连续编辑模板/序号仅重置表格一次，且复用单元格对象并禁用执行按钮"""
        f1 = tmp_path / "alpha.txt"
        f2 = tmp_path / "beta.txt"
        f1.write_text("1", encoding="utf-8")
        f2.write_text("2", encoding="utf-8")

        interface.on_files_added([str(f1), str(f2)])
        assert interface.table.rowCount() == 2
        assert interface.execute_btn.isEnabled() is False

        # 记录初始单元格对象引用
        item_0_1 = interface.table.item(0, 1)
        item_0_2 = interface.table.item(0, 2)
        assert item_0_1 is not None and item_0_2 is not None

        # 尚未预览前编辑模板不应触发表格重置
        reset_count = 0
        orig_on_template_changed = interface.on_template_changed

        def counted_on_template_changed():
            nonlocal reset_count
            if interface._preview_valid:
                reset_count += 1
            orig_on_template_changed()

        interface._template_change_timer.timeout.disconnect()
        interface._template_change_timer.timeout.connect(counted_on_template_changed)

        interface.template_edit.setText("{name}_{index}_a")
        qtbot.wait(50)
        assert reset_count == 0
        assert interface.table.item(0, 2).text() == "待预览"

        # 执行一次有效预览
        interface.preview_rename()
        assert interface.execute_btn.isEnabled() is True
        assert interface.table.item(0, 1) is item_0_1
        assert interface.table.item(0, 2) is item_0_2
        assert interface.table.item(0, 2).text() == "✅ 就绪"

        # 连续多次修改 template_edit：应立即禁用执行按钮，防抖后仅重置一次
        for suffix in ("1", "12", "123", "1234", "12345"):
            interface.template_edit.setText(f"{{name}}_{{index}}_{suffix}")
            assert interface.execute_btn.isEnabled() is False

        qtbot.wait(60)
        assert reset_count == 1
        assert interface.execute_btn.isEnabled() is False
        assert interface.table.item(0, 1) is item_0_1
        assert interface.table.item(0, 2) is item_0_2
        assert interface.table.item(0, 1).text() == ""
        assert interface.table.item(0, 2).text() == "模板已更改，请重新预览"

        # 脏状态下继续编辑 template_edit 和 index_edit 不应再次重置表格
        interface.template_edit.setText("{name}_{index3}")
        interface.index_edit.setText("10")
        qtbot.wait(60)
        assert reset_count == 1
        assert interface.execute_btn.isEnabled() is False

        # 重新预览后再修改 index_edit，应再次禁用执行按钮并仅重置一次
        interface.preview_rename()
        assert interface.execute_btn.isEnabled() is True
        interface.index_edit.setText("20")
        assert interface.execute_btn.isEnabled() is False
        qtbot.wait(60)
        assert reset_count == 2
        assert interface.table.item(0, 2).text() == "模板已更改，请重新预览"

    def test_reused_item_clears_stale_foreground_color(self, interface, tmp_path):
        """复用 QTableWidgetItem 时，从冲突态切换到就绪/脏状态应清理旧前景色"""
        from PyQt6.QtCore import Qt

        f1 = tmp_path / "dup.txt"
        f1.write_text("1", encoding="utf-8")
        interface.on_files_added([str(f1)])

        # 先触发同名冲突（红字 #C42B1C）
        interface.template_edit.setText("{name}")
        interface.preview_rename()
        col1_item = interface.table.item(0, 1)
        col2_item = interface.table.item(0, 2)
        assert col1_item.foreground().color().name().upper() == "#C42B1C"
        assert col2_item.foreground().color().name().upper() == "#C42B1C"

        # 改为无冲突模板重新预览：复用同一对象，col1 前景色应被重置，col2 应为绿色 #107C10
        interface.template_edit.setText("{name}_{index}")
        interface.preview_rename()
        assert interface.table.item(0, 1) is col1_item
        assert interface.table.item(0, 2) is col2_item
        assert col1_item.data(Qt.ItemDataRole.ForegroundRole) is None
        assert col2_item.foreground().color().name().upper() == "#107C10"

        # 触发模板变更重置：col2 前景色也应恢复默认
        interface.on_template_changed()
        assert col2_item.data(Qt.ItemDataRole.ForegroundRole) is None

    def test_table_updates_enabled_restored_on_error(self, interface, tmp_path, monkeypatch):
        """update_file_list / preview_rename / on_template_changed 内部抛异常时均应恢复 table.updatesEnabled()"""
        f1 = tmp_path / "err.txt"
        f1.write_text("1", encoding="utf-8")
        interface.on_files_added([str(f1)])
        interface.preview_rename()
        assert interface.table.updatesEnabled() is True

        def boom(*_args, **_kwargs):
            raise RuntimeError("forced table update error")

        monkeypatch.setattr(interface, "_set_table_item", boom)

        with pytest.raises(RuntimeError, match="forced table update error"):
            interface.update_file_list()
        assert interface.table.updatesEnabled() is True

        with pytest.raises(RuntimeError, match="forced table update error"):
            interface.preview_rename()
        assert interface.table.updatesEnabled() is True

        interface._preview_valid = True
        with pytest.raises(RuntimeError, match="forced table update error"):
            interface.on_template_changed()
        assert interface.table.updatesEnabled() is True