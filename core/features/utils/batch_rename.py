"""
批量文件重命名引擎
支持模板变量的批量重命名功能
"""
from concurrent.futures import CancelledError
import os
import re
import threading
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Set, Tuple

_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*]')


def scan_folder_files(
    folder: str,
    *,
    max_files: int = 10000,
    max_depth: int = 10,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[List[str], bool, bool]:
    """在后台递归扫描文件夹中的文件，支持文件数、递归深度与协作式取消限制。"""
    files: List[str] = []
    depth_exceeded = False
    max_exceeded = False

    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError()

    for root, dirs, filenames in os.walk(folder, followlinks=False):  # 不跟随符号链接
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()

        # 计算当前深度
        depth = root.replace(folder, '').count(os.sep)

        if depth >= max_depth:
            depth_exceeded = True
            dirs.clear()  # 阻止继续深入
            continue

        for filename in filenames:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            if len(files) >= max_files:
                max_exceeded = True
                break
            files.append(os.path.join(root, filename))

        if max_exceeded:
            break

    return files, max_exceeded, depth_exceeded


def filter_existing_files(
    paths: Sequence[str],
    *,
    cancel_event: Optional[threading.Event] = None,
) -> List[str]:
    """在后台过滤存在的文件路径，支持协作式取消。"""
    valid: List[str] = []
    for path in paths:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()
        if os.path.isfile(path):
            valid.append(path)
    return valid


class BatchRenamer:
    """
    批量文件重命名引擎
    
    支持的模板变量:
    - {name}: 原文件名（不含扩展名）
    - {ext}: 扩展名（不含点号）
    - {index}: 序号 (01, 02, ...)
    - {index3}: 三位序号 (001, 002, ...)
    - {date}: 日期 (YYYYMMDD)
    - {time}: 时间 (HHMMSS)
    - {datetime}: 日期时间 (YYYYMMDD_HHMMSS)
    """

    def _prepare_template(self, template: str) -> Tuple[str, bool, bool, bool, bool]:
        """预解析模板占位符并一次性完成时间变量格式化"""
        has_name = '{name}' in template
        has_ext = '{ext}' in template
        has_index = '{index}' in template
        has_index3 = '{index3}' in template
        has_date = '{date}' in template
        has_time = '{time}' in template
        has_datetime = '{datetime}' in template

        prepared = template
        if has_date or has_time or has_datetime:
            now = datetime.now()
            if has_date:
                prepared = prepared.replace('{date}', now.strftime('%Y%m%d'))
            if has_time:
                prepared = prepared.replace('{time}', now.strftime('%H%M%S'))
            if has_datetime:
                prepared = prepared.replace('{datetime}', now.strftime('%Y%m%d_%H%M%S'))

        return prepared, has_name, has_ext, has_index, has_index3

    def _apply_prepared_template(
        self,
        basename: str,
        prepared_template: str,
        has_name: bool,
        has_ext: bool,
        has_index: bool,
        has_index3: bool,
        index: int,
    ) -> str:
        """使用预解析后的模板上下文生成单个文件的新文件名"""
        name, ext = os.path.splitext(basename)

        result = prepared_template
        if has_name:
            result = result.replace('{name}', name)
        if has_ext:
            result = result.replace('{ext}', ext.lstrip('.'))
        if has_index:
            result = result.replace('{index}', f"{index:02d}")
        if has_index3:
            result = result.replace('{index3}', f"{index:03d}")

        # 如果模板中没有扩展名，自动添加
        if not has_ext and not result.endswith(ext):
            result += ext

        # 清理非法字符（Windows 文件名限制）
        return _ILLEGAL_CHARS_RE.sub('_', result)
    
    def preview(
        self,
        files: Sequence[str],
        template: str,
        start_index: int = 1,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[Dict]:
        """
        预览重命名结果
        
        :param files: 文件路径列表
        :param template: 重命名模板
        :param start_index: 起始序号
        :param cancel_event: 可选的协作式取消事件
        :return: 重命名计划列表
        """
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError()

        results = []
        if not files:
            return results

        prepared_template, has_name, has_ext, has_index, has_index3 = self._prepare_template(template)
        dir_entries_cache: Dict[str, Optional[Set[str]]] = {}
        
        for i, path in enumerate(files):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError()
            try:
                basename = os.path.basename(path)
                new_name = self._apply_prepared_template(
                    basename,
                    prepared_template,
                    has_name,
                    has_ext,
                    has_index,
                    has_index3,
                    start_index + i,
                )
                dir_path = os.path.dirname(path)
                new_path = os.path.join(dir_path, new_name)
                
                # 检查冲突
                conflict = False
                conflict_msg = ""
                
                if new_path == path:
                    conflict = True
                    conflict_msg = "与原文件名相同"
                else:
                    dir_key = os.path.normcase(dir_path)
                    if dir_key not in dir_entries_cache:
                        if cancel_event is not None and cancel_event.is_set():
                            raise CancelledError()
                        try:
                            dir_entries_cache[dir_key] = {
                                os.path.normcase(entry)
                                for entry in os.listdir(dir_path or ".")
                            }
                        except OSError:
                            dir_entries_cache[dir_key] = None

                    existing_entries = dir_entries_cache[dir_key]
                    if existing_entries is not None and new_name not in ("", ".", ".."):
                        if os.path.normcase(new_name) in existing_entries:
                            conflict = True
                            conflict_msg = "目标文件已存在"
                    elif os.path.exists(new_path):
                        conflict = True
                        conflict_msg = "目标文件已存在"
                
                results.append({
                    'original': path,
                    'original_name': basename,
                    'new_name': new_name,
                    'new_path': new_path,
                    'conflict': conflict,
                    'conflict_msg': conflict_msg
                })
            except CancelledError:
                raise
            except Exception as e:
                results.append({
                    'original': path,
                    'original_name': os.path.basename(path),
                    'new_name': f"错误: {str(e)}",
                    'new_path': '',
                    'conflict': True,
                    'conflict_msg': str(e)
                })
        
        return results
    
    def execute(
        self,
        rename_plan: List[Dict],
        *,
        on_log=None,
        on_progress=None,
    ) -> Tuple[int, int]:
        """
        执行重命名
        
        :param rename_plan: 由 preview() 生成的重命名计划
        :param on_log: 日志回调 (msg)，可选
        :param on_progress: 进度回调 (current, total, message)，可选
        :return: (成功数, 失败数)
        """
        success, fail = 0, 0
        total = len(rename_plan)
        
        for i, item in enumerate(rename_plan):
            try:
                # 跳过有冲突的项
                if item.get('conflict', False):
                    if on_log:
                        on_log(f"⏭️ 跳过: {item['original_name']} ({item['conflict_msg']})")
                    if on_progress:
                        on_progress(i + 1, total, f"跳过: {item['original_name']}")
                    fail += 1
                    continue
                
                # 执行重命名
                os.rename(item['original'], item['new_path'])
                if on_log:
                    on_log(f"✅ {item['original_name']} → {item['new_name']}")
                if on_progress:
                    on_progress(i + 1, total, f"已重命名: {item['new_name']}")
                success += 1
                
            except Exception as e:
                if on_log:
                    on_log(f"❌ 失败: {item['original_name']} - {str(e)}")
                if on_progress:
                    on_progress(i + 1, total, f"失败: {item['original_name']}")
                fail += 1
        
        return success, fail
    
    def _apply_template(self, path: str, template: str, index: int) -> str:
        """
        应用重命名模板
        
        :param path: 文件路径
        :param template: 模板字符串
        :param index: 当前序号
        :return: 新文件名
        """
        prepared_template, has_name, has_ext, has_index, has_index3 = self._prepare_template(template)
        return self._apply_prepared_template(
            os.path.basename(path),
            prepared_template,
            has_name,
            has_ext,
            has_index,
            has_index3,
            index,
        )
    
    def validate_template(self, template: str) -> Tuple[bool, str]:
        """
        验证模板格式
        
        :param template: 模板字符串
        :return: (是否有效, 错误信息)
        """
        if not template or template.strip() == '':
            return False, "模板不能为空"
        
        # 检查是否包含至少一个变量
        valid_vars = ['{name}', '{ext}', '{index}', '{index3}', '{date}', '{time}', '{datetime}']
        has_var = any(var in template for var in valid_vars)
        
        if not has_var:
            return False, "模板必须包含至少一个变量"
        
        # 检查未闭合的花括号
        open_count = template.count('{')
        close_count = template.count('}')
        if open_count != close_count:
            return False, "花括号不匹配"
        
        return True, ""