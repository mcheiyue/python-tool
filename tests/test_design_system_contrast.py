"""WCAG 2.2 contrast and runtime theme-sync tests for ui/design_system.py and themed widgets."""

import re
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QWidget
from qfluentwidgets import Theme, setTheme

from core.utils.fuzzy_search import SearchResult
from ui.design_system import (
    Colors,
    adaptive_outline_colors,
    apply_log_text_style,
    bind_theme_change,
    contrast_ratio,
    relative_luminance,
)
from ui.widgets.color_bar import ColorBar
from ui.widgets.color_card import ColorCard
from ui.widgets.drag_drop_list import DragDropListWidget
from ui.widgets.search_popup import SearchResultItem, SearchResultPopup


# WCAG 2.2 Level AA thresholds
TEXT_MIN_RATIO = 4.5
NON_TEXT_MIN_RATIO = 3.0


TEXT_TOKEN_PAIRS = [
    # Light theme: primary & muted text on all surfaces
    ("light/text_primary on card", Colors.TEXT_PRIMARY_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/text_primary on hover", Colors.TEXT_PRIMARY_LIGHT, Colors.SURFACE_HOVER_LIGHT),
    ("light/text_primary on log", Colors.TEXT_PRIMARY_LIGHT, Colors.SURFACE_LOG_LIGHT),
    ("light/text_primary on editor", Colors.TEXT_PRIMARY_LIGHT, Colors.SURFACE_EDITOR_LIGHT),
    ("light/text_muted on card", Colors.TEXT_MUTED_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/text_muted on hover", Colors.TEXT_MUTED_LIGHT, Colors.SURFACE_HOVER_LIGHT),
    ("light/text_muted on log", Colors.TEXT_MUTED_LIGHT, Colors.SURFACE_LOG_LIGHT),
    # Light theme: status, selection, link, inline code
    ("light/error on card", Colors.ERROR_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/success on card", Colors.SUCCESS_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/warning on card", Colors.WARNING_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/selection text on selection bg", Colors.SELECTION_TEXT_LIGHT, Colors.SELECTION_BG_LIGHT),
    ("light/link on card", Colors.LINK_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/code text on code bg", Colors.CODE_TEXT_LIGHT, Colors.CODE_BG_LIGHT),
    # Dark theme: primary & muted text on all surfaces
    ("dark/text_primary on card", Colors.TEXT_PRIMARY_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/text_primary on hover", Colors.TEXT_PRIMARY_DARK, Colors.SURFACE_HOVER_DARK),
    ("dark/text_primary on log", Colors.TEXT_PRIMARY_DARK, Colors.SURFACE_LOG_DARK),
    ("dark/text_primary on editor", Colors.TEXT_PRIMARY_DARK, Colors.SURFACE_EDITOR_DARK),
    ("dark/text_muted on card", Colors.TEXT_MUTED_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/text_muted on hover", Colors.TEXT_MUTED_DARK, Colors.SURFACE_HOVER_DARK),
    ("dark/text_muted on log", Colors.TEXT_MUTED_DARK, Colors.SURFACE_LOG_DARK),
    # Dark theme: status, selection, link, inline code
    ("dark/error on card", Colors.ERROR_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/success on card", Colors.SUCCESS_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/warning on card", Colors.WARNING_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/selection text on selection bg", Colors.SELECTION_TEXT_DARK, Colors.SELECTION_BG_DARK),
    ("dark/link on card", Colors.LINK_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/code text on code bg", Colors.CODE_TEXT_DARK, Colors.CODE_BG_DARK),
]

NON_TEXT_TOKEN_PAIRS = [
    # Light theme borders & focus rings
    ("light/border on card", Colors.BORDER_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/border on hover", Colors.BORDER_LIGHT, Colors.SURFACE_HOVER_LIGHT),
    ("light/border on log", Colors.BORDER_LIGHT, Colors.SURFACE_LOG_LIGHT),
    ("light/border on editor", Colors.BORDER_LIGHT, Colors.SURFACE_EDITOR_LIGHT),
    ("light/focus_ring on card", Colors.FOCUS_RING_LIGHT, Colors.SURFACE_CARD_LIGHT),
    ("light/focus_ring on hover", Colors.FOCUS_RING_LIGHT, Colors.SURFACE_HOVER_LIGHT),
    ("light/focus_ring on log", Colors.FOCUS_RING_LIGHT, Colors.SURFACE_LOG_LIGHT),
    ("light/focus_ring on editor", Colors.FOCUS_RING_LIGHT, Colors.SURFACE_EDITOR_LIGHT),
    # Dark theme borders & focus rings
    ("dark/border on card", Colors.BORDER_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/border on hover", Colors.BORDER_DARK, Colors.SURFACE_HOVER_DARK),
    ("dark/border on log", Colors.BORDER_DARK, Colors.SURFACE_LOG_DARK),
    ("dark/border on editor", Colors.BORDER_DARK, Colors.SURFACE_EDITOR_DARK),
    ("dark/focus_ring on card", Colors.FOCUS_RING_DARK, Colors.SURFACE_CARD_DARK),
    ("dark/focus_ring on hover", Colors.FOCUS_RING_DARK, Colors.SURFACE_HOVER_DARK),
    ("dark/focus_ring on log", Colors.FOCUS_RING_DARK, Colors.SURFACE_LOG_DARK),
    ("dark/focus_ring on editor", Colors.FOCUS_RING_DARK, Colors.SURFACE_EDITOR_DARK),
]


def test_wcag_luminance_and_contrast_reference_values():
    assert relative_luminance("#000000") == pytest.approx(0.0, abs=1e-6)
    assert relative_luminance("#FFFFFF") == pytest.approx(1.0, abs=1e-6)
    assert contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21.0, abs=1e-3)
    assert contrast_ratio("#FFFFFF", "#FFFFFF") == pytest.approx(1.0, abs=1e-6)


@pytest.mark.parametrize("label,fg,bg", TEXT_TOKEN_PAIRS)
def test_text_token_pairs_meet_wcag_sc_1_4_3(label, fg, bg):
    ratio = contrast_ratio(fg, bg)
    assert ratio >= TEXT_MIN_RATIO, (
        f"{label} ({fg} on {bg}) contrast ratio {ratio:.2f}:1 < {TEXT_MIN_RATIO:.1f}:1"
    )


@pytest.mark.parametrize("label,fg,bg", NON_TEXT_TOKEN_PAIRS)
def test_non_text_token_pairs_meet_wcag_sc_1_4_11(label, fg, bg):
    ratio = contrast_ratio(fg, bg)
    assert ratio >= NON_TEXT_MIN_RATIO, (
        f"{label} ({fg} on {bg}) contrast ratio {ratio:.2f}:1 < {NON_TEXT_MIN_RATIO:.1f}:1"
    )


def test_dark_color_card_hover_text_exceeds_12_to_1():
    ratio = contrast_ratio(Colors.TEXT_PRIMARY_DARK, Colors.SURFACE_HOVER_DARK)
    assert ratio >= 12.0, f"Dark hover text contrast {ratio:.2f}:1 < 12.0:1"


@pytest.mark.parametrize(
    "swatch_hex",
    ["#FFFFFF", "#000000", "#808080", "#767676", "#FF0000", "#00FF00", "#0000FF", "#F5F5DC"],
)
def test_color_bar_adaptive_outline_meets_sc_1_4_11(swatch_hex):
    primary, secondary = adaptive_outline_colors(swatch_hex)
    assert {primary, secondary} == {"#000000", "#FFFFFF"}
    assert contrast_ratio(primary, swatch_hex) >= NON_TEXT_MIN_RATIO


def test_bind_theme_change_updates_and_disconnects_on_destroy(qapp):
    from PyQt6.QtCore import QCoreApplication, QEvent

    calls = []
    widget = QWidget()
    bind_theme_change(widget, lambda: calls.append("tick"))
    assert len(calls) == 1

    setTheme(Theme.DARK)
    QApplication.processEvents()
    count_after_dark = len(calls)
    assert count_after_dark >= 2

    # Destroy widget and flush DeferredDelete events so destroyed signal fires
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()

    setTheme(Theme.LIGHT)
    QApplication.processEvents()
    assert len(calls) == count_after_dark


def test_shared_widgets_update_on_runtime_theme_change(qapp):
    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    card = ColorCard({"hex": "#FFFFFF", "proportion": 0.5})
    popup = SearchResultPopup()
    popup.show_results(
        [SearchResult(name="PDF 合并", description="合并多个 PDF 文件", score=100, match_type="exact")],
        icons={},
        parent_width=320,
    )
    list_widget = DragDropListWidget()
    color_bar = ColorBar([{"hex": "#FFFFFF", "proportion": 0.5}, {"hex": "#000000", "proportion": 0.5}])

    try:
        assert Colors.SURFACE_CARD_LIGHT in card.styleSheet()
        assert Colors.SURFACE_CARD_LIGHT in popup.styleSheet()
        assert Colors.BORDER_LIGHT in list_widget.styleSheet()

        setTheme(Theme.DARK)
        QApplication.processEvents()

        assert Colors.SURFACE_CARD_DARK in card.styleSheet()
        assert Colors.SURFACE_HOVER_DARK in card.styleSheet()
        assert Colors.SURFACE_CARD_DARK in popup.styleSheet()
        assert Colors.SELECTION_BG_DARK in popup.styleSheet()
        assert Colors.BORDER_DARK in list_widget.styleSheet()
        assert Colors.SELECTION_TEXT_DARK in list_widget.styleSheet()

        item_widget = popup.itemWidget(popup.item(0))
        assert isinstance(item_widget, SearchResultItem)
        assert Colors.TEXT_MUTED_DARK in item_widget.desc_label.styleSheet()

        # Verify ColorBar renders hover outline without error on white & black swatches
        color_bar.resize(200, 50)
        color_bar.hovered_index = 0
        assert not color_bar.grab().isNull()
        color_bar.hovered_index = 1
        assert not color_bar.grab().isNull()
    finally:
        card.deleteLater()
        popup.deleteLater()
        list_widget.deleteLater()
        color_bar.deleteLater()
        QApplication.processEvents()
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


def _extract_qss_block(qss: str, selector: str) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", qss)
    assert match is not None, f"Selector {selector!r} not found in QSS:\n{qss}"
    return match.group(1)


def test_apply_log_text_style_reacts_to_theme(qapp):
    from qfluentwidgets import TextEdit

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    log_edit = TextEdit()
    apply_log_text_style(log_edit)
    try:
        light_qss = log_edit.styleSheet()
        light_base = _extract_qss_block(light_qss, "TextEdit")
        light_focus = _extract_qss_block(light_qss, "TextEdit:focus")
        assert Colors.SURFACE_LOG_LIGHT in light_base
        assert f"border: 1px solid {Colors.BORDER_LIGHT};" in light_base
        assert "padding: 1px;" in light_base
        assert f"border: 2px solid {Colors.FOCUS_RING_LIGHT};" in light_focus
        assert "padding: 0px;" in light_focus
        assert "border: 1px solid" not in light_focus

        setTheme(Theme.DARK)
        QApplication.processEvents()

        dark_qss = log_edit.styleSheet()
        dark_base = _extract_qss_block(dark_qss, "TextEdit")
        dark_focus = _extract_qss_block(dark_qss, "TextEdit:focus")
        assert Colors.SURFACE_LOG_DARK in dark_base
        assert f"border: 1px solid {Colors.BORDER_DARK};" in dark_base
        assert "padding: 1px;" in dark_base
        assert f"border: 2px solid {Colors.FOCUS_RING_DARK};" in dark_focus
        assert "padding: 0px;" in dark_focus
        assert "border: 1px solid" not in dark_focus
    finally:
        log_edit.deleteLater()
        QApplication.processEvents()
        setTheme(Theme.LIGHT)
        QApplication.processEvents()


def test_markdown_interface_update_style_focus_border_reacts_to_theme(qapp):
    from PyQt6.QtCore import QCoreApplication, QEvent
    from ui.interfaces.text.markdown_interface import MarkdownInterface

    setTheme(Theme.LIGHT)
    QApplication.processEvents()

    stub_plugin_mgr = SimpleNamespace(get_preferred_plugin=lambda *a, **k: None)
    stub_container = SimpleNamespace(
        plugin_manager=stub_plugin_mgr,
        config=None,
        external_tool_manager=None,
    )

    md_page = MarkdownInterface(container=stub_container)
    try:
        md_page.update_style(refresh_preview=False)
        light_qss = md_page.editor.styleSheet()
        light_base = _extract_qss_block(light_qss, "QTextEdit")
        light_focus = _extract_qss_block(light_qss, "QTextEdit:focus")
        assert f"border: 1px solid {Colors.BORDER_LIGHT};" in light_base
        assert "padding: 5px;" in light_base
        assert f"border: 2px solid {Colors.FOCUS_RING_LIGHT};" in light_focus
        assert "padding: 4px;" in light_focus
        assert "border: 1px solid" not in light_focus

        setTheme(Theme.DARK)
        QApplication.processEvents()

        dark_qss = md_page.editor.styleSheet()
        dark_base = _extract_qss_block(dark_qss, "QTextEdit")
        dark_focus = _extract_qss_block(dark_qss, "QTextEdit:focus")
        assert f"border: 1px solid {Colors.BORDER_DARK};" in dark_base
        assert "padding: 5px;" in dark_base
        assert f"border: 2px solid {Colors.FOCUS_RING_DARK};" in dark_focus
        assert "padding: 4px;" in dark_focus
        assert "border: 1px solid" not in dark_focus
    finally:
        md_page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        setTheme(Theme.LIGHT)
        QApplication.processEvents()
