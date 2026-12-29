"""主题持久化与一次性 QSettings 回退迁移测试。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from qfluentwidgets import Theme

import config.loader as loader_module
from config.loader import ConfigLoader
import main as main_module
import ui.interfaces.settings_interface as settings_module


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def theme_config_env(tmp_path, monkeypatch):
    """隔离默认配置与用户配置目录。"""
    config_dir = tmp_path / "defaults"
    config_dir.mkdir()
    user_root = tmp_path / "user"
    user_root.mkdir()

    _write(
        config_dir / "default.json",
        {
            "app": {
                "theme_mode": "Auto",
                "plugin_mode": "persistent",
                "notification_timing": "extended",
            }
        },
    )

    monkeypatch.setattr(loader_module, "get_data_root", lambda: user_root)
    monkeypatch.setattr(
        loader_module,
        "get_resource_path",
        lambda rel: str(config_dir / rel.split("/")[-1]),
    )
    ConfigLoader.clear_cache()
    yield config_dir, user_root
    ConfigLoader.clear_cache()


class _FakeQSettings:
    def __init__(self, values: dict):
        self._values = values
        self.calls = []

    def value(self, key, default=None):
        self.calls.append((key, default))
        return self._values.get(key, default)


@pytest.mark.parametrize(
    ("configured_mode", "expected_theme"),
    [
        ("Light", Theme.LIGHT),
        ("Dark", Theme.DARK),
        ("Auto", Theme.AUTO),
    ],
)
def test_startup_uses_explicit_user_config_and_ignores_qsettings(
    theme_config_env, monkeypatch, configured_mode, expected_theme
):
    """用户 config.json 已显式配置 app.theme_mode 时，优先使用配置且不读取 QSettings。"""
    _, user_root = theme_config_env
    _write(user_root / "config.json", {"app": {"theme_mode": configured_mode}})

    applied = []
    monkeypatch.setattr(main_module, "setTheme", lambda theme: applied.append(theme))

    qsettings_called = False

    def fail_if_called():
        nonlocal qsettings_called
        qsettings_called = True
        return _FakeQSettings({"themeMode": "Dark" if configured_mode != "Dark" else "Light"})

    cfg = ConfigLoader()
    resolved = main_module.apply_startup_theme(cfg, settings_factory=fail_if_called)

    assert resolved == configured_mode
    assert applied == [expected_theme]
    assert qsettings_called is False
    saved = json.loads((user_root / "config.json").read_text(encoding="utf-8"))
    assert saved["app"]["theme_mode"] == configured_mode


@pytest.mark.parametrize(
    ("legacy_mode", "expected_theme"),
    [
        ("Dark", Theme.DARK),
        ("Light", Theme.LIGHT),
        ("Auto", Theme.AUTO),
    ],
)
def test_startup_migrates_legacy_qsettings_once_and_persists_to_config(
    theme_config_env, monkeypatch, legacy_mode, expected_theme
):
    """用户 config.json 缺少 app.theme_mode 时，一次性从 QSettings 迁移并持久化。"""
    _, user_root = theme_config_env
    applied = []
    monkeypatch.setattr(main_module, "setTheme", lambda theme: applied.append(theme))

    legacy = _FakeQSettings({"themeMode": legacy_mode})
    factory_calls = 0

    def settings_factory():
        nonlocal factory_calls
        factory_calls += 1
        return legacy

    # 首次启动：从 QSettings 读取并写回 config.json
    first_cfg = ConfigLoader()
    resolved_first = main_module.apply_startup_theme(first_cfg, settings_factory=settings_factory)

    assert resolved_first == legacy_mode
    assert applied == [expected_theme]
    assert factory_calls == 1
    assert legacy.calls == [("themeMode", None)]

    saved = json.loads((user_root / "config.json").read_text(encoding="utf-8"))
    assert saved["app"]["theme_mode"] == legacy_mode

    # 再次启动：即使 QSettings 值变化，也不再读取 QSettings
    legacy._values["themeMode"] = "Light" if legacy_mode != "Light" else "Dark"
    second_cfg = ConfigLoader()
    resolved_second = main_module.apply_startup_theme(second_cfg, settings_factory=settings_factory)

    assert resolved_second == legacy_mode
    assert factory_calls == 1
    assert applied == [expected_theme, expected_theme]


@pytest.mark.parametrize("legacy_value", [None, "", "Solarized", 123, ["Dark"]])
def test_startup_falls_back_to_auto_when_legacy_qsettings_missing_or_invalid(
    theme_config_env, monkeypatch, legacy_value
):
    """旧 QSettings 缺失或非法时回退到默认 Auto，且不将非法值写入 config.json。"""
    _, user_root = theme_config_env
    applied = []
    monkeypatch.setattr(main_module, "setTheme", lambda theme: applied.append(theme))

    values = {} if legacy_value is None else {"themeMode": legacy_value}
    legacy = _FakeQSettings(values)

    cfg = ConfigLoader()
    resolved = main_module.apply_startup_theme(cfg, settings_factory=lambda: legacy)

    assert resolved == "Auto"
    assert applied == [Theme.AUTO]
    assert not (user_root / "config.json").exists()


def test_settings_interface_theme_persists_and_applies_immediately(
    qtbot, theme_config_env, monkeypatch
):
    """SettingsInterface 切换主题立即调用 setTheme 并通过 ConfigLoader 持久化。"""
    _, user_root = theme_config_env
    applied = []
    monkeypatch.setattr(settings_module, "setTheme", lambda theme: applied.append(theme))

    manager = SimpleNamespace(get_all=lambda: [], get_status_all=lambda: [])
    monkeypatch.setattr(
        settings_module, "AppContainer", lambda: SimpleNamespace(external_tool_manager=manager)
    )

    page = settings_module.SettingsInterface()
    qtbot.addWidget(page)
    assert page.combo.currentIndex() == 0

    # 切换为浅色模式
    page.combo.setCurrentIndex(1)
    assert applied[-1] == Theme.LIGHT
    assert ConfigLoader().get("app.theme_mode") == "Light"

    # 切换为深色模式
    page.combo.setCurrentIndex(2)
    assert applied[-1] == Theme.DARK
    assert ConfigLoader().get("app.theme_mode") == "Dark"
    saved = json.loads((user_root / "config.json").read_text(encoding="utf-8"))
    assert saved["app"]["theme_mode"] == "Dark"

    # 重新打开设置页回显已保存的深色模式
    page2 = settings_module.SettingsInterface()
    qtbot.addWidget(page2)
    assert page2.combo.currentIndex() == 2

    # 切换回跟随系统
    page2.combo.setCurrentIndex(0)
    assert applied[-1] == Theme.AUTO
    assert ConfigLoader().get("app.theme_mode") == "Auto"
