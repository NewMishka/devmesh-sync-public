"""Calm Center appearance. No dependency on sync configuration or networking."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QObject, QSaveFile, QIODevice, Qt, Signal
from PySide6.QtGui import QColor, QPalette


THEMES = {
    'light': dict(canvas='#F5F7F6', surface='#FFFFFF', soft='#EEF3F1', ink='#20332D',
                  muted='#5C6E65', border='#DCE5E0', accent='#087F74', hover='#06695F',
                  selected='#DDF1EA', accent_text='#FFFFFF', disabled='#74847D',
                  disabled_bg='#E9EEEB', danger='#AD3547', warning='#875719',
                  success='#08735D', success_bg='#E4F4EC', warning_bg='#FFF1D9',
                  danger_bg='#FBE9ED'),
    'dark': dict(canvas='#151D1A', surface='#1D2823', soft='#25352D', ink='#EDF5F0',
                 muted='#B0C3B8', border='#3B4E43', accent='#78D9BC', hover='#9AE8CF',
                 selected='#29483B', accent_text='#102D22', disabled='#98ABA0',
                 disabled_bg='#2C3A32', danger='#FFACB8', warning='#F1CB87',
                 success='#8CE0BC', success_bg='#203D30', warning_bg='#423621',
                 danger_bg='#462A32'),
}


_STYLE_TEMPLATE = '''
QWidget { font-family: "Segoe UI", "Noto Sans", "Ubuntu", "DejaVu Sans"; font-size: 13px; color: $ink; }
QMainWindow, QDialog, QWidget#root, QWidget#contentCanvas, QStackedWidget { background: $canvas; }
QMenu { background: $surface; border: 1px solid $border; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 8px 16px; border-radius: 6px; }
QMenu::item:selected { background: $selected; color: $ink; }
QMenu::item:disabled { color: $disabled; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QFrame#sidebar { background: $surface; border-right: 1px solid $border; }
QLabel#brandName { color: $ink; font-size: 18px; font-weight: 700; }
QLabel#brandSubtitle, QLabel#sidebarCaption, QLabel#appSubtitle, QLabel#pageSubtitle,
QLabel#metricLabel, QLabel#activityLabel, QLabel#emptyDescription { color: $muted; }
QLabel#brandSubtitle { font-size: 10px; }
QLabel#sidebarVersion { color: $muted; font-size: 11px; }
QFrame#sidebarBottom { background: $soft; border-radius: 10px; }
QListWidget#navigation { background: $surface; border: none; outline: none; font-size: 14px; }
QListWidget#navigation::item { padding: 13px 12px; margin: 3px 0; border-radius: 8px; color: $muted; }
QListWidget#navigation::item:hover { background: $soft; color: $ink; }
QListWidget#navigation::item:selected { background: $selected; color: $ink; font-weight: 700; }
QListWidget#navigation::item:focus { border: 1px solid $accent; }
QFrame#topbar { background: $surface; border-bottom: 1px solid $border; }
QLabel#appTitle { font-size: 19px; font-weight: 700; }
QLabel#pageTitle { font-size: 26px; font-weight: 700; }
QLabel#sectionTitle { font-size: 15px; font-weight: 700; }
QFrame#panel, QFrame#metricCard, QFrame#emptyCard, QGroupBox { background: $surface; border: 1px solid $border; border-radius: 12px; }
QLabel#metricValue { font-size: 29px; font-weight: 700; }
QLabel#emptyTitle { font-size: 22px; font-weight: 700; }
QLabel#emptyHint, QFrame#storageRoute { background: $soft; border-radius: 8px; padding: 8px; color: $muted; }
QLabel#onboardingMarker { color: $accent; font-weight: 700; }
QLabel#connectionBadge { background: $soft; color: $muted; padding: 8px 11px; border-radius: 8px; }
QLabel#connectionBadge[state="success"] { background: $success_bg; color: $success; }
QLabel#connectionBadge[state="warning"] { background: $warning_bg; color: $warning; }
QLabel#connectionBadge[state="danger"] { background: $danger_bg; color: $danger; }
QGroupBox { margin-top: 14px; padding: 16px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; }
QPushButton { min-height: 20px; padding: 9px 13px; border: 1px solid $border; border-radius: 8px; background: $surface; color: $ink; font-weight: 600; }
QPushButton:hover { background: $soft; border-color: $muted; }
QPushButton:pressed { background: $selected; }
QPushButton:focus { border: 2px solid $accent; padding: 8px 12px; }
QPushButton:disabled { background: $disabled_bg; color: $disabled; border-color: $border; }
QPushButton#primary { background: $accent; color: $accent_text; border-color: $accent; }
QPushButton#primary:hover { background: $hover; border-color: $hover; }
QPushButton#primary:disabled { background: $disabled_bg; color: $disabled; border-color: $border; }
QPushButton#danger { color: $danger; }
QPushButton#ghost { background: transparent; color: $accent; border-color: transparent; }
QPushButton#ghost:hover { background: $soft; }
QPushButton#ghost:focus { border-color: $accent; }
QTableWidget, QListWidget, QPlainTextEdit { background: $surface; alternate-background-color: $soft; border: 1px solid $border; border-radius: 8px; gridline-color: $border; selection-background-color: $selected; selection-color: $ink; }
QTableWidget::item { padding: 9px; border-bottom: 1px solid $border; }
QListWidget#remoteFolders::item { padding: 8px; min-height: 22px; border-radius: 5px; }
QTableWidget::item:selected { background: $selected; color: $ink; }
QHeaderView::section { background: $soft; color: $muted; padding: 10px; border: none; border-bottom: 1px solid $border; font-weight: 600; }
QLineEdit, QComboBox, QSpinBox { background: $surface; color: $ink; padding: 8px; border: 1px solid $border; border-radius: 7px; selection-background-color: $selected; selection-color: $ink; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: $accent; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled { background: $disabled_bg; color: $disabled; }
QComboBox { padding-right: 38px; min-height: 22px; combobox-popup: 0; }
QComboBox:hover, QSpinBox:hover { border-color: $muted; }
QComboBox::drop-down { subcontrol-origin: border; subcontrol-position: top right; width: 30px; border: none; background: $soft; border-top-right-radius: 7px; border-bottom-right-radius: 7px; margin: 1px; }
QComboBox::drop-down:hover { background: $selected; }
QComboBox::down-arrow { image: url("$down_icon"); width: 16px; height: 16px; }
QComboBox::down-arrow:disabled { image: url("$down_disabled_icon"); }
QComboBox QAbstractItemView { background: $surface; color: $ink; selection-background-color: $selected; selection-color: $ink; border: 1px solid $border; border-radius: 8px; padding: 5px; outline: none; }
QComboBox QAbstractItemView::item { min-height: 30px; padding: 3px 8px; border-radius: 5px; }
QComboBox QAbstractItemView::item:hover { background: $soft; }
QSpinBox { padding-right: 34px; min-height: 22px; }
QSpinBox::up-button { subcontrol-origin: border; subcontrol-position: top right; width: 28px; height: 18px; margin-top: 2px; margin-right: 2px; border: none; border-top-right-radius: 6px; background: $soft; }
QSpinBox::down-button { subcontrol-origin: border; subcontrol-position: bottom right; width: 28px; height: 18px; margin-bottom: 2px; margin-right: 2px; border: none; border-bottom-right-radius: 6px; background: $soft; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: $selected; }
QSpinBox::up-button:pressed, QSpinBox::down-button:pressed { background: $border; }
QSpinBox::up-arrow { image: url("$up_icon"); width: 13px; height: 13px; }
QSpinBox::down-arrow { image: url("$down_icon"); width: 13px; height: 13px; }
QSpinBox::up-arrow:disabled, QSpinBox::up-arrow:off { image: url("$up_disabled_icon"); }
QSpinBox::down-arrow:disabled, QSpinBox::down-arrow:off { image: url("$down_disabled_icon"); }
QCheckBox { spacing: 9px; }
QCheckBox::indicator { width: 18px; height: 18px; border: 1px solid $muted; border-radius: 5px; background: $surface; }
QCheckBox::indicator:hover { border-color: $accent; background: $soft; }
QCheckBox::indicator:checked { image: url("$check_icon"); background: $accent; border-color: $accent; }
QCheckBox::indicator:disabled { background: $disabled_bg; border-color: $disabled; }
QCheckBox:disabled { color: $disabled; }
QSlider::groove:horizontal { height: 6px; background: $border; border-radius: 3px; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 3px; }
QSlider::handle:horizontal { width: 18px; height: 18px; margin: -6px 0; background: $accent; border: 2px solid $surface; border-radius: 9px; }
QSlider::handle:horizontal:hover { background: $hover; }
QSlider::handle:horizontal:disabled, QSlider::sub-page:horizontal:disabled { background: $disabled; }
QSlider::groove:vertical { width: 6px; background: $border; border-radius: 3px; }
QSlider::sub-page:vertical { background: $accent; border-radius: 3px; }
QSlider::handle:vertical { width: 18px; height: 18px; margin: 0 -6px; background: $accent; border: 2px solid $surface; border-radius: 9px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; border: none; }
QScrollBar::handle:vertical { background: $muted; min-height: 28px; border-radius: 3px; }
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: $accent; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; border: none; }
QScrollBar::handle:horizontal { background: $muted; min-width: 28px; border-radius: 3px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; background: transparent; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { background: $surface; color: $ink; border: 1px solid $border; padding: 6px; }
QMenu { background: $surface; color: $ink; border: 1px solid $border; }
QMenu::item:selected { background: $selected; }
QScrollArea { border: none; background: $canvas; }
QScrollArea > QWidget > QWidget { background: $canvas; }
QFrame#logPanel, QStatusBar { background: $surface; color: $muted; border-top: 1px solid $border; }
QProgressBar { min-height: 6px; max-height: 6px; border: none; background: $soft; border-radius: 3px; }
QProgressBar::chunk { background: $accent; border-radius: 3px; }
'''


def control_icon(mode, name):
    """Paths work in the source checkout and PyInstaller's resource root."""
    return (Path(__file__).resolve().parent / 'assets' / 'control-icons' / f'{name}-{mode}.svg').as_posix()


def stylesheet(mode):
    from string import Template
    values = dict(THEMES[mode])
    for token, name in (('down_icon', 'chevron-down'), ('up_icon', 'chevron-up'),
                        ('down_disabled_icon', 'chevron-down-disabled'),
                        ('up_disabled_icon', 'chevron-up-disabled'), ('check_icon', 'check')):
        values[token] = control_icon(mode, name)
    return Template(_STYLE_TEMPLATE).substitute(values)


class ThemeManager(QObject):
    applied = Signal(str)

    def __init__(self, app, path, parent=None):
        super().__init__(parent)
        self.app = app
        self.path = Path(path)
        self.mode = 'system'
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(value, dict) and value.get('theme') in ('system', 'light', 'dark'):
                self.mode = value['theme']
        except (OSError, ValueError, UnicodeError):
            pass
        self._scheme = app.styleHints().colorScheme()
        app.styleHints().colorSchemeChanged.connect(self._system_changed)
        self._apply()

    def set_mode(self, mode):
        if mode not in ('system', 'light', 'dark'):
            raise ValueError('Unknown appearance mode')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        target = QSaveFile(str(self.path))
        target.setDirectWriteFallback(False)
        data = json.dumps({'theme': mode}).encode('utf-8')
        if not target.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError('Не удалось открыть файл оформления.')
        if target.write(data) != len(data):
            target.cancelWriting()
            raise OSError('Не удалось записать оформление.')
        if not target.commit():
            raise OSError('Не удалось сохранить оформление.')
        self.mode = mode
        # Re-read the platform preference when returning from a fixed theme.
        self._scheme = self.app.styleHints().colorScheme()
        self._apply()

    def _system_changed(self, scheme):
        self._scheme = scheme
        if self.mode == 'system':
            self._apply()

    def _apply(self):
        self.effective = ('dark' if self._scheme == Qt.ColorScheme.Dark else 'light') if self.mode == 'system' else self.mode
        c = THEMES[self.effective]
        palette = QPalette()
        for role, token in (
            ('Window', 'canvas'), ('WindowText', 'ink'), ('Base', 'surface'),
            ('AlternateBase', 'soft'), ('Text', 'ink'), ('Button', 'surface'),
            ('ButtonText', 'ink'), ('Highlight', 'selected'), ('HighlightedText', 'ink'),
            ('ToolTipBase', 'surface'), ('ToolTipText', 'ink'), ('PlaceholderText', 'muted'),
            ('Link', 'accent'), ('BrightText', 'accent_text'),
        ):
            palette.setColor(getattr(QPalette.ColorRole, role), QColor(c[token]))
        for role in ('WindowText', 'Text', 'ButtonText'):
            palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor(c['disabled']))
        self.app.setPalette(palette)
        self.app.setStyleSheet(stylesheet(self.effective))
        self.applied.emit(self.effective)
