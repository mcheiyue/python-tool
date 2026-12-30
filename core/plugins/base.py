from abc import ABC, abstractmethod
from typing import Dict, Any, Optional, List, Callable


class PluginBase(ABC):
    """插件基类"""
    
    # 插件元信息 - 子类必须覆盖这些属性
    name: str = "base"
    display_name: str = "基础插件"
    description: str = ""
    version: str = "1.0.0"
    
    # 能力与优先级
    capabilities: List[str] = []  # 插件提供的能力列表，如 ["markdown_to_pdf", "ocr"]
    priority: int = 100           # 优先级 (数字越小优先级越高，默认 100)
    
    # 依赖信息
    requires_external: bool = False  # 是否需要外部程序
    external_tool: Optional[str] = None  # 外部工具名称 (对应 ExternalToolManager 中的名称)
    download_url: str = ""
    
    def __init__(self):
        self._available: Optional[bool] = None
        self._cached_status: Optional[Dict[str, Any]] = None

    def _store_availability_snapshot(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """保存最近一次解析得到的可用性快照。"""
        snapshot = dict(result)
        self._cached_status = snapshot
        self._available = bool(snapshot.get("available", False))
        return snapshot

    def get_cached_availability(self) -> Optional[Dict[str, Any]]:
        """非阻塞读取已缓存的可用性快照；尚未探测时返回 None。"""
        if self._cached_status is None:
            return None
        return dict(self._cached_status)

    def is_available_cached(self) -> Optional[bool]:
        """非阻塞读取已缓存的可用状态；尚未探测时返回 None。"""
        if self._available is not None:
            return self._available
        if not self.requires_external or not self.external_tool:
            result = self._store_availability_snapshot(self.check_availability())
            return bool(result.get("available", False))
        return None

    def invalidate_availability_cache(self) -> None:
        """清空已缓存的可用性快照。"""
        self._cached_status = None
        self._available = None

    def _get_external_tool(self):
        """从应用容器获取关联的外部工具实例。"""
        if not self.requires_external or not self.external_tool:
            return None
        # 延迟导入以避免循环依赖
        from app.container import AppContainer
        manager = AppContainer().external_tool_manager
        return manager.get_tool(self.external_tool)

    def _build_external_tool_status(
        self,
        tool,
        status_info: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """由外部工具的单次状态快照构造插件可用性结果。"""
        tool_name = getattr(tool, "name", None) or self.external_tool or self.name
        if not status_info:
            return {
                "available": False,
                "path": "",
                "version": "",
                "message": f"未找到 {tool_name}，请下载安装",
            }

        installed = bool(status_info.get("installed"))
        disabled = bool(status_info.get("disabled"))
        is_available = installed and not disabled
        version = (status_info.get("version") or "") if is_available else ""
        path = (status_info.get("path") or "") if is_available else ""
        resolved_name = status_info.get("name") or tool_name
        return {
            "available": is_available,
            "path": path,
            "version": version,
            "message": f"已安装 {resolved_name} {version}" if is_available else f"未找到 {resolved_name}，请下载安装",
        }
    
    def check_availability(self) -> Dict[str, Any]:
        """
        检查插件是否可用
        默认实现：如果需要外部工具，则使用 AppContainer 检查该工具
        """
        if self.requires_external and self.external_tool:
            return self._check_external_tool_availability()
            
        return self._store_availability_snapshot({"available": True, "message": "内置插件"})
    
    def _check_external_tool_availability(self) -> Dict[str, Any]:
        """检查外部工具可用性的辅助方法（通过单次状态查询获取可用性、版本和路径）"""
        try:
            tool = self._get_external_tool()
            
            if not tool:
                return self._store_availability_snapshot({
                    "available": False,
                    "path": "",
                    "version": "",
                    "message": f"未知的外部工具依赖: {self.external_tool}"
                })

            if hasattr(tool, "get_status_info"):
                status_info = tool.get_status_info()
                return self._store_availability_snapshot(
                    self._build_external_tool_status(tool, status_info)
                )

            # 兼容未实现 get_status_info() 的简化测试桩
            is_available = tool.is_available()
            version = tool.get_version() if is_available else ""
            
            return self._store_availability_snapshot({
                "available": is_available,
                "path": tool.get_executable_path() if is_available else "",
                "version": version,
                "message": f"已安装 {tool.name} {version}" if is_available else f"未找到 {tool.name}，请下载安装"
            })
        except ImportError:
            # 兼容测试环境或非容器环境
            return self._store_availability_snapshot({
                "available": False,
                "message": "无法访问应用容器"
            })
        except Exception as e:
            return self._store_availability_snapshot({
                "available": False,
                "message": f"依赖检查出错: {str(e)}"
            })

    def refresh_availability_async(
        self,
        callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        """非阻塞刷新插件可用性，并在完成后保存快照并触发回调。

        对于依赖外部工具的插件，委托 ExternalTool.refresh_status_async() 在后台线程解析；
        对于内置插件，直接在内存中完成检查并立即回调。
        """
        if not self.requires_external or not self.external_tool:
            result = self._store_availability_snapshot(self.check_availability())
            if callback is not None:
                callback(result)
            return None

        try:
            tool = self._get_external_tool()
        except ImportError:
            result = self._store_availability_snapshot({
                "available": False,
                "message": "无法访问应用容器",
            })
            if callback is not None:
                callback(result)
            return None
        except Exception as e:
            result = self._store_availability_snapshot({
                "available": False,
                "message": f"依赖检查出错: {str(e)}",
            })
            if callback is not None:
                callback(result)
            return None

        if not tool:
            result = self._store_availability_snapshot({
                "available": False,
                "path": "",
                "version": "",
                "message": f"未知的外部工具依赖: {self.external_tool}",
            })
            if callback is not None:
                callback(result)
            return None

        def _on_tool_status(status_info: Optional[Dict[str, Any]]):
            result = self._store_availability_snapshot(
                self._build_external_tool_status(tool, status_info)
            )
            if callback is not None:
                callback(result)

        return tool.refresh_status_async(_on_tool_status)

    @property
    def is_available(self) -> bool:
        # 保留同步实时检查契约，以便 CLI 与同步调用方感知 ExternalToolManager 的状态变更
        result = self.check_availability()
        return result.get("available", False)
    
    def get_executable_path(self) -> Optional[str]:
        """获取关联外部工具的可执行路径"""
        if not self.requires_external or not self.external_tool:
            return None
            
        try:
            from app.container import AppContainer
            manager = AppContainer().external_tool_manager
            tool = manager.get_tool(self.external_tool)
            return tool.get_executable_path() if tool else None
        except Exception:
            return None
            
    def get_status_info(self) -> Dict[str, Any]:
        """获取插件状态信息，用于 UI 展示"""
        check_result = self.check_availability()
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": self.description,
            "version": self.version,
            "available": check_result.get("available", False),
            "external_required": self.requires_external,
            "external_tool": self.external_tool,
            "download_url": self.download_url,
            "message": check_result.get("message", ""),
            "tool_version": check_result.get("version", ""),
            "tool_path": check_result.get("path", ""),
            "capabilities": self.capabilities,
            "priority": self.priority
        }
