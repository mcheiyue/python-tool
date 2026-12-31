import markdown
import os
import subprocess
from PyQt6 import sip
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QTextBrowser, QSplitter, QFileDialog, QMenu, QLabel
from PyQt6.QtPrintSupport import QPrinter
from PyQt6.QtGui import QFont, QAction, QKeySequence, QDesktopServices
# 确保 QPageSize 独立导入，避免因其他导入错误被忽略
try:
    from PyQt6.QtGui import QPageSize
except ImportError:
    QPageSize = None

from PyQt6.QtCore import Qt, QUrl, QTimer
from qfluentwidgets import (SubtitleLabel, BodyLabel, PrimaryPushButton, TextEdit,
                            FluentIcon as FIF, isDarkTheme, qconfig, ComboBox, ToolButton, PushButton,
                            CaptionLabel, InfoBarPosition)
from ui.widgets.notifications import notify_error, notify_info, notify_success, notify_warning

from core.plugins import PluginManager
from core.features.text.html_document import (
    DEFAULT_HTML_LANG,
    build_html_document,
    build_markdown_style_tag,
)
from core.features.text.html_sanitizer import sanitize_markdown_html
from core.utils.md_normalizer import normalize_markdown
from core.utils.docx_processor import DocxProcessor
from ui.threads import WorkerThread
from core.external_tools.manager import ExternalToolManager
from ui.accessibility import apply_accessible_metadata, bind_label
from ui.design_system import Colors, Spacing, bind_theme_change

class MarkdownInterface(QWidget):
    def __init__(self, parent=None, container=None):
        super().__init__(parent=parent)
        self.container = container
        self.setObjectName("markdown_interface")
        
        # 初始化插件管理器
        self.plugin_manager = container.plugin_manager if container else None
        self.config = container.config if container else None
        
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(20, 20, 20, 20)
        self.vbox.setSpacing(15)

        self.title = SubtitleLabel("Markdown 工具箱", self)
        self.desc = BodyLabel("实时预览 Markdown 并导出为 PDF/DOCX", self)
        self.desc.setTextColor("#606060", "#d0d0d0")
        self.vbox.addWidget(self.title)
        self.vbox.addWidget(self.desc)
        
        # 工具栏
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(Spacing.SM)
        
        # 背景选择
        self.bg_label = BodyLabel("导出背景:", self)
        self.bg_combo = ComboBox(self)
        self.bg_combo.addItems(["跟随主题", "白色背景"])
        self.bg_combo.setFixedWidth(120)
        bind_label(self.bg_label, self.bg_combo, description="选择导出 PDF 时的背景样式")
        
        # 导出格式选择
        self.format_label = BodyLabel("导出格式:", self)
        self.format_combo = ComboBox(self)
        self.format_combo.setFixedWidth(120)
        self.format_combo.addItem("PDF 文档", "pdf")
        self.format_combo.addItem("Word 文档", "docx")
        self.format_combo.setToolTip("选择导出的文件格式")
        bind_label(self.format_label, self.format_combo, description="选择导出的文件格式")
        
        # 引擎状态提示
        self.engine_status_label = CaptionLabel("", self)
        self.engine_status_label.setTextColor(Colors.TEXT_MUTED_LIGHT, Colors.TEXT_MUTED_DARK)
        
        # 检查能力插件 (导出能力采用异步刷新，避免主线程同步探测外部工具)
        self.docx_converter = None
        self.pdf_converter = None
        self.highlight_plugin = None
        self.math_plugin = None
        self._css_cache = {}
        self._pdf_has_engine = None
        self._capabilities_checking = False
        self._capabilities_resolved = False
        self._capabilities_generation = 0
        self._user_changed_format = False
        
        self.export_btn = PrimaryPushButton(FIF.SAVE, "导出文件", self)
        self.export_btn.setToolTip("导出为选中格式 (Ctrl+S)")
        self.export_btn.clicked.connect(self.export_file)
        
        self.toolbar.addWidget(self.bg_label)
        self.toolbar.addWidget(self.bg_combo)
        self.toolbar.addSpacing(Spacing.SM)
        self.toolbar.addWidget(self.format_label)
        self.toolbar.addWidget(self.format_combo)
        self.toolbar.addSpacing(Spacing.SM)
        self.toolbar.addWidget(self.export_btn)
        self.toolbar.addWidget(self.engine_status_label) # 添加状态标签
        self.toolbar.addStretch(1)
        
        # 监听工具状态变更 (优先从容器获取管理器以保持单例一致性)
        if hasattr(self.container, 'external_tool_manager') and self.container.external_tool_manager:
            self.tool_manager = self.container.external_tool_manager
        else:
            self.tool_manager = ExternalToolManager()
            
        self.tool_manager.signals.tool_status_changed.connect(self.on_tool_status_changed)
        
        # 快捷键
        self.save_action = QAction(self)
        self.save_action.setShortcut(QKeySequence("Ctrl+S"))
        self.save_action.triggered.connect(self.export_file)
        self.addAction(self.save_action)
        self.vbox.addLayout(self.toolbar)

        # 分割器
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # 预览渲染防抖定时器（单次触发，合并连续按键突发）
        self._preview_debounce_ms = 200
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(self._preview_debounce_ms)
        self._preview_timer.timeout.connect(self.update_preview)

        # 编辑器
        self.editor = TextEdit(self)
        self.editor.setTabChangesFocus(True)
        self.editor.setPlaceholderText("在此输入 Markdown 内容...")
        self.editor.setFont(QFont("Consolas", 11))
        apply_accessible_metadata(self.editor, "Markdown 编辑器", "输入或编辑 Markdown 源文本")
        self.editor.textChanged.connect(self._schedule_preview_update)
        
        # 预览容器
        self.preview_container = QWidget()
        self.preview_layout = QVBoxLayout(self.preview_container)
        self.preview_layout.setContentsMargins(0, 0, 0, 0)

        # 占位符
        self.placeholder_widget = QWidget()
        self.placeholder_layout = QVBoxLayout(self.placeholder_widget)
        self.placeholder_layout.addStretch(1)
        self.placeholder_label = BodyLabel("点击加载预览 (使用轻量级 QTextBrowser)", self)
        self.placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.load_btn = PrimaryPushButton("加载预览 / 启用导出", self)
        self.load_btn.setToolTip("初始化预览引擎 (Ctrl+R)")
        self.load_btn.clicked.connect(self.init_webview)
        self.placeholder_layout.addWidget(self.placeholder_label, 0, Qt.AlignmentFlag.AlignCenter)
        self.placeholder_layout.addWidget(self.load_btn, 0, Qt.AlignmentFlag.AlignCenter)
        self.placeholder_layout.addStretch(1)
        
        # 刷新/加载快捷键
        self.refresh_action = QAction(self)
        self.refresh_action.setShortcut(QKeySequence("Ctrl+R"))
        self.refresh_action.triggered.connect(self.init_webview)
        self.addAction(self.refresh_action)
        
        self.preview_layout.addWidget(self.placeholder_widget)
        
        self.webview = None
        
        # 监听主题变更（销毁时自动断开）
        bind_theme_change(self, self.update_style, apply_now=False)

        self.splitter.addWidget(self.editor)
        self.splitter.addWidget(self.preview_container)
        self.splitter.setSizes([450, 450])
        
        self.vbox.addWidget(self.splitter, 1)
        
        # 初始化样式
        self.update_style()
        
        # 延迟连接信号，防止初始化时组件未就绪导致崩溃
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)
        self.refresh_capabilities()
        self.update_ui_state() # 初始化 UI 状态
        
        # 默认文本
        default_text = "# Hello World\n\n欢迎使用 **Markdown 转 PDF** 工具！\n\n"
        
        # 如果有数学公式插件，显示示例
        if self.math_plugin:
             default_text += "### 数学公式示例\n\nEinstein's $E=mc^2$\n\n$$\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}$$\n\n"
             
        default_text += "### 代码示例\n\n```python\ndef hello():\n    print('Hello')\n```"
        self.editor.setText(default_text)

    def _schedule_preview_update(self):
        """防抖调度预览渲染，仅在预览组件已初始化时重启定时器"""
        if not self.webview:
            return
        self._preview_timer.start()

    def get_css_style(self, force_light=False):
        """根据主题返回对应的 CSS 样式（按深色模式状态与高亮插件标识缓存）"""
        is_dark = isDarkTheme() and not force_light
        hl_plugin = self.highlight_plugin
        plugin_key = (
            (id(hl_plugin), getattr(hl_plugin, "name", type(hl_plugin).__name__))
            if hl_plugin is not None
            else None
        )
        cache_key = (is_dark, plugin_key)
        cached_css = self._css_cache.get(cache_key)
        if cached_css is not None:
            return cached_css

        # 获取高亮插件 CSS (复用已缓存的能力插件)
        highlight_css = ""
        if hl_plugin:
            # 深色模式使用 monokai，浅色模式使用 default
            style_name = "monokai" if is_dark else "default"
            highlight_css = hl_plugin.get_css(style_name)

        style_tag = build_markdown_style_tag(
            dark=is_dark,
            standalone=False,
            extra_css=highlight_css,
        )
        self._css_cache[cache_key] = style_tag
        return style_tag

    def update_style(self, refresh_preview: bool = True):
        """更新组件样式以适配主题"""
        border_color = Colors.border()
        focus_color = Colors.focus_ring()
        bg_color = Colors.surface_editor()
        text_color = Colors.text_primary()
        
        self.editor.setStyleSheet(f"""
            QTextEdit {{
                border: 1px solid {border_color};
                border-radius: 8px;
                background-color: {bg_color};
                color: {text_color};
                padding: 5px;
            }}
            QTextEdit:focus {{
                border: 2px solid {focus_color};
                padding: 4px;
            }}
        """)
        
        if self.webview:
            web_bg = Colors.surface_card()
            self.webview.setStyleSheet(f"""
                QTextBrowser {{
                    background-color: {web_bg};
                    border: 1px solid {border_color};
                    border-radius: 8px;
                }}
                QTextBrowser:focus {{
                    border: 2px solid {focus_color};
                }}
            """)
            if refresh_preview:
                self.update_preview()

    def init_webview(self):
        try:
            self.webview = QTextBrowser()
            self.webview.setOpenExternalLinks(True)
            apply_accessible_metadata(
                self.webview,
                "Markdown 预览",
                "实时渲染显示当前 Markdown 文档的 HTML 预览内容",
            )
            self.update_style(refresh_preview=False)
            self.preview_layout.removeWidget(self.placeholder_widget)
            self.placeholder_widget.deleteLater()
            self.preview_layout.addWidget(self.webview)
            self.update_preview()
        except Exception as e:
            notify_error("初始化失败", f"无法加载预览组件: {e}", parent=self)

    def _build_preview_html(
        self,
        *,
        force_light: bool = False,
        title: str = "Markdown 预览",
        lang: str = DEFAULT_HTML_LANG,
    ) -> str:
        """将编辑器中的 Markdown 文本组装为无障碍完整 HTML5 文档。"""
        text = self.editor.toPlainText()
        extensions = ['markdown.extensions.tables', 'markdown.extensions.fenced_code', 'markdown.extensions.extra']

        # 使用已缓存的高亮插件
        if self.highlight_plugin:
            extensions.append('markdown.extensions.codehilite')

        html_content = sanitize_markdown_html(
            markdown.markdown(text, extensions=extensions)
        )

        # 使用已缓存的数学公式插件
        math_header = self.math_plugin.get_header_code() if self.math_plugin else ""

        css = self.get_css_style(force_light=force_light)
        return build_html_document(
            html_content,
            title=title,
            lang=lang,
            style_tag=css,
            extra_head=math_header,
        )

    def update_preview(self):
        if self._preview_timer.isActive():
            self._preview_timer.stop()
        if not self.webview:
            return

        try:
            final_html = self._build_preview_html(force_light=False, title="Markdown 预览")
            self.webview.setHtml(final_html)
        except Exception as e:
            print(f"Markdown Parsing Error: {e}")

    def export_file(self):
        # 修复：QFluentWidgets ComboBox currentData() 可能返回 None，改用 currentIndex 判断
        # Index 0: PDF ("pdf")
        # Index 1: Word ("docx")
        idx = self.format_combo.currentIndex()
        fmt = "docx" if idx == 1 else "pdf" if idx == 0 else None
        
        # 1. DOCX 导出
        if fmt == "docx":
            if not self.docx_converter:
                if self._capabilities_checking and not self._capabilities_resolved:
                    notify_info("正在检测", "正在后台检测 DOCX 转换插件，请稍候...", parent=self)
                else:
                    notify_error("组件缺失", "没有可用的 DOCX 转换插件。\n请安装 Pandoc 或其他受支持的转换工具。", parent=self)
                return
                
            path, _ = QFileDialog.getSaveFileName(self, "保存 Word 文档", "markdown_output.docx", "Word Files (*.docx)")
            if not path: return

            plugin_name = self.docx_converter.display_name
            notify_info("正在导出", f"正在使用 {plugin_name} 生成 DOCX...", parent=self)
            self.export_btn.setEnabled(False)
            self.export_btn.setText("正在导出...")

            raw_content = self.editor.toPlainText()
            normalized_content = normalize_markdown(raw_content)

            def docx_task(content, output_path):
                # 统一调用接口
                # 优化：优先使用内存流处理，避免多次文件读写导致的文件损坏或占用问题
                
                # 1. 如果插件支持直接输出字节流，则优先使用
                if hasattr(self.docx_converter, 'convert_to_docx_bytes'):
                    docx_bytes = self.docx_converter.convert_to_docx_bytes(content)
                    
                    # 2. 在内存中进行后处理 (修复首段缩进等)
                    processed_bytes = DocxProcessor.apply_custom_processing(
                        docx_bytes,
                        disable_first_para_indent=True
                    )
                    
                    # 3. 统一进行一次性写入 (原子操作)
                    with open(output_path, 'wb') as f:
                        f.write(processed_bytes)
                        
                else:
                    # 降级方案：旧的文件处理方式 (兼容未实现 bytes 接口的插件)
                    if hasattr(self.docx_converter, 'convert_to_docx'):
                         self.docx_converter.convert_to_docx(content, output_path)
                    else:
                         self.docx_converter.convert(content, output_format="docx", output_path=output_path)
                    
                    # 后处理样式 (修复首段缩进等)
                    DocxProcessor.process_file(output_path, disable_first_para_indent=True)
                    
                return output_path

            self.worker = WorkerThread(docx_task, normalized_content, path)
            self.worker.finished.connect(lambda p: self.on_export_finished(True, p))
            self.worker.error.connect(lambda e: self.on_export_finished(False, str(e)))
            self.worker.start()

        # 2. PDF 导出
        elif fmt == "pdf":
            path, _ = QFileDialog.getSaveFileName(self, "保存 PDF", "markdown_output.pdf", "PDF Files (*.pdf)")
            if not path: return
            
            # 优先使用插件 (Pandoc)，直接读取已缓存的 PDF 引擎可用性
            use_plugin = self._has_cached_pdf_engine()

            if use_plugin:
                plugin_name = self.pdf_converter.display_name
                notify_info("正在导出", f"正在使用 {plugin_name} 生成 PDF...", parent=self)
                self.export_btn.setEnabled(False)
                self.export_btn.setText("正在导出...")
                
                raw_content = self.editor.toPlainText()
                normalized_content = normalize_markdown(raw_content)
                
                def pdf_task(content, output_path):
                    # 尝试传递额外的参数以优化 PDF 输出 (如果支持)
                    # 例如: --pdf-engine=xelatex 以支持 UTF-8 (取决于系统环境，这里主要依赖插件默认配置)
                    self.pdf_converter.convert(
                        content=content,
                        output_path=output_path,
                        output_format="pdf"
                    )
                    return output_path
                    
                self.worker = WorkerThread(pdf_task, normalized_content, path)
                self.worker.finished.connect(lambda p: self.on_export_finished(True, p))
                self.worker.error.connect(lambda e: self.on_export_finished(False, str(e)))
                self.worker.start()
            
            # 降级到内置转换 (QPrinter)
            else:
                if self.pdf_converter and not use_plugin:
                     notify_warning("PDF 引擎缺失", "Pandoc 已安装但未检测到 PDF 引擎 (如 XeLaTeX)。\n已自动降级使用内置渲染引擎。", parent=self)
                else:
                     notify_info("使用内置引擎", "正在使用内置渲染引擎导出 PDF...", parent=self)
                
                if not self.webview:
                    notify_warning("未就绪", "请先加载预览以使用内置 PDF 导出", parent=self)
                    return
                try:
                    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
                    # 显式设置分辨率，防止模糊 (默认 HighResolution 有时在不同 DPI 下表现不一致)
                    printer.setResolution(300)
                    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
                    printer.setOutputFileName(path)
                    
                    # 设置页面大小为 A4 (带异常保护，防止旧环境未重启导致的 NameError)
                    try:
                        if 'QPageSize' in globals() and QPageSize:
                            printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
                    except (NameError, TypeError, AttributeError):
                        print("Warning: QPageSize not available, skipping page size setting. Please restart app.")
                    
                    # 临时渲染一份白色背景的 HTML 用于打印 (如果需要)
                    force_light = self.bg_combo.currentText() == "白色背景"
                    if force_light:
                        temp_browser = QTextBrowser()
                        print_html = self._build_preview_html(force_light=True, title="Markdown 导出")
                        temp_browser.setHtml(print_html)
                        temp_browser.print(printer)
                        temp_browser.deleteLater()
                    else:
                        if self._preview_timer.isActive():
                            self.update_preview()
                        self.webview.print(printer)
                        
                    self.on_export_finished(True, path)
                except Exception as e:
                    notify_error("导出失败", str(e), parent=self)

        else:
            notify_error("导出失败", f"未知的导出格式: {fmt}\n请重新选择格式。", parent=self)

    def on_export_finished(self, success, message):
        self.export_btn.setEnabled(True)
        self.export_btn.setText("导出文件")
        
        if success:
            path = message
            actions = []
            if path and os.path.exists(path):
                # 强制转换为绝对路径，确保系统能正确打开文件
                abs_path = os.path.abspath(path)
                
                def open_file(file_path):
                    """使用最可靠的方式打开文件（避免环境变量继承问题）"""
                    def do_open():
                        try:
                            # 确保文件存在且可读
                            if not os.path.exists(file_path):
                                notify_error("文件不存在", "导出的文件似乎已被删除或移动", parent=self)
                                return
                                
                            if os.name == 'nt':
                                # 使用 explorer.exe 打开文件，避免 Qt 环境变量被子进程继承
                                # explorer.exe 是系统进程，不会继承当前进程的环境变量
                                subprocess.Popen(['explorer', file_path], shell=False)
                            else:
                                QDesktopServices.openUrl(QUrl.fromLocalFile(file_path))
                        except Exception as e:
                            notify_error("打开失败", str(e), parent=self)
                    
                    # 使用 QTimer 延迟执行，确保文件完全写入
                    QTimer.singleShot(300, do_open)

                def open_folder(folder_path):
                    """打开所在目录"""
                    try:
                        if os.name == 'nt':
                            # 使用 explorer.exe 打开目录
                            subprocess.Popen(['explorer', folder_path], shell=False)
                        else:
                            QDesktopServices.openUrl(QUrl.fromLocalFile(folder_path))
                    except Exception as e:
                         notify_error("打开目录失败", str(e), parent=self)

                # 增加样式以确保按钮紧凑
                open_btn = PushButton("打开")
                open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                open_btn.clicked.connect(lambda: open_file(abs_path))
                
                folder_btn = PushButton("目录")
                folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                folder_btn.clicked.connect(lambda: open_folder(os.path.dirname(abs_path)))
                
                actions.extend([open_btn, folder_btn])

            notify_success(
                title="导出成功",
                content=f"文件已保存到: {os.path.basename(path)}",
                position=InfoBarPosition.TOP_RIGHT, # 明确位置
                parent=self,
                actions=actions,
            )
        else:
            notify_error("导出失败", message, parent=self)

    _EXPORT_CAPABILITIES = ("markdown_to_docx", "markdown_to_pdf")
    _PREVIEW_CAPABILITIES = ("syntax_highlight", "math_render")

    @staticmethod
    def _read_cached_pdf_engine(converter) -> bool:
        """非阻塞读取插件缓存的 PDF 引擎可用性，避免主线程触发 PATH 扫描。"""
        if converter is None:
            return False
        if hasattr(converter, "cached_has_pdf_engine"):
            cached = converter.cached_has_pdf_engine
            return bool(cached) if cached is not None else False
        if "has_pdf_engine" in getattr(type(converter), "__dict__", {}):
            return bool(converter.has_pdf_engine)
        return True

    def _has_cached_pdf_engine(self) -> bool:
        """返回已缓存的 PDF 引擎可用性状态。"""
        if self.pdf_converter is None:
            return False
        if self._pdf_has_engine is not None:
            return self._pdf_has_engine
        return self._read_cached_pdf_engine(self.pdf_converter)

    def _get_export_external_tools(self) -> set:
        """获取导出能力插件依赖的外部工具名称集合。"""
        if self.plugin_manager and hasattr(self.plugin_manager, "get_required_external_tools"):
            return set(self.plugin_manager.get_required_external_tools(self._EXPORT_CAPABILITIES))
        return {"pandoc"}

    def _is_preview_plugin_signal(self, name: str) -> bool:
        """判断状态变更信号是否对应内置预览插件（如代码高亮、数学公式）。"""
        preview_names = {"highlight", "mathjax"}
        for plugin in (self.highlight_plugin, self.math_plugin):
            plugin_name = getattr(plugin, "name", None)
            if plugin_name:
                preview_names.add(plugin_name)
        return name in preview_names

    def _on_format_changed(self, _index=None):
        """记录用户主动切换格式并刷新 UI 状态。"""
        self._user_changed_format = True
        self.update_ui_state()

    def _refresh_preview_plugins(self):
        """刷新内置预览插件（纯内存检查，不触发外部工具探测）并清空 CSS 缓存。"""
        if self.plugin_manager:
            self.highlight_plugin = self.plugin_manager.get_preferred_plugin("syntax_highlight", self.config)
            self.math_plugin = self.plugin_manager.get_preferred_plugin("math_render", self.config)
        else:
            self.highlight_plugin = None
            self.math_plugin = None
        self._css_cache.clear()

    def _apply_export_capabilities(self, docx_converter, pdf_converter):
        """应用已解析的导出能力插件并更新 UI 状态。"""
        was_resolved = self._capabilities_resolved
        self.docx_converter = docx_converter
        self.pdf_converter = pdf_converter
        self._pdf_has_engine = self._read_cached_pdf_engine(pdf_converter)
        self._capabilities_checking = False
        self._capabilities_resolved = True

        # 首次解析完成且用户尚未手动切换格式时，若有 DOCX 转换器则默认选中 DOCX
        if (
            not was_resolved
            and not self._user_changed_format
            and self.docx_converter is not None
            and self.format_combo.currentIndex() != 1
        ):
            self.format_combo.blockSignals(True)
            try:
                self.format_combo.setCurrentIndex(1)
            finally:
                self.format_combo.blockSignals(False)

        self.update_ui_state()

    def refresh_capabilities(self):
        """刷新插件能力：内置预览插件直接解析，导出插件通过异步接口解析并缓存。"""
        self._capabilities_generation += 1
        generation = self._capabilities_generation
        self._refresh_preview_plugins()

        if not self.plugin_manager:
            self.docx_converter = None
            self.pdf_converter = None
            self._pdf_has_engine = False
            self._capabilities_checking = False
            self._capabilities_resolved = True
            return

        if hasattr(self.plugin_manager, "resolve_capabilities_async"):
            # 重新检测期间保留已有就绪状态，避免后台刷新时导出按钮闪烁禁用
            self._capabilities_checking = True
            if not self._capabilities_resolved:
                self.update_ui_state()

            def _apply(resolved, request=generation):
                if request != self._capabilities_generation or sip.isdeleted(self):
                    return
                self._apply_export_capabilities(
                    resolved.get("markdown_to_docx"),
                    resolved.get("markdown_to_pdf"),
                )

            self.plugin_manager.resolve_capabilities_async(
                self._EXPORT_CAPABILITIES,
                _apply,
                config=self.config,
            )
            return

        # 兼容仅实现 get_preferred_plugin 的轻量测试桩对象
        docx_converter = self.plugin_manager.get_preferred_plugin("markdown_to_docx", self.config)
        pdf_converter = self.plugin_manager.get_preferred_plugin("markdown_to_pdf", self.config)
        self._apply_export_capabilities(docx_converter, pdf_converter)

    def on_tool_status_changed(self, name):
        """外部工具状态变更时仅对相关工具触发异步能力刷新，忽略无关工具信号。"""
        if name in self._get_export_external_tools():
            self.refresh_capabilities()
        elif self._is_preview_plugin_signal(name):
            self._refresh_preview_plugins()
            self.update_ui_state()

    def closeEvent(self, event):
        """组件关闭时使未完成的异步能力回调失效并停止防抖定时器"""
        self._capabilities_generation += 1
        if hasattr(self, "_preview_timer") and self._preview_timer.isActive():
            self._preview_timer.stop()
        super().closeEvent(event)

    def update_ui_state(self):
        """更新 UI 状态提示（仅读取已缓存的插件与 PDF 引擎状态）"""
        idx = self.format_combo.currentIndex()
        fmt = "docx" if idx == 1 else "pdf" if idx == 0 else None
        
        if fmt == "docx":
            if self.docx_converter:
                plugin_name = self.docx_converter.display_name
                self.engine_status_label.setText(f"引擎: {plugin_name} (增强)")
                self.export_btn.setEnabled(True)
                self.export_btn.setToolTip(f"使用 {plugin_name} 导出 Word 文档")
            elif self._capabilities_checking and not self._capabilities_resolved:
                self.engine_status_label.setText("引擎: 正在检测...")
                self.export_btn.setEnabled(False)
                self.export_btn.setToolTip("正在后台检测可用导出插件，请稍候...")
            else:
                self.engine_status_label.setText("引擎: 不可用 (缺失插件)")
                self.export_btn.setEnabled(False) # 禁用导出按钮
                self.export_btn.setToolTip("需要安装 Pandoc 插件才能导出 Word 文档")
                
        elif fmt == "pdf":
            if self._capabilities_checking and not self._capabilities_resolved:
                self.engine_status_label.setText("引擎: 正在检测...")
                self.export_btn.setEnabled(True)
                self.export_btn.setToolTip("正在后台检测 Pandoc 与 PDF 引擎")
                return

            has_engine = self._has_cached_pdf_engine()

            if has_engine:
                plugin_name = self.pdf_converter.display_name
                self.engine_status_label.setText(f"引擎: {plugin_name} (增强)")
                self.export_btn.setEnabled(True)
                self.export_btn.setToolTip(f"使用 {plugin_name} 导出 PDF (支持复杂排版)")
            else:
                reason = "(缺少 PDF 引擎)" if self.pdf_converter else "(内置)"
                self.engine_status_label.setText(f"引擎: 内置组件 {reason}")
                self.export_btn.setEnabled(True)
                self.export_btn.setToolTip("使用内置浏览器引擎导出 PDF (不支持复杂排版)")
