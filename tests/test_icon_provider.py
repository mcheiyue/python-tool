"""SVG 文本缓存、Pixmap 渲染缓存与 FeatureCard 复用回归测试。"""
import builtins
import os

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QRect, QSize
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

import core.utils.icon_provider as icon_provider
from core.utils.icon_provider import (
    ThemedSvgIconEngine,
    clear_icon_cache,
    render_themed_svg_pixmap,
)
from ui.widgets.feature_card import FeatureCard


SAMPLE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    '<rect x="2" y="2" width="20" height="20" fill="currentColor"/>'
    "</svg>"
)


@pytest.fixture(autouse=True)
def _reset_icon_cache_and_theme(qapp):
    clear_icon_cache()
    setTheme(Theme.LIGHT)
    QApplication.processEvents()
    yield
    clear_icon_cache()
    setTheme(Theme.LIGHT)
    QApplication.processEvents()


def _cleanup_widgets(*widgets):
    for widget in widgets:
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _count_svg_opens(monkeypatch, target_path: str):
    orig_open = builtins.open
    calls = []

    def tracked_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.fspath(file) == target_path:
            calls.append(file)
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", tracked_open)
    return calls


def _count_svg_renderers(monkeypatch):
    orig_cls = icon_provider.QSvgRenderer
    calls = []

    class TrackedRenderer(orig_cls):
        def __init__(self, *args, **kwargs):
            calls.append(args)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(icon_provider, "QSvgRenderer", TrackedRenderer)
    return calls


def test_svg_text_cached_across_engine_instances_and_clone(tmp_path, monkeypatch):
    svg_path = str(tmp_path / "sample.svg")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_SVG)

    open_calls = _count_svg_opens(monkeypatch, svg_path)

    eng1 = ThemedSvgIconEngine(svg_path)
    eng2 = ThemedSvgIconEngine(svg_path)
    cloned1 = eng1.clone()
    cloned2 = cloned1.clone()

    assert len(open_calls) == 1
    assert eng1._svg_content == SAMPLE_SVG
    assert eng2._svg_content == SAMPLE_SVG
    assert cloned1._svg_content == SAMPLE_SVG
    assert cloned2._svg_content == SAMPLE_SVG


def test_pixmap_cache_keyed_by_path_color_size_and_dpr(tmp_path, monkeypatch):
    svg_path = str(tmp_path / "sample.svg")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_SVG)

    open_calls = _count_svg_opens(monkeypatch, svg_path)
    render_calls = _count_svg_renderers(monkeypatch)

    # 浅色主题首次渲染：1 次读盘 + 1 次渲染
    pm_light_1 = render_themed_svg_pixmap(svg_path, 24, 24, dpr=1.0)
    pm_light_2 = render_themed_svg_pixmap(svg_path, 24, 24, dpr=1.0)
    assert not pm_light_1.isNull()
    assert pm_light_1 is pm_light_2
    assert len(open_calls) == 1
    assert len(render_calls) == 1

    # 同参数通过 ThemedSvgIconEngine.pixmap() 与 paint() 均应命中缓存
    eng = ThemedSvgIconEngine(svg_path)
    pm_engine = eng.pixmap(QSize(24, 24), QIcon.Mode.Normal, QIcon.State.Off)
    assert pm_engine is pm_light_1
    canvas = QPixmap(32, 32)
    painter = QPainter(canvas)
    eng.paint(painter, QRect(0, 0, 24, 24), QIcon.Mode.Normal, QIcon.State.Off)
    painter.end()
    assert len(open_calls) == 1
    assert len(render_calls) == 1

    # 切换深色主题 -> 不同 color key，重新渲染一次但不重读磁盘
    setTheme(Theme.DARK)
    QApplication.processEvents()
    pm_dark_1 = render_themed_svg_pixmap(svg_path, 24, 24, dpr=1.0)
    pm_dark_2 = render_themed_svg_pixmap(svg_path, 24, 24, dpr=1.0)
    assert pm_dark_1 is pm_dark_2
    assert pm_dark_1 is not pm_light_1
    assert len(open_calls) == 1
    assert len(render_calls) == 2

    # 不同尺寸 -> 重新渲染一次
    pm_48 = render_themed_svg_pixmap(svg_path, 48, 48, dpr=1.0)
    assert pm_48.width() == 48 and pm_48.height() == 48
    assert len(render_calls) == 3

    # 不同 dpr -> 重新渲染一次
    pm_2x = render_themed_svg_pixmap(svg_path, 24, 24, dpr=2.0)
    assert pm_2x is not pm_dark_1
    assert len(render_calls) == 4

    # 显式 color 参数 -> 独立缓存键
    pm_red = render_themed_svg_pixmap(svg_path, 24, 24, dpr=1.0, color="#FF0000")
    pm_red_2 = render_themed_svg_pixmap(svg_path, 24, 24, dpr=1.0, color="#FF0000")
    assert pm_red is pm_red_2
    assert len(render_calls) == 5
    assert len(open_calls) == 1


def test_zero_and_negative_dimensions_return_empty_and_skip_cache(tmp_path, monkeypatch):
    svg_path = str(tmp_path / "sample.svg")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_SVG)

    render_calls = _count_svg_renderers(monkeypatch)
    eng = ThemedSvgIconEngine(svg_path)

    for w, h in ((0, 24), (24, 0), (0, 0), (-10, 24), (24, -5), (-8, -8)):
        pm = render_themed_svg_pixmap(svg_path, w, h)
        assert pm.isNull()
        pm_eng = eng.pixmap(QSize(w, h), QIcon.Mode.Normal, QIcon.State.Off)
        assert pm_eng.isNull()
        pm_scaled = eng.scaledPixmap(QSize(w, h), QIcon.Mode.Normal, QIcon.State.Off, 2.0)
        assert pm_scaled.isNull()

        canvas = QPixmap(32, 32)
        painter = QPainter(canvas)
        eng.paint(painter, QRect(0, 0, w, h), QIcon.Mode.Normal, QIcon.State.Off)
        painter.end()

    assert len(render_calls) == 0
    assert len(icon_provider._PIXMAP_CACHE) == 0


def test_hidpi_dpr_renders_scaled_physical_pixels_and_sets_dpr(tmp_path):
    svg_path = str(tmp_path / "sample.svg")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_SVG)

    setTheme(Theme.LIGHT)
    QApplication.processEvents()
    pm_light = render_themed_svg_pixmap(svg_path, 24, 24, dpr=2.0)
    assert not pm_light.isNull()
    assert pm_light.width() == 48
    assert pm_light.height() == 48
    assert pm_light.devicePixelRatio() == pytest.approx(2.0)
    center_light = pm_light.toImage().pixelColor(24, 24)
    assert (center_light.red(), center_light.green(), center_light.blue()) == (0, 0, 0)

    setTheme(Theme.DARK)
    QApplication.processEvents()
    pm_dark = render_themed_svg_pixmap(svg_path, 24, 24, dpr=2.0)
    assert pm_dark.width() == 48
    assert pm_dark.height() == 48
    assert pm_dark.devicePixelRatio() == pytest.approx(2.0)
    center_dark = pm_dark.toImage().pixelColor(24, 24)
    assert (center_dark.red(), center_dark.green(), center_dark.blue()) == (255, 255, 255)

    # 通过 2x QPixmap 作为 painter 设备验证 paint() 自动使用设备 dpr
    eng = ThemedSvgIconEngine(svg_path)
    hidpi_canvas = QPixmap(48, 48)
    hidpi_canvas.setDevicePixelRatio(2.0)
    hidpi_canvas.fill()
    painter = QPainter(hidpi_canvas)
    eng.paint(painter, QRect(0, 0, 24, 24), QIcon.Mode.Normal, QIcon.State.Off)
    painter.end()
    assert (svg_path, "#FFFFFF", 24, 24, 2.0) in icon_provider._PIXMAP_CACHE


def test_missing_svg_degrades_gracefully_and_does_not_cache_failure(tmp_path):
    missing_path = str(tmp_path / "missing.svg")

    eng = ThemedSvgIconEngine(missing_path)
    assert eng._svg_content == ""
    assert missing_path not in icon_provider._SVG_TEXT_CACHE

    pm = render_themed_svg_pixmap(missing_path, 24, 24)
    assert pm.isNull()
    assert missing_path not in icon_provider._SVG_TEXT_CACHE
    assert len(icon_provider._PIXMAP_CACHE) == 0

    # paint() 与 clone() 均不崩溃
    canvas = QPixmap(32, 32)
    painter = QPainter(canvas)
    eng.paint(painter, QRect(0, 0, 24, 24), QIcon.Mode.Normal, QIcon.State.Off)
    painter.end()
    cloned = eng.clone()
    assert cloned.pixmap(QSize(24, 24), QIcon.Mode.Normal, QIcon.State.Off).isNull()

    # 随后补齐文件，因为未缓存失败结果，后续调用应恢复正常渲染
    with open(missing_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_SVG)

    pm_recovered = render_themed_svg_pixmap(missing_path, 24, 24)
    assert not pm_recovered.isNull()
    assert missing_path in icon_provider._SVG_TEXT_CACHE


def test_feature_card_reuses_shared_cache_on_init_and_theme_toggle(tmp_path, monkeypatch):
    svg_path = str(tmp_path / "card.svg")
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(SAMPLE_SVG)

    open_calls = _count_svg_opens(monkeypatch, svg_path)
    render_calls = _count_svg_renderers(monkeypatch)

    cards = [FeatureCard(svg_path, f"功能 {i}", f"描述 {i}") for i in range(6)]
    try:
        # 6 张同图标卡片初始化：仅读盘 1 次、渲染 1 次
        assert len(open_calls) == 1
        assert len(render_calls) == 1
        assert not cards[0].icon_label.pixmap().isNull()

        light_pixel = cards[0].icon_label.pixmap().toImage().pixelColor(24, 24)
        assert (light_pixel.red(), light_pixel.green(), light_pixel.blue()) == (0, 0, 0)

        # 切换到深色主题：仅新增 1 次渲染，不重读磁盘
        setTheme(Theme.DARK)
        QApplication.processEvents()
        assert len(open_calls) == 1
        assert len(render_calls) == 2
        dark_pixel = cards[0].icon_label.pixmap().toImage().pixelColor(24, 24)
        assert (dark_pixel.red(), dark_pixel.green(), dark_pixel.blue()) == (255, 255, 255)

        # 切回浅色再切深色：全部命中缓存，0 次新增读盘与渲染
        setTheme(Theme.LIGHT)
        QApplication.processEvents()
        setTheme(Theme.DARK)
        QApplication.processEvents()
        assert len(open_calls) == 1
        assert len(render_calls) == 2
    finally:
        _cleanup_widgets(*cards)


def test_feature_card_missing_svg_degrades_gracefully(tmp_path, capsys):
    missing_path = str(tmp_path / "nonexistent.svg")
    card = FeatureCard(missing_path, "缺失图标", "降级测试")
    try:
        assert card.icon_label.pixmap().isNull()
        assert missing_path not in icon_provider._SVG_TEXT_CACHE
        captured = capsys.readouterr().out
        assert "加载图标失败" in captured

        setTheme(Theme.DARK)
        QApplication.processEvents()
        assert card.icon_label.pixmap().isNull()
        captured_update = capsys.readouterr().out
        assert "更新图标失败" in captured_update
    finally:
        _cleanup_widgets(card)
