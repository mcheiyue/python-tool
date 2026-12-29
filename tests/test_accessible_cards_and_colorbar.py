"""Tests for AccessibleClickableCard, card subclasses, ColorInterface browse button, and ColorBar."""

from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PyQt6.QtGui import QColor, QDragEnterEvent, QDropEvent, QFocusEvent, QImage, QKeyEvent
from PyQt6.QtWidgets import QApplication, QScrollArea
from qfluentwidgets import Theme, setTheme

from ui.design_system import Colors
from ui.interfaces.image.color_interface import ColorInterface
from ui.widgets import (
    AccessibleClickableCard,
    CategoryHomePage,
    ColorBar,
    ColorCard,
    DropImageWidget,
    FeatureCard,
)


def _has_color_pixels(image: QImage, target_hex: str, tolerance: int = 35) -> bool:
    """Check whether any pixel in QImage closely matches target_hex."""
    target = QColor(target_hex)
    tr, tg, tb = target.red(), target.green(), target.blue()
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if (
                abs(c.red() - tr) <= tolerance
                and abs(c.green() - tg) <= tolerance
                and abs(c.blue() - tb) <= tolerance
            ):
                return True
    return False


class TestAccessibleClickableCard:
    def test_defaults_and_accessible_metadata(self, qtbot):
        card = AccessibleClickableCard()
        qtbot.addWidget(card)
        assert card.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert card.cursor().shape() == Qt.CursorShape.PointingHandCursor

        card.set_accessible_info("测试卡片", "按 Enter 打开")
        assert card.accessibleName() == "测试卡片"
        assert card.accessibleDescription() == "按 Enter 打开"

    @pytest.mark.parametrize(
        "key",
        [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space],
    )
    def test_keyboard_activation_emits_clicked(self, qtbot, key):
        card = AccessibleClickableCard()
        qtbot.addWidget(card)
        card.resize(160, 120)
        card.show()
        card.setFocus()

        with qtbot.waitSignal(card.clicked, timeout=500):
            qtbot.keyClick(card, key)

    def test_auto_repeat_and_unrelated_keys_do_not_emit_clicked(self, qtbot):
        card = AccessibleClickableCard()
        qtbot.addWidget(card)
        hits = []
        card.clicked.connect(lambda: hits.append(True))

        repeat_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ", True)
        card.keyPressEvent(repeat_event)
        other_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, "a", False)
        card.keyPressEvent(other_event)
        assert hits == []

    def test_mouse_left_click_emits_once_and_right_click_ignored(self, qtbot):
        card = AccessibleClickableCard()
        qtbot.addWidget(card)
        card.resize(160, 120)
        card.show()

        hits = []
        card.clicked.connect(lambda: hits.append(True))

        qtbot.mouseClick(card, Qt.MouseButton.RightButton)
        assert hits == []

        qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
        assert len(hits) == 1

    @pytest.mark.parametrize(
        "theme,expected_ring_hex",
        [
            (Theme.LIGHT, Colors.FOCUS_RING_LIGHT),
            (Theme.DARK, Colors.FOCUS_RING_DARK),
        ],
    )
    def test_focus_ring_visible_in_light_and_dark_themes(self, qtbot, theme, expected_ring_hex):
        setTheme(theme)
        QApplication.processEvents()
        card = AccessibleClickableCard()
        qtbot.addWidget(card)
        card.resize(180, 120)
        card.show()
        try:
            unfocused_img = card.grab().toImage()
            assert not _has_color_pixels(unfocused_img, expected_ring_hex)

            card.activateWindow()
            card.setFocus()
            QApplication.processEvents()
            focused_img = card.grab().toImage()
            assert _has_color_pixels(focused_img, expected_ring_hex)
        finally:
            setTheme(Theme.LIGHT)
            QApplication.processEvents()


class TestFeatureCardAndCategoryHomePage:
    def test_feature_card_keyboard_accessibility_and_theme_sync(self, qtbot):
        setTheme(Theme.LIGHT)
        QApplication.processEvents()
        card = FeatureCard(icon_path="", title="PDF 合并", description="合并多个 PDF 文件")
        qtbot.addWidget(card)
        card.show()
        try:
            assert isinstance(card, AccessibleClickableCard)
            assert card.focusPolicy() == Qt.FocusPolicy.StrongFocus
            assert card.accessibleName() == "PDF 合并"
            assert "合并多个 PDF 文件" in card.accessibleDescription()

            card.activateWindow()
            card.setFocus()
            QApplication.processEvents()
            assert _has_color_pixels(card.grab().toImage(), Colors.FOCUS_RING_LIGHT)

            with qtbot.waitSignal(card.clicked, timeout=500):
                qtbot.keyClick(card, Qt.Key.Key_Return)

            # Toggle theme while focused: focus ring must survive _update_theme & drop shadow
            setTheme(Theme.DARK)
            QApplication.processEvents()
            assert _has_color_pixels(card.grab().toImage(), Colors.FOCUS_RING_DARK)
        finally:
            setTheme(Theme.LIGHT)
            QApplication.processEvents()

    def test_category_home_page_24_cards_keyboard_accessible(self, qtbot):
        features = [
            {"name": f"工具 {i}", "icon": "", "description": f"描述 {i}", "interface": None}
            for i in range(1, 25)
        ]
        page = CategoryHomePage("全部工具", features)
        qtbot.addWidget(page)
        page.show()

        cards = page.findChildren(FeatureCard)
        assert len(cards) == 24

        opened = []
        page.feature_clicked.connect(opened.append)

        for idx, card in enumerate(cards):
            assert card.focusPolicy() == Qt.FocusPolicy.StrongFocus
            assert card.accessibleName() == f"工具 {idx + 1}"
            card.setFocus()
            key = Qt.Key.Key_Return if idx % 2 == 0 else Qt.Key.Key_Space
            qtbot.keyClick(card, key)

        assert opened == [f"工具 {i}" for i in range(1, 25)]


class TestColorCard:
    @pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
    def test_color_card_keyboard_copies_hex_and_shows_infobar(self, qtbot, key):
        card = ColorCard({"hex": "#1A2B3C", "proportion": 0.425})
        qtbot.addWidget(card)
        card.show()
        card.setFocus()

        assert isinstance(card, AccessibleClickableCard)
        assert card.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert "#1A2B3C" in card.accessibleName()
        assert "42.5%" in card.accessibleName()
        assert card.accessibleDescription()

        QApplication.clipboard().clear()
        with patch("ui.widgets.notifications.InfoBar.success") as mock_info:
            qtbot.keyClick(card, key)
            assert QApplication.clipboard().text() == "#1A2B3C"
            mock_info.assert_called_once()


class TestDropImageWidget:
    @pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
    def test_drop_image_keyboard_opens_file_dialog(self, qtbot, key):
        widget = DropImageWidget()
        qtbot.addWidget(widget)
        widget.show()
        widget.setFocus()

        assert isinstance(widget, AccessibleClickableCard)
        assert widget.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert widget.accessibleName()
        assert widget.accessibleDescription()

        with patch(
            "ui.widgets.drop_image.QFileDialog.getOpenFileName",
            return_value=("/tmp/sample.png", "Images (*.png)"),
        ) as mock_dialog:
            with qtbot.waitSignal(widget.image_dropped, timeout=500) as blocker:
                qtbot.keyClick(widget, key)
            mock_dialog.assert_called_once()
            assert blocker.args == ["/tmp/sample.png"]

    def test_drop_image_preserves_drag_and_drop(self, qtbot, tmp_path):
        img_file = tmp_path / "demo.png"
        img_file.write_bytes(b"fake")

        widget = DropImageWidget()
        qtbot.addWidget(widget)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(img_file))])

        enter_event = QDragEnterEvent(
            QPointF(10, 10).toPoint(),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        widget.dragEnterEvent(enter_event)
        assert enter_event.isAccepted()

        drop_event = QDropEvent(
            QPointF(10, 10),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        with qtbot.waitSignal(widget.image_dropped, timeout=500) as blocker:
            widget.dropEvent(drop_event)
        assert len(blocker.args) == 1
        assert Path(blocker.args[0]) == img_file


class TestColorInterfaceBrowseButton:
    def test_browse_button_focusable_and_reuses_file_dialog_flow(self, qtbot):
        started_paths = []
        with patch.object(ColorInterface, "start_extraction", side_effect=started_paths.append), patch(
            "ui.widgets.drop_image.QFileDialog.getOpenFileName",
            return_value=("/tmp/palette.png", "Images (*.png)"),
        ) as mock_dialog:
            iface = ColorInterface()
            qtbot.addWidget(iface)
            iface.show()

            assert hasattr(iface, "browse_btn")
            assert iface.browse_btn.focusPolicy() == Qt.FocusPolicy.StrongFocus
            assert iface.browse_btn.accessibleName()
            assert iface.browse_btn.accessibleDescription()

            iface.browse_btn.setFocus()
            with qtbot.waitSignal(iface.drop_area.image_dropped, timeout=500) as blocker:
                qtbot.keyClick(iface.browse_btn, Qt.Key.Key_Space)
            mock_dialog.assert_called_once()
            assert blocker.args == ["/tmp/palette.png"]
            assert started_paths == ["/tmp/palette.png"]

    def test_browse_button_disabled_while_extracting_and_reenabled_on_finish(self, qtbot):
        iface = ColorInterface()
        qtbot.addWidget(iface)
        with patch("ui.interfaces.image.color_interface.WorkerThread") as mock_worker_cls:
            iface.start_extraction("/tmp/test.png")
            assert not iface.browse_btn.isEnabled()
            assert not iface.drop_area.isEnabled()
            mock_worker_cls.return_value.start.assert_called_once()

        iface.on_finished([{"hex": "#FF0000", "proportion": 1.0}], "")
        assert iface.browse_btn.isEnabled()
        assert iface.drop_area.isEnabled()


class TestColorBar:
    def test_keyboard_navigation_and_copy(self, qtbot):
        colors = [
            {"hex": "#FF0000", "proportion": 0.5},
            {"hex": "#00FF00", "proportion": 0.3},
            {"hex": "#0000FF", "proportion": 0.2},
        ]
        bar = ColorBar(colors)
        qtbot.addWidget(bar)
        bar.resize(300, 50)
        bar.show()

        assert bar.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert bar.focused_index == -1

        bar.activateWindow()
        bar.setFocus()
        QApplication.processEvents()
        assert bar.focused_index == 0
        assert "#FF0000" in bar.accessibleName()
        assert "#FF0000" in bar.toolTip()

        qtbot.keyClick(bar, Qt.Key.Key_Right)
        assert bar.focused_index == 1
        assert "#00FF00" in bar.accessibleName()
        assert "#00FF00" in bar.toolTip()

        qtbot.keyClick(bar, Qt.Key.Key_End)
        assert bar.focused_index == 2
        assert "#0000FF" in bar.accessibleName()

        # Right at last item stays clamped
        qtbot.keyClick(bar, Qt.Key.Key_Right)
        assert bar.focused_index == 2

        qtbot.keyClick(bar, Qt.Key.Key_Home)
        assert bar.focused_index == 0

        # Left at first item stays clamped
        qtbot.keyClick(bar, Qt.Key.Key_Left)
        assert bar.focused_index == 0

        # Enter & Space copy focused color
        qtbot.keyClick(bar, Qt.Key.Key_Right)
        QApplication.clipboard().clear()
        with patch("ui.widgets.notifications.InfoBar.success") as mock_info:
            qtbot.keyClick(bar, Qt.Key.Key_Return)
            assert QApplication.clipboard().text() == "#00FF00"
            mock_info.assert_called_once()

        qtbot.keyClick(bar, Qt.Key.Key_Right)
        with patch("ui.widgets.notifications.InfoBar.success") as mock_info:
            qtbot.keyClick(bar, Qt.Key.Key_Space)
            assert QApplication.clipboard().text() == "#0000FF"
            mock_info.assert_called_once()

        # Focus out resets focused_index
        bar.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        assert bar.focused_index == -1

    def test_minimum_24px_interactive_swatch_width_and_scroll_support(self, qtbot):
        # 20 colors where 19 colors have tiny 0.001 proportions
        colors = [{"hex": "#112233", "proportion": 0.981}] + [
            {"hex": f"#{i:02X}{(i * 11) % 256:02X}{(i * 23) % 256:02X}", "proportion": 0.001}
            for i in range(1, 20)
        ]
        scroll = QScrollArea()
        scroll.resize(300, 80)
        bar = ColorBar(colors)
        scroll.setWidget(bar)
        qtbot.addWidget(scroll)
        scroll.show()

        expected_min_width = 20 * ColorBar.MIN_SWATCH_WIDTH + 19 * bar.spacing
        assert bar.minimumWidth() == expected_min_width
        assert bar.width() >= expected_min_width

        rects = bar._compute_swatch_rects(total_width=300)
        assert len(rects) == 20
        for rect in rects:
            assert rect.width() >= 24
            assert rect.height() == 50

    def test_export_to_image_remains_strictly_proportional(self, qtbot, tmp_path):
        # 99% red + 1% blue in 1000px export: blue should be ~8-10px, NOT clamped to 24px
        colors = [
            {"hex": "#FF0000", "proportion": 0.99},
            {"hex": "#0000FF", "proportion": 0.01},
        ]
        bar = ColorBar(colors)
        qtbot.addWidget(bar)

        out_path = tmp_path / "bar.png"
        assert bar.export_to_image(str(out_path), width=1000, height=40)

        img = QImage(str(out_path))
        assert img.width() == 1000
        assert img.height() == 40

        red_pixels = 0
        blue_pixels = 0
        for x in range(img.width()):
            c = img.pixelColor(x, 20)
            if c.red() > 200 and c.blue() < 50:
                red_pixels += 1
            elif c.blue() > 200 and c.red() < 50:
                blue_pixels += 1

        assert red_pixels >= 980
        assert 5 <= blue_pixels <= 15
