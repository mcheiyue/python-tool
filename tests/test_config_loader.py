"""配置分层合并特征测试（蓝图 §4：临时目录双 JSON）。

锁定 ConfigLoader 的合并语义：默认配置打底、用户配置递归覆盖、
新增默认键不丢失、点号路径取值、缺失键回落默认值。
"""
import json
from pathlib import Path

import pytest

import config.loader as loader_module
from config.loader import ConfigLoader


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def config_env(tmp_path, monkeypatch):
    """默认配置在 config_dir，用户配置在 get_data_root()（monkeypatch 到 tmp）"""
    config_dir = tmp_path / "defaults"
    config_dir.mkdir()
    user_root = tmp_path / "user"
    user_root.mkdir()

    monkeypatch.setattr(loader_module, "get_data_root", lambda: user_root)
    monkeypatch.setattr(
        loader_module, "get_resource_path", lambda rel: str(config_dir / rel.split("/")[-1])
    )
    return config_dir, user_root


def test_default_only(config_env):
    config_dir, _ = config_env
    _write(config_dir / "default.json", {"pdf": {"compress": {"quality": "/printer"}}})

    cfg = ConfigLoader(config_dir=str(config_dir))
    assert cfg.get("pdf.compress.quality") == "/printer"


def test_user_overrides_and_deep_merge(config_env):
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {
        "pdf": {"compress": {"quality": "/printer", "default_output_dir": "Compressed"}},
        "app": {"theme_mode": "Auto"},
    })
    _write(user_root / "config.json", {
        "pdf": {"compress": {"quality": "/ebook"}},
        "app": {"theme_mode": "Dark"},
    })

    cfg = ConfigLoader(config_dir=str(config_dir))
    assert cfg.get("pdf.compress.quality") == "/ebook"          # 用户覆盖
    assert cfg.get("pdf.compress.default_output_dir") == "Compressed"  # 深层兄弟键保留
    assert cfg.get("app.theme_mode") == "Dark"


def test_new_default_key_not_lost(config_env):
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"a": {"x": 1, "y": 2}})
    _write(user_root / "config.json", {"a": {"x": 99}})

    cfg = ConfigLoader(config_dir=str(config_dir))
    assert cfg.get("a.y") == 2


def test_get_missing_returns_default(config_env):
    config_dir, _ = config_env
    _write(config_dir / "default.json", {"a": 1})

    cfg = ConfigLoader(config_dir=str(config_dir))
    assert cfg.get("nope.missing", "fallback") == "fallback"
    assert cfg.get("a.b.c", None) is None


def test_set_persists_to_user_config(config_env):
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"dependencies": {"disabled_tools": []}})

    cfg = ConfigLoader(config_dir=str(config_dir))
    cfg.set("dependencies.disabled_tools", ["pandoc"])

    saved = json.loads((user_root / "config.json").read_text(encoding="utf-8"))
    assert saved["dependencies"]["disabled_tools"] == ["pandoc"]


def test_independent_instances_merge_only_their_changes(config_env):
    config_dir, _ = config_env
    _write(config_dir / "default.json", {"app": {"theme": "Auto", "mode": "persistent"}})
    first = ConfigLoader(str(config_dir))
    second = ConfigLoader(str(config_dir))

    first.set("app.theme", "Dark")
    second.set("app.mode", "temporary")

    saved = ConfigLoader(str(config_dir))
    assert saved.get("app") == {"theme": "Dark", "mode": "temporary"}


def test_failed_replace_preserves_previous_config_and_reports_error(config_env, monkeypatch):
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"app": {"theme": "Auto"}})
    _write(user_root / "config.json", {"app": {"theme": "Dark"}})
    config = ConfigLoader(str(config_dir))

    def denied(source, target):
        raise PermissionError("cannot replace configuration")

    monkeypatch.setattr(loader_module.os, "replace", denied)

    with pytest.raises(PermissionError):
        config.set("app.theme", "Light")
    assert json.loads((user_root / "config.json").read_text(encoding="utf-8")) == {"app": {"theme": "Dark"}}


def test_concurrent_instances_preserve_all_updated_keys(config_env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    config_dir, _ = config_env
    _write(config_dir / "default.json", {"tools": {}})
    configs = [ConfigLoader(str(config_dir)) for _ in range(8)]
    barrier = Barrier(8)

    def update(index):
        barrier.wait(timeout=10)
        configs[index].set(f"tools.tool{index}", index)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(update, range(8)))

    assert ConfigLoader(str(config_dir)).get("tools") == {f"tool{index}": index for index in range(8)}


def test_repeated_lookups_reuse_cache_without_relocking_or_reparsing(config_env, monkeypatch):
    """连续 100 次 ConfigLoader().get(...) 至多打开 1 次 config.lock、各解析 1 次 JSON。"""
    import builtins

    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"dependencies": {"disabled_tools": []}})
    _write(user_root / "config.json", {"dependencies": {"disabled_tools": ["pandoc"]}})
    ConfigLoader.clear_cache()

    lock_opens = 0
    json_loads = 0
    real_open = builtins.open
    real_json_load = loader_module.json.load

    def counted_open(file, *args, **kwargs):
        nonlocal lock_opens
        if str(file).endswith(".lock"):
            lock_opens += 1
        return real_open(file, *args, **kwargs)

    def counted_json_load(*args, **kwargs):
        nonlocal json_loads
        json_loads += 1
        return real_json_load(*args, **kwargs)

    monkeypatch.setattr(builtins, "open", counted_open)
    monkeypatch.setattr(loader_module.json, "load", counted_json_load)

    for _ in range(100):
        assert ConfigLoader().get("dependencies.disabled_tools") == ["pandoc"]

    assert lock_opens == 1
    assert json_loads == 2  # default.json 与 config.json 各解析 1 次


def test_mutating_returned_mutable_values_does_not_pollute_cache(config_env):
    """原地修改 ConfigLoader().get(...) 返回的列表/字典不得污染后续实例读取。"""
    config_dir, user_root = config_env
    _write(
        config_dir / "default.json",
        {"dependencies": {"disabled_tools": ["pandoc"]}, "nested": {"k": "v"}},
    )
    _write(user_root / "config.json", {})
    ConfigLoader.clear_cache()

    first = ConfigLoader()
    tools = first.get("dependencies.disabled_tools")
    tools.append("ghostscript")
    nested = first.get("nested")
    nested["k"] = "mutated"

    second = ConfigLoader()
    assert second.get("dependencies.disabled_tools") == ["pandoc"]
    assert second.get("nested") == {"k": "v"}


def test_set_is_immediately_visible_within_same_timestamp_tick(config_env, monkeypatch):
    """在同一文件系统时间戳 tick 内（即使 mtime 与 size 均不变）调用 set() 后新实例立即看到更新值。"""
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"app": {"theme": "Auto"}})
    _write(user_root / "config.json", {"app": {"theme": "Auto"}})
    ConfigLoader.clear_cache()

    fixed_sig = (1_700_000_000_000_000_000, 32)
    monkeypatch.setattr(
        ConfigLoader,
        "_file_signature",
        staticmethod(lambda path: fixed_sig if path.exists() else None),
    )

    loader = ConfigLoader()
    assert loader.get("app.theme") == "Auto"

    loader.set("app.theme", "Dark")
    assert ConfigLoader().get("app.theme") == "Dark"


def test_external_config_change_appearance_and_deletion_invalidate_cache(config_env):
    """外部新建、修改或删除 config.json 后，下次加载因 stat 签名变化而重新加载。"""
    import os

    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"app": {"theme": "Auto"}})
    ConfigLoader.clear_cache()

    # 1. 初始无 config.json
    assert ConfigLoader().get("app.theme") == "Auto"

    # 2. 外部新建 config.json
    user_cfg = user_root / "config.json"
    _write(user_cfg, {"app": {"theme": "Dark"}})
    assert ConfigLoader().get("app.theme") == "Dark"

    # 3. 外部修改 config.json（显式推进 mtime_ns 避免粗粒度时间戳碰撞）
    old_stat = os.stat(user_cfg)
    _write(user_cfg, {"app": {"theme": "Light"}})
    os.utime(user_cfg, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000_000))
    assert ConfigLoader().get("app.theme") == "Light"

    # 4. 外部删除 config.json，回落到默认配置
    user_cfg.unlink()
    assert ConfigLoader().get("app.theme") == "Auto"


def test_failed_replace_does_not_pollute_shared_cache(config_env, monkeypatch):
    """os.replace 抛出 PermissionError 时，共享缓存仍保留之前的有效磁盘配置。"""
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"app": {"theme": "Auto"}})
    _write(user_root / "config.json", {"app": {"theme": "Dark"}})
    ConfigLoader.clear_cache()

    cfg = ConfigLoader()
    assert cfg.get("app.theme") == "Dark"

    def denied(source, target):
        raise PermissionError("cannot replace configuration")

    monkeypatch.setattr(loader_module.os, "replace", denied)

    with pytest.raises(PermissionError):
        cfg.set("app.theme", "Light")

    assert ConfigLoader().get("app.theme") == "Dark"


def test_has_user_key_distinguishes_explicit_user_config_from_defaults(config_env):
    """has_user_key 仅在用户 config.json 显式定义对应键路径时返回 True。"""
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"app": {"theme_mode": "Auto", "language": "zh_CN"}})
    ConfigLoader.clear_cache()

    cfg = ConfigLoader()
    assert cfg.get("app.theme_mode") == "Auto"
    assert cfg.has_user_key("app.theme_mode") is False

    # 用户配置存在但未包含 app.theme_mode
    _write(user_root / "config.json", {"app": {"language": "en_US"}})
    assert cfg.has_user_key("app.theme_mode") is False
    assert cfg.has_user_key("app.language") is True

    # 通过 set 写入后视为显式定义
    cfg.set("app.theme_mode", "Dark")
    assert cfg.has_user_key("app.theme_mode") is True


def test_has_user_key_handles_invalid_user_config_safely(config_env):
    """用户 config.json 损坏或中间节点非字典时，has_user_key 安全返回 False。"""
    config_dir, user_root = config_env
    _write(config_dir / "default.json", {"app": {"theme_mode": "Auto"}})
    ConfigLoader.clear_cache()

    user_cfg = user_root / "config.json"
    user_cfg.write_text("{not-valid-json", encoding="utf-8")
    cfg = ConfigLoader()
    assert cfg.has_user_key("app.theme_mode") is False

    _write(user_cfg, {"app": "not-a-dict"})
    assert cfg.has_user_key("app.theme_mode") is False


def _flatten_leaf_keys(data, prefix=""):
    keys = set()
    for key, value in data.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value:
            keys.update(_flatten_leaf_keys(value, full_key))
        else:
            keys.add(full_key)
    return keys


def test_repository_default_config_contains_only_allowed_leaf_keys():
    """防止 config/default.json 再次引入未使用的叶子配置项或空父级分组。"""
    default_config_path = Path(__file__).resolve().parents[1] / "config" / "default.json"
    data = json.loads(default_config_path.read_text(encoding="utf-8"))

    assert isinstance(data, dict)
    expected_keys = {
        "app.theme_mode",
        "app.plugin_mode",
        "app.notification_timing",
        "dependencies.disabled_tools",
    }
    assert _flatten_leaf_keys(data) == expected_keys



