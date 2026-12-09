"""Themed native controls retain real keyboard and pointer interactions."""
import importlib.util
import os
from pathlib import Path
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class ControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        cls.app.setStyle('Fusion')

    def setUp(self):
        from PySide6.QtWidgets import QWidget, QVBoxLayout, QComboBox, QSpinBox, QSlider, QCheckBox
        from PySide6.QtCore import Qt
        self.window = QWidget()
        self.layout = QVBoxLayout(self.window)
        self.combo = QComboBox()
        self.combo.addItems(['Как в системе', 'Светлая', 'Тёмная'])
        self.spin = QSpinBox()
        self.spin.setRange(5, 1440)
        self.spin.setValue(10)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 20)
        self.check = QCheckBox('Включить проверку')
        for widget in (self.combo, self.spin, self.slider, self.check):
            self.layout.addWidget(widget)
        self.window.resize(360, 240)
        self.window.show()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def apply(self, mode):
        from ui_theme import stylesheet
        self.app.setStyleSheet(stylesheet(mode))
        self.app.processEvents()

    def test_icons_are_valid_in_source_and_relocated_bundle(self):
        import ui_theme
        from PySide6.QtSvg import QSvgRenderer
        from unittest.mock import patch
        import shutil
        import tempfile
        for mode in ('light', 'dark'):
            for name in ('chevron-down', 'chevron-up', 'check'):
                self.assertTrue(QSvgRenderer(ui_theme.control_icon(mode, name)).isValid())
        with tempfile.TemporaryDirectory() as temp:
            # Windows runners may return a short/junction TEMP spelling while
            # control_icon resolves the same directory to its canonical path.
            bundle = Path(temp).resolve()
            shutil.copytree(Path(ui_theme.__file__).parent / 'assets/control-icons', bundle / 'assets/control-icons')
            with patch.object(ui_theme, '__file__', str(bundle / 'ui_theme.py')):
                icon = ui_theme.control_icon('dark', 'chevron-down')
                self.assertTrue(Path(icon).is_relative_to(bundle))
                self.assertTrue(QSvgRenderer(icon).isValid())

    def test_spin_button_hit_targets_work_without_touching_value_on_theme_change(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QStyleOptionSpinBox, QStyle
        for mode in ('light', 'dark'):
            self.apply(mode)
            self.assertEqual(self.spin.value(), 10)
            option = QStyleOptionSpinBox()
            self.spin.initStyleOption(option)
            up = self.spin.style().subControlRect(QStyle.ComplexControl.CC_SpinBox, option,
                                                QStyle.SubControl.SC_SpinBoxUp, self.spin)
            self.assertGreaterEqual(up.width(), 24)
            QTest.mouseClick(self.spin, Qt.MouseButton.LeftButton, pos=up.center())
            self.assertEqual(self.spin.value(), 11)
            QTest.keyClick(self.spin, Qt.Key.Key_Down)
            self.assertEqual(self.spin.value(), 10)
        self.spin.setValue(1440)
        QTest.keyClick(self.spin, Qt.Key.Key_Up)
        self.assertEqual(self.spin.value(), 1440)

    def test_combo_keyboard_popup_slider_and_checkbox_remain_usable(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        for mode in ('light', 'dark'):
            self.apply(mode)
            self.combo.setCurrentIndex(0)
            self.combo.setFocus()
            QTest.keyClick(self.combo, Qt.Key.Key_Down)
            self.assertEqual(self.combo.currentText(), 'Светлая')
            self.combo.showPopup()
            self.app.processEvents()
            self.assertTrue(self.combo.view().isVisible())
            self.combo.hidePopup()
            self.slider.setValue(10)
            QTest.keyClick(self.slider, Qt.Key.Key_Right)
            self.assertEqual(self.slider.value(), 11)
            self.check.setChecked(False)
            QTest.keyClick(self.check, Qt.Key.Key_Space)
            self.assertTrue(self.check.isChecked())
            self.assertFalse(self.window.grab().isNull())
