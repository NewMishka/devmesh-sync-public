#!/usr/bin/env python3
"""DevMesh Sync GUI: optional PySide6 shell over the versioned CLI engine.

All sync and diagnosis actions run through codex_sync.py via QProcess (no shell).
No secrets are stored here; rclone credentials remain in rclone configuration.
"""
from __future__ import annotations

import os
import codecs
import copy
import json
import uuid
from pathlib import Path
import sys
import textwrap
import webdav_setup
import background

try:
    from PySide6.QtCore import Qt, QEvent, QProcess, QProcessEnvironment, QTimer, QObject, QThread, Signal, QElapsedTimer, Slot, QTranslator, QLibraryInfo, QDateTime, QSize
    from PySide6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
        QFormLayout, QFrame, QListWidget, QStackedWidget, QLabel,
        QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
        QAbstractItemView, QMessageBox, QFileDialog, QDialog,
        QDialogButtonBox, QLineEdit, QPlainTextEdit, QComboBox,
        QSpinBox, QCheckBox, QGroupBox, QInputDialog, QProgressBar, QScrollArea, QSystemTrayIcon, QMenu,
    )
except ImportError as exc:
    print("Для графического интерфейса нужен PySide6.\n"
          "Установите: python -m pip install -r requirements-gui.txt\n"
          "Консольная версия доступна: python codex_sync.py\n"
          f"Причина загрузки Qt: {exc}", file=sys.stderr)
    raise SystemExit(2)

import codex_sync as engine
from ui_presentation import home_state, connection_state
from ui_theme import ThemeManager, stylesheet
from branding import application_icon, configure_application, prepare_process_identity
from gui_model import (UIError, read_settings, validate_settings, save_settings,
                       add_project, remove_project, scan_snapshot,
                       command_args, proposed_project_name, canonical_project,
                       attach_discovered_project, schedule_state)

VERSION = engine.VERSION
GUI_VERSION = '0.6.12'
BASE = Path(__file__).resolve().parent


def engine_process_command(*args):
    """Return the native packaged CLI, or Python + source for developers."""
    if getattr(sys, 'frozen', False):
        binary = 'DevMeshCLI.exe' if os.name == 'nt' else 'DevMeshCLI'
        return str(Path(sys.executable).with_name(binary)), list(args)
    return sys.executable, ['-u', str(BASE / 'codex_sync.py'), *args]
# Compatibility for integrations that apply the default stylesheet directly.
STYLE = stylesheet('light')


def button(title, callback, primary=False):
    b = QPushButton(title)
    if primary:
        b.setObjectName('primary')
    b.clicked.connect(callback)
    return b


def layout_row(*widgets, stretch_last=False):
    row = QHBoxLayout()
    row.setSpacing(9)
    for w in widgets:
        row.addWidget(w)
    if stretch_last:
        row.addStretch()
    return row


def heading(title, subtitle=''):
    v = QVBoxLayout()
    v.setSpacing(5)
    h = QLabel(title)
    h.setObjectName('pageTitle')
    v.addWidget(h)
    if subtitle:
        sub = QLabel(subtitle)
        sub.setObjectName('pageSubtitle')
        sub.setWordWrap(True)
        v.addWidget(sub)
    return v





def _section_card(title, description):
    card = QGroupBox(title)
    layout = QVBoxLayout(card)
    layout.setSpacing(12)
    if description:
        hint = QLabel(description)
        hint.setObjectName('pageSubtitle')
        hint.setWordWrap(True)
        layout.addWidget(hint)
    return card, layout


def _expandable_section(title, description):
    card, layout = _section_card(title, description)
    toggle = QPushButton('Показать операции  ▾')
    toggle.setCheckable(True)
    toggle.setAccessibleName(title)
    controls = QHBoxLayout()
    controls.addWidget(toggle)
    controls.addStretch()
    layout.addLayout(controls)
    panel = QWidget()
    content = QVBoxLayout(panel)
    content.setContentsMargins(0, 3, 0, 0)
    content.setSpacing(12)
    panel.setVisible(False)
    toggle.toggled.connect(panel.setVisible)
    toggle.toggled.connect(lambda opened: toggle.setText('Скрыть операции  ▴' if opened else 'Показать операции  ▾'))
    layout.addWidget(panel)
    return card, content, panel, toggle


class AddProjectDialog(QDialog):
    def __init__(self, parent=None, candidate=None):
        super().__init__(parent)
        self.setWindowIcon(application_icon())
        self.setWindowTitle('Добавить локальный проект')
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.local = QLineEdit(candidate or '')
        self.name = QLineEdit(proposed_project_name(candidate) if candidate else '')
        row = QWidget()
        r = QHBoxLayout(row); r.setContentsMargins(0, 0, 0, 0)
        r.addWidget(self.local, 1)
        r.addWidget(button('Обзор…', self.pick_path))
        form.addRow('Каталог на АРМ:', row)
        form.addRow('Имя проекта на SSD:', self.name)
        lay.addLayout(form)
        hint = QLabel('Существующие файлы не перемещаются. После добавления проект необходимо инициализировать.')
        hint.setWordWrap(True)
        lay.addWidget(hint)
        bbox = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bbox.button(QDialogButtonBox.StandardButton.Ok).setText('Добавить')
        bbox.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        bbox.accepted.connect(self.accept); bbox.rejected.connect(self.reject)
        lay.addWidget(bbox)

    def pick_path(self):
        selected = QFileDialog.getExistingDirectory(self, 'Выберите проект', self.local.text() or str(Path.home()))
        if selected:
            self.local.setText(selected)
            if not self.name.text().strip():
                self.name.setText(proposed_project_name(selected))


class SetupTask(QThread):
    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = ''

    def run(self):
        try:
            self.result = self.operation()
        except (UIError, engine.SyncError) as exc:
            self.error = str(exc)
        except Exception:
            self.error = 'Не удалось выполнить операцию. Проверьте доступ к файлам настроек и свободное место.'
        finally:
            self.operation = None  # Release references to credentials.


class SetupDialog(QDialog):
    def __init__(self, cfg=None, parent=None, digest=None):
        super().__init__(parent)
        self.setWindowIcon(application_icon())
        self.setWindowTitle('Мастер настройки DevMesh Sync')
        self.resize(800, 780)
        self.cfg = copy.deepcopy(cfg or {})
        self.digest = digest
        self.task = None
        self._task_completed = None
        self.rclone_path = None
        self.original_rclone = None
        self.loaded_remote = None
        self.requested_transfer = None
        self.projects = [dict(p) for p in cfg['projects']] if cfg else []
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        container_layout = QVBoxLayout(content)
        self.stage_title = QLabel('1. Подключение → 2. Проекты → 3. Проверка и первый перенос')
        self.stage_title.setWordWrap(True)
        container_layout.addWidget(self.stage_title)
        self.stage_stack = QStackedWidget()
        container_layout.addWidget(self.stage_stack)
        connection_page = QWidget()
        layout = QVBoxLayout(connection_page)
        self.stage_stack.addWidget(connection_page)
        layout.addLayout(heading('Подключение',
                                'Укажите доступ к WebDAV и папку на SSD. Проекты выберем на следующем шаге.'))
        form = QFormLayout()
        self.remote = QLineEdit(cfg['remote_root'] if cfg else 'keenetic:Codex-Projects')
        self.remote.hide()  # Compatibility with project validation; derived from separate fields.
        remote_name, folder = self.remote.text().split(':', 1)
        self.remote_name = QLineEdit(remote_name)
        self.url = QLineEdit()
        self.url.setPlaceholderText('https://адрес-роутера/webdav/')
        self.login = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText('Пустое поле — сохранить существующий пароль')
        self.folder = QLineEdit(folder)
        form.addRow('HTTPS адрес WebDAV:', self.url)
        form.addRow('Имя подключения (remote):', self.remote_name)
        form.addRow('Логин WebDAV:', self.login)
        form.addRow('Пароль WebDAV:', self.password)
        form.addRow('Папка на SSD:', self.folder)
        layout.addLayout(form)
        self.browse_remote_button = button('Выбрать папку на SSD', lambda: self.browse_remote(''))
        self.create_remote_button = button('Создать подпапку в указанном пути…', self.create_selected_remote_child)
        self.create_path_button = button('Создать папку по указанному пути', self.create_remote_folder)
        self.create_path_button.setToolTip('Создать ровно путь из поля «Папка на SSD», если его ещё нет.')
        layout.addLayout(layout_row(self.browse_remote_button, stretch_last=True))
        folder_advanced, folder_advanced_layout, self.folder_advanced_panel, self.folder_advanced_toggle = _expandable_section(
            'Дополнительно: создание по пути', 'Для введённого пути, который ещё не существует на SSD.')
        folder_advanced_layout.addWidget(self.create_path_button)
        folder_advanced_layout.addWidget(self.create_remote_button)
        layout.addWidget(folder_advanced)
        self.remote_browser = QWidget()
        browser_layout = QVBoxLayout(self.remote_browser)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        self.remote_browser_path = QLabel('Папки на SSD')
        self.remote_browser_path.setWordWrap(True)
        browser_layout.addWidget(self.remote_browser_path)
        self.remote_location = ''
        self.remote_folders = QListWidget()
        self.remote_folders.setObjectName('remoteFolders')
        self.remote_folders.setMinimumHeight(110)
        self.remote_folders.setMaximumHeight(160)
        self.remote_folders.itemDoubleClicked.connect(lambda _: self.open_remote_folder())
        browser_layout.addWidget(self.remote_folders)
        self.up_remote_button = button('На уровень выше', self.remote_parent)
        self.open_remote_button = button('Открыть папку', self.open_remote_folder)
        self.choose_remote_button = button('Использовать папку', self.choose_remote_folder)
        self.create_child_button = button('Создать подпапку здесь…', self.create_remote_child)
        self.remote_folders.currentRowChanged.connect(self.update_remote_folder_actions)
        self.update_remote_folder_actions()
        browser_layout.addLayout(layout_row(self.up_remote_button, self.open_remote_button,
                                           self.choose_remote_button, stretch_last=True))
        browser_layout.addLayout(layout_row(self.create_child_button, stretch_last=True))
        layout.addWidget(self.remote_browser)
        self.remote_browser.hide()
        for edit in (self.remote_name, self.url, self.login, self.password):
            edit.textChanged.connect(self.invalidate_remote_browser)
        self.check_button = button('Проверить соединение', self.check)
        self.connection_status = QLabel('Загрузка существующего подключения…')
        self.connection_status.setWordWrap(True)
        layout.addLayout(layout_row(self.check_button, self.connection_status))
        for edit in (self.remote_name, self.url, self.login, self.password, self.folder):
            edit.textChanged.connect(self.connection_edited)
        self.remote_name.editingFinished.connect(self.load_remote)
        layout.addStretch()
        projects_page = QWidget()
        layout = QVBoxLayout(projects_page)
        self.stage_stack.addWidget(projects_page)
        layout.addLayout(heading('Проекты', 'Добавьте проекты в список. На этом шаге файлы не переносятся.'))
        self.local_column, local_layout = _section_card('Проекты на АРМ',
            'Файлы на этом компьютере. Выберите найденную папку или укажите свою для первой загрузки на SSD.')
        local_layout.addLayout(layout_row(button('Найти проекты', self.scan),
                                         button('Искать в папке…', self.scan_folder)))
        self.include_plain_folders = QCheckBox('Показать и обычные папки при поиске в выбранном каталоге')
        local_layout.addWidget(self.include_plain_folders)
        self.discovered = QListWidget()
        self.discovered.setMinimumHeight(120)
        self.discovered.setMaximumHeight(180)
        self.discovered.itemDoubleClicked.connect(self.from_discovery)
        local_layout.addWidget(self.discovered)
        self.add_local_button = button('Добавить для загрузки →', self.add_selected_local)
        local_layout.addWidget(self.add_local_button)
        self.local_notice = QLabel('Укажите имя проекта на SSD. Файлы остаются на компьютере до подтверждённого первого переноса.')
        self.local_notice.setWordWrap(True)
        local_layout.addWidget(self.local_notice)
        local_layout.addStretch()
        self.ssd_column, ssd_layout = _section_card('Проекты на SSD',
            'Готовые проекты хранилища. Выберите проекты для первого скачивания на этот компьютер.')
        self.find_ssd_button = button('Найти проекты на SSD', self.find_ssd_projects)
        ssd_layout.addWidget(self.find_ssd_button)
        self.ssd_projects = QListWidget()
        self.ssd_projects.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.ssd_projects.setMinimumHeight(120)
        self.ssd_projects.setMaximumHeight(180)
        ssd_layout.addWidget(self.ssd_projects)
        self.attach_ssd_button = button('← Добавить для скачивания', self.attach_ssd_projects)
        self.attach_ssd_button.setEnabled(False)
        self.ssd_projects.itemSelectionChanged.connect(
            lambda: self.attach_ssd_button.setEnabled(bool(self.ssd_projects.selectedItems())))
        ssd_layout.addWidget(self.attach_ssd_button)
        self.ssd_notice = QLabel('Выберите папку на компьютере. Отсутствующие папки проектов будут созданы при первом переносе.')
        self.ssd_notice.setWordWrap(True)
        ssd_layout.addWidget(self.ssd_notice)
        ssd_layout.addStretch()
        self.discovered_ssd = []
        project_columns = QHBoxLayout()
        project_columns.addWidget(self.local_column, 1)
        project_columns.addWidget(self.ssd_column, 1)
        layout.addLayout(project_columns)
        layout.addWidget(QLabel('Можно продолжить без проектов и сохранить только подключение.'))
        review_page = QWidget()
        layout = QVBoxLayout(review_page)
        self.stage_stack.addWidget(review_page)
        layout.addLayout(heading('Проверка и первый перенос', 'Проверьте папки и направление первого переноса.'))
        self.review_summary = QLabel()
        self.review_summary.setWordWrap(True)
        layout.addWidget(self.review_summary)
        layout.addWidget(QLabel('Подключаемые проекты — направление только для первого переноса:'))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(['Проект', 'Папка на АРМ', 'Первый перенос'])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(130)
        layout.addWidget(self.table)
        layout.addLayout(layout_row(button('Отключить проект', self.remove), stretch_last=True))
        advice = QLabel('После первого переноса синхронизация работает в обе стороны. «Сохранить» только запоминает подключение и проекты, даже если список пуст. Для переноса выберите проект на главном экране и нажмите «Первый перенос…»: приложение покажет источник и назначение для подтверждения. Пароль хранится в пользовательском конфиге rclone в обратимо скрытом виде; сохраняется резервная копия.')
        advice.setWordWrap(True)
        layout.addWidget(advice)
        self.transfer_review = QLabel('Выберите проект для первого переноса или сохраните только настройки.')
        self.transfer_review.setWordWrap(True)
        layout.addWidget(self.transfer_review)
        layout.addWidget(QLabel('При отключении проекта файлы на АРМ и SSD сохраняются.'))
        layout.addStretch()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText('Сохранить')
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        self.transfer_button = button('Сохранить и перенести…', self.save_and_transfer, primary=True)
        self.transfer_button.setEnabled(False)
        self.transfer_button.setToolTip('Сохранить настройки и перейти к подтверждению первого переноса выделенного проекта.')
        self.buttons.addButton(self.transfer_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.table.itemSelectionChanged.connect(self.update_transfer_selection)
        self.buttons.accepted.connect(self.accept); self.buttons.rejected.connect(self.reject)
        self.back_stage_button = button('← Назад', lambda: self.set_stage(self.stage_stack.currentIndex() - 1))
        self.next_stage_button = button('К проектам →', lambda: self.set_stage(self.stage_stack.currentIndex() + 1), primary=True)
        footer = QHBoxLayout()
        footer.addWidget(self.back_stage_button)
        footer.addStretch()
        footer.addWidget(self.buttons)
        footer.addWidget(self.next_stage_button)
        outer.addLayout(footer)
        self.refresh_table()
        self.set_stage(0)
        screen = QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            self.resize(min(960, available.width() - 40), min(760, available.height() - 70))
        QTimer.singleShot(0, self.load_connection)

    def set_stage(self, index):
        if self.task is not None:
            return
        index = max(0, min(2, index))
        self.stage_stack.setCurrentIndex(index)
        self.back_stage_button.setVisible(index > 0)
        self.next_stage_button.setVisible(index < 2)
        self.next_stage_button.setText('К проектам →' if index == 0 else 'Проверить список →')
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setVisible(index == 2)
        self.transfer_button.setVisible(index == 2)
        self.review_summary.setText(f"SSD: {self.remote.text()}\nПроектов: {len(self.projects)}. "
                                    '«Сохранить» запоминает настройки без переноса файлов.')
        self.update_transfer_selection()

    def connection_edited(self):
        self.remote.setText(self.remote_name.text().strip() + ':' + self.folder.text().strip())
        self.connection_status.setText('Параметры изменены — проверьте соединение.')
        if hasattr(self, 'ssd_projects'):
            self.ssd_projects.clear()
            self.discovered_ssd = []
            self.ssd_notice.setText('Параметры изменились. Повторите поиск проектов на SSD.')

    def invalidate_remote_browser(self):
        self.remote_folders.clear()
        self.remote_browser.hide()
        self.remote_location = ''

    def remote_folder_task(self, operation, completed, for_browse=False):
        if self.task is not None:
            return
        path, original = self.rclone_path, self.original_rclone
        fields = tuple(edit.text() for edit in (self.remote_name, self.url, self.login, self.password, self.folder))
        if for_browse:
            # Browsing validates credentials, not a target the user has yet to choose.
            # This placeholder is never saved or used for a remote operation.
            fields = (*fields[:4], 'Browse')
        def run():
            if path is None:
                raise UIError('Настройки подключения ещё не загружены. Повторите после загрузки.')
            prepared = webdav_setup.prepare_connection(path, *fields)
            if prepared.original != original:
                raise UIError('Настройки rclone изменены другим процессом. Откройте мастер заново.')
            return operation(prepared)
        self.run_task(run, completed)

    def browse_remote(self, parent=''):
        if self.task is not None:
            return
        self.connection_status.setText('Чтение папок SSD…')
        def completed(entries):
            self.remote_location = parent
            self.remote_folders.clear()
            for entry in entries:
                self.remote_folders.addItem(entry['name'] + ('' if entry['supported'] else ' — неподдерживаемое имя'))
                item = self.remote_folders.item(self.remote_folders.count() - 1)
                item.setData(Qt.ItemDataRole.UserRole, entry)
                if not entry['supported']:
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    item.setToolTip('Поддерживаются имена из латиницы, цифр, дефиса и подчёркивания.')
            self.remote_browser_path.setText('Папки SSD: /' + parent)
            self.up_remote_button.setEnabled(bool(parent))
            self.remote_browser.show()
            self.connection_status.setText('Выберите папку в списке. Для сохранения будет отдельно проверена выбранная папка.'
                                           if entries else 'В этой папке нет вложенных папок. Можно создать новую по указанному пути.')
        self.remote_folder_task(lambda prepared: webdav_setup.list_remote_folders(prepared, parent), completed, for_browse=True)

    def selected_remote_folder(self):
        item = self.remote_folders.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item else None
        return value if value and value.get('supported') else None

    def update_remote_folder_actions(self, *_):
        selected = bool(self.selected_remote_folder())
        self.open_remote_button.setEnabled(selected)
        self.choose_remote_button.setEnabled(selected)
        self.create_child_button.setEnabled(True)

    def create_selected_remote_child(self):
        self.prompt_remote_child(self.folder.text().strip())

    def create_remote_child(self):
        entry = self.selected_remote_folder()
        self.prompt_remote_child(entry['path'] if entry else self.remote_location)

    def prompt_remote_child(self, parent):
        if self.task is not None:
            return
        name, accepted = QInputDialog.getText(self, 'Новая папка на SSD',
            'Создать внутри «/' + parent + '». Имя: латиница, цифры, дефис и подчёркивание.', text='Projects')
        if not accepted:
            return
        name = name.strip()
        if not engine.SLUG.fullmatch(name):
            QMessageBox.warning(self, 'Недопустимое имя', 'Используйте латиницу, цифры, дефис и подчёркивание.')
            return
        self.folder.setText(parent + '/' + name if parent else name)
        self.create_remote_folder()

    def open_remote_folder(self):
        entry = self.selected_remote_folder()
        if entry:
            self.browse_remote(entry['path'])

    def choose_remote_folder(self):
        entry = self.selected_remote_folder()
        if entry:
            self.folder.setText(entry['path'])
            self.remote_browser.hide()
            self.connection_status.setText('Папка выбрана. Нажмите «Проверить соединение», затем сохраните настройки.')

    def remote_parent(self):
        self.browse_remote(self.remote_location.rsplit('/', 1)[0] if '/' in self.remote_location else '')

    def create_remote_folder(self):
        if self.task is not None:
            return
        target = self.remote.text()
        if QMessageBox.warning(self, 'Создать папку на SSD?',
                'Будет создана только папка «' + target + '». Родительская папка должна существовать. '
                'Существующие файлы не изменяются. Настройки и проекты автоматически не сохраняются. Продолжить?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.connection_status.setText('Создание папки SSD…')
        def completed(_):
            self.remote_browser.hide()
            self.connection_status.setText('Папка создана или уже существует, доступ проверен. Можно сохранить подключение или добавить проекты.')
        self.remote_folder_task(webdav_setup.create_remote_folder, completed)

    def find_ssd_projects(self):
        if self.task is not None:
            return
        self.ssd_projects.clear()
        self.discovered_ssd = []
        configured = copy.deepcopy(self.projects)
        self.ssd_notice.setText('Поиск готовых проектов на SSD…')
        def completed(names):
            self.discovered_ssd = names
            self.ssd_projects.addItems(names)
            self.ssd_notice.setText(
                'Выберите проекты (Ctrl — несколько), затем укажите папку на компьютере.' if names else
                'Готовых новых проектов нет. Проверьте выбранную папку SSD. Проект должен пройти первый запуск на другом компьютере.')
        self.remote_folder_task(lambda prepared: webdav_setup.discover_projects(prepared, configured), completed)

    def attach_ssd_projects(self):
        names = [item.text() for item in self.ssd_projects.selectedItems()]
        if self.task is not None or not names:
            return
        parent = QFileDialog.getExistingDirectory(self, 'Где разместить проекты с SSD?', str(Path.home()))
        if not parent:
            return
        try:
            cfg = validate_settings(self.remote.text(), copy.deepcopy(self.projects))
            for name in names:
                cfg = attach_discovered_project(cfg, name, str(Path(parent) / name), self.discovered_ssd)
            # Publish the whole selection only after every destination passed.
            first_new = len(self.projects)
            self.projects = cfg['projects']
            self.refresh_table()
            self.table.selectRow(first_new)
            for item in list(self.ssd_projects.selectedItems()):
                self.ssd_projects.takeItem(self.ssd_projects.row(item))
            self.ssd_notice.setText('Проекты добавлены в список. Сохраните настройки. Для скачивания выберите первый запуск с источником SSD; файлы пока не копировались.')
        except (UIError, engine.SyncError, OSError) as exc:
            QMessageBox.warning(self, 'Проекты не добавлены', str(exc))

    def run_task(self, operation, completed):
        if self.task is not None:
            return
        self.setEnabled(False)
        task = SetupTask(operation, self)
        self.task = task
        self._task_completed = completed
        # An explicit QObject slot owns the GUI thread context. Plain Python
        # closures must never update widgets from QThread signal callbacks.
        task.finished.connect(self._task_finished, Qt.ConnectionType.QueuedConnection)
        task.start()

    @Slot()
    def _task_finished(self):
        task = self.task
        if task is None:
            return
        # finished is emitted before all native thread cleanup is complete.
        task.wait()
        value, error = task.result, task.error
        completed = self._task_completed
        self._task_completed = None
        self.task = None
        task.deleteLater()
        self.setEnabled(True)
        if error:
            self.connection_status.setText(error)
            QMessageBox.warning(self, 'Операция не выполнена', error)
        else:
            completed(value)

    def load_connection(self):
        name = self.remote_name.text().strip()
        def load():
            path = webdav_setup.config_path()
            original = webdav_setup._read(path)
            try:
                defaults = webdav_setup.connection_defaults(path, name)
            except UIError as exc:
                # A name collision must not prevent choosing a different name.
                # Keep the snapshot for concurrency checks even on this error.
                return path, original, {}, str(exc)
            return path, original, defaults, ''
        def loaded(result):
            self.rclone_path, self.original_rclone, defaults, notice = result
            self.loaded_remote = name
            self.url.setText(defaults.get('url', ''))
            self.login.setText(defaults.get('user', ''))
            self.connection_status.setText(notice or 'Введите параметры или проверьте существующее подключение.')
            self.scan()
        self.run_task(load, loaded)

    def load_remote(self):
        if self.rclone_path is None or self.task is not None:
            return
        name = self.remote_name.text().strip()
        if name == self.loaded_remote:
            return
        try:
            defaults = webdav_setup.connection_defaults(self.rclone_path, name)
            if defaults:
                self.url.setText(defaults.get('url', ''))
                self.login.setText(defaults.get('user', ''))
                self.password.clear()
            self.loaded_remote = name
        except (UIError, OSError) as exc:
            QMessageBox.warning(self, 'Подключение', str(exc))

    def check(self):
        # Capture fields on the UI thread. Obscure and network calls run in worker.
        self.start_connection_task(save=False)

    def start_connection_task(self, save):
        if self.task is not None:
            return
        try:
            cfg = {**self.cfg, **validate_settings(self.remote.text(), self.projects)} if save else None
        except (UIError, engine.SyncError) as exc:
            QMessageBox.warning(self, 'Проверьте настройки', str(exc)); return
        path, original = self.rclone_path, self.original_rclone
        fields = tuple(edit.text() for edit in (self.remote_name, self.url, self.login, self.password, self.folder))
        digest = self.digest
        def operation():
            if path is None:
                raise UIError('Настройки rclone не загружены. Проверьте установку и откройте мастер заново.')
            prepared = webdav_setup.prepare_connection(path, *fields)
            if prepared.original != original:
                raise UIError('Настройки rclone изменены другим процессом. Откройте мастер заново.')
            webdav_setup.check_connection(prepared)
            if save:
                return webdav_setup.commit_connection(prepared, lambda: save_settings(cfg, digest))
            return True
        def completed(result):
            self.connection_status.setText('Соединение с выбранной папкой проверено. Файлы на SSD не изменялись.')
            if save:
                self.result_cfg, self.result_digest = result
                self.password.clear()
                super(SetupDialog, self).accept()
        self.connection_status.setText('Проверка соединения…' if not save else 'Проверка и сохранение…')
        self.run_task(operation, completed)

    def scan(self, roots=None):
        if self.task is not None:
            return
        self.discovered.clear()
        selected = roots if isinstance(roots, list) else None
        include_plain = selected is not None and self.include_plain_folders.isChecked()
        paths = [project['local'] for project in self.projects]
        def operation():
            configured = {engine.safe_local(path) for path in paths}
            return [(path, reason, Path(path) in configured) for path, reason in
                    engine.discover_candidates(selected, include_plain=include_plain, explain=True)]
        def completed(candidates):
            for path, reason, connected in candidates:
                self.discovered.addItem(f'{path} (уже подключён)' if connected else path)
                item = self.discovered.item(self.discovered.count() - 1)
                description = f'Признак проекта: {reason}' if reason else 'Папка без распознанных признаков проекта'
                if connected:
                    description += '. Уже подключён'
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                item.setToolTip(description)
            self.local_notice.setText('Наведите указатель на папку, чтобы увидеть причину обнаружения. Выберите проект для загрузки.' if candidates else
                'Проекты не найдены. Нажмите «Добавить для загрузки →», чтобы выбрать папку вручную, или «Искать в папке…».')
        self.run_task(operation, completed)

    def scan_folder(self):
        selected = QFileDialog.getExistingDirectory(self, 'Где искать проекты?', str(Path.home()))
        if selected:
            self.scan([Path(selected)])

    def from_discovery(self, item):
        if item.flags() & Qt.ItemFlag.ItemIsSelectable:
            self.add(item.text())

    def add_selected_local(self):
        item = self.discovered.currentItem()
        self.add(item.text() if item and item.flags() & Qt.ItemFlag.ItemIsSelectable else None)

    def add(self, candidate=None):
        dialog = AddProjectDialog(self, candidate=candidate if isinstance(candidate, str) else None)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                project = canonical_project(dialog.name.text(), dialog.local.text())
                project['initial_source'] = 'local'
                cfg = validate_settings(self.remote.text(), self.projects + [project])
                self.projects = cfg['projects']
                self.refresh_table()
                self.table.selectRow(len(self.projects) - 1)
            except UIError as exc:
                QMessageBox.warning(self, 'Недопустимый проект', str(exc))

    def remove(self):
        i = self.table.currentRow()
        if i >= 0:
            self.projects.pop(i)
            self.refresh_table()

    def refresh_table(self):
        self.table.setRowCount(len(self.projects))
        for i, p in enumerate(self.projects):
            self.table.setItem(i, 0, QTableWidgetItem(p['name']))
            self.table.setItem(i, 1, QTableWidgetItem(p['local']))
            direction = {'local': 'АРМ → SSD', 'remote': 'SSD → АРМ'}.get(p.get('initial_source'), 'Выбрать при первом запуске')
            self.table.setItem(i, 2, QTableWidgetItem(direction))
        self.table.resizeColumnsToContents()

    def accept(self):
        self.save_with_request(None)

    def update_transfer_selection(self):
        row = self.table.currentRow()
        self.transfer_button.setEnabled(False)
        if row < 0 or not self.table.selectedItems():
            self.transfer_review.setText('Выберите проект для первого переноса или сохраните только настройки.')
            return
        project = self.projects[row]
        try:
            cfg = validate_settings(self.remote.text(), self.projects)
            local, remote, state = engine.project_state(cfg, project, read_only=True)
            if (state / 'initialized.json').is_file():
                self.transfer_review.setText('Первый перенос уже выполнен. Сохраните настройки; синхронизация доступна на главном экране.')
                return
        except (UIError, engine.SyncError, OSError, ValueError) as exc:
            self.transfer_review.setText('Перед первым переносом проверьте настройки: ' + str(exc))
            return
        origin, target = (str(remote), str(local)) if project.get('initial_source') == 'remote' else (str(local), str(remote))
        self.transfer_review.setText('Источник: ' + origin + '\nНазначение: ' + target +
                                    '\nПосле сохранения потребуется отдельно подтвердить перенос.')
        self.transfer_button.setEnabled(True)

    def save_and_transfer(self):
        self.update_transfer_selection()
        if not self.transfer_button.isEnabled():
            return
        row = self.table.currentRow()
        if row < 0 or not self.table.selectedItems():
            return
        self.save_with_request(self.projects[row]['name'])

    def save_with_request(self, project_name):
        self.requested_transfer = None
        if self.cfg and QMessageBox.warning(self, 'Подтверждение изменений',
                'Сохранить изменения подключения и списка проектов? Исходники и состояние синхронизации сохраняются.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.requested_transfer = project_name
        self.start_connection_task(save=True)

    def reject(self):
        if self.task is None:
            self.password.clear()
            super().reject()

    def closeEvent(self, event):
        if self.task is not None:
            event.ignore()
        else:
            self.password.clear()
            super().closeEvent(event)



class ProjectScanWorker(QObject):
    schedule_finished = Signal(int, object)
    """Slow filesystem traversal off the Qt main/UI thread."""
    finished = Signal(int, object, object)

    def __init__(self, cfg, generation):
        super().__init__()
        self.cfg = copy.deepcopy(cfg)
        self.generation = generation

    def run(self):
        self.schedule_finished.emit(self.generation, schedule_state())
        try:
            views, conflicts = scan_snapshot(self.cfg)
            self.finished.emit(self.generation, views, conflicts)
        except Exception as exc:
            self.finished.emit(self.generation, [], {'__error__': [str(exc)]})


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        configure_application(QApplication.instance())
        self.setWindowIcon(application_icon())
        self.setWindowTitle(f'DevMesh Sync v{GUI_VERSION} — Windows / Ubuntu (ядро {VERSION})')
        self.resize(1280, 850)
        self.setMinimumSize(1050, 700)
        self.theme_manager = ThemeManager(QApplication.instance(), engine.APP_DIR / 'appearance.json', self)
        self.cfg = None
        self.digest = None
        self.proc = None
        self.active_actions = []
        self.last_connection_ok = None
        self.last_connection_check = None
        self.last_action = None
        self.cancel_file = None
        self._scan_thread = None
        self._scan_worker = None
        self._scan_pending = False
        self._scan_generation = 0
        self._closing_requested = False
        self.tray = None
        self._quit_requested = False
        self._runtime_path = engine.APP_DIR / 'runtime.json'
        self._runtime_error = ''
        try:
            preferences = background.load_preferences(self._runtime_path)
        except engine.SyncError as exc:
            preferences = {'enabled': False, 'minutes': 10}
            self._runtime_error = str(exc)
        self._auto_enabled = preferences['enabled']
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(preferences['minutes'] * 60 * 1000)
        self._auto_timer.timeout.connect(self._background_tick)
        self._auto_minutes = preferences['minutes']
        self._scan_results = []
        self._scan_conflicts = {}
        self.discovery_proc = None
        self._discovery_digest = None
        self._discovery_prompted = set()
        self._discovery_deferred = False
        self._discovery_timer = QTimer(self)
        self._discovery_timer.setInterval(10 * 60 * 1000)
        self._discovery_timer.timeout.connect(self.discover_projects)
        self._elapsed = QElapsedTimer()
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.timeout.connect(self._update_elapsed)
        self.setup_ui()
        if self._runtime_error:
            self.log_message(self._runtime_error)
        self.theme_manager.applied.connect(self.update_connection_badge)
        self.refresh()
        self._discovery_timer.start()
        QTimer.singleShot(2000, self.discover_projects)
        # First-run landing screen stays visible; start wizard only on click.

    def setup_ui(self):
        root = QWidget()
        root.setObjectName('root')
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Dedicated labels with explicit color avoid theme/Ubuntu palette collisions.
        side = QFrame()
        side.setObjectName('sidebar')
        side.setFixedWidth(220)
        sidebox = QVBoxLayout(side)
        sidebox.setContentsMargins(16, 25, 16, 19)
        sidebox.setSpacing(0)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(11)
        self.brand_logo = QLabel()
        self.brand_logo.setObjectName('brandLogo')
        self.brand_logo.setFixedSize(43, 43)
        self.brand_logo.setPixmap(application_icon().pixmap(QSize(43, 43), self.devicePixelRatioF()))
        self.brand_logo.setAccessibleName('Логотип DevMesh Sync — обмен между папками')
        brand_row.addWidget(self.brand_logo)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(2)
        name = QLabel('DevMesh Sync')
        name.setObjectName('brandName')
        subtitle = QLabel('ВАШИ ПРОЕКТЫ РЯДОМ')
        subtitle.setObjectName('brandSubtitle')
        brand_text.addWidget(name)
        brand_text.addWidget(subtitle)
        brand_row.addLayout(brand_text, 1)
        sidebox.addLayout(brand_row)
        sidebox.addSpacing(34)
        self.nav = QListWidget()
        self.nav.setObjectName('navigation')
        self.nav.setSpacing(2)
        self.nav.addItems(['Обзор', 'Проекты', 'Конфликты', 'История', 'Настройки', 'Диагностика'])
        sidebox.addWidget(self.nav, 1)
        appearance = QLabel('Оформление')
        appearance.setObjectName('sidebarCaption')
        sidebox.addWidget(appearance)
        sidebox.addSpacing(7)
        self.theme_combo = QComboBox()
        self.theme_combo.setAccessibleName('Тема оформления')
        for label, mode in [('Как в системе', 'system'), ('Светлая', 'light'), ('Тёмная', 'dark')]:
            self.theme_combo.addItem(label, mode)
        self.theme_combo.setCurrentIndex(self.theme_combo.findData(self.theme_manager.mode))
        self.theme_combo.currentIndexChanged.connect(self.change_theme)
        sidebox.addWidget(self.theme_combo)
        sidebox.addSpacing(18)
        bottom = QFrame()
        bottom.setObjectName('sidebarBottom')
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(14, 12, 14, 12)
        bottom_layout.setSpacing(6)
        vlabel = QLabel(f'UI {GUI_VERSION} · ядро {VERSION}')
        vlabel.setObjectName('sidebarVersion')
        bottom_layout.addWidget(vlabel)
        caption = QLabel('Этот компьютер ↔ SSD\nWindows · Ubuntu')
        caption.setObjectName('sidebarCaption')
        caption.setWordWrap(True)
        bottom_layout.addWidget(caption)
        sidebox.addWidget(bottom)
        outer.addWidget(side)

        content = QWidget()
        content.setObjectName('contentCanvas')
        c = QVBoxLayout(content)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(0)

        # One unmistakable header action: setup when empty, sync when configured.
        topbar = QFrame()
        topbar.setObjectName('topbar')
        top = QHBoxLayout(topbar)
        top.setContentsMargins(34, 17, 30, 17)
        top.setSpacing(13)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        app_title = QLabel('Рабочее пространство')
        app_title.setObjectName('appTitle')
        app_title.setWordWrap(True)
        app_subtitle = QLabel('Синхронизация проектов через SSD Keenetic')
        app_subtitle.setObjectName('appSubtitle')
        app_subtitle.setWordWrap(True)
        title_col.addWidget(app_title)
        title_col.addWidget(app_subtitle)
        top.addLayout(title_col, 1)
        self.connection = QLabel('●  Не проверено')
        self.connection.setObjectName('connectionBadge')
        top.addWidget(self.connection)
        self.parallel = QSpinBox()
        self.parallel.setRange(1, 3)
        self.parallel.setValue(1)
        self.parallel.setToolTip('Параллельные независимые проекты. Для USB 2.0 рекомендуется 1.')
        self.parallel.setFixedWidth(96)
        self.parallel.setAccessibleName('Число параллельных заданий')
        self.parallel_label = QLabel('Потоков')
        self.sync_all_button = button('Настроить', self.top_primary_action, primary=True)
        self.sync_all_button.setMinimumWidth(154)
        top.addWidget(self.sync_all_button)
        c.addWidget(topbar)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(34, 27, 30, 15)
        body_layout.setSpacing(14)
        self.stack = QStackedWidget()
        body_layout.addWidget(self.stack, 1)
        overview_scroll = QScrollArea()
        overview_scroll.setWidgetResizable(True)
        overview_scroll.setWidget(self.dashboard())
        self.stack.addWidget(overview_scroll)
        self.stack.addWidget(self.projects_page())
        self.stack.addWidget(self.conflicts_page())
        self.stack.addWidget(self.history_page())
        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setWidget(self.settings_page())
        self.stack.addWidget(settings_scroll)
        diagnostics_scroll = QScrollArea()
        diagnostics_scroll.setWidgetResizable(True)
        diagnostics_scroll.setWidget(self.diagnostics_page())
        self.stack.addWidget(diagnostics_scroll)
        c.addWidget(body, 1)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.currentRowChanged.connect(lambda _: self.refresh_info())
        for table in (self.overview_table, self.project_table):
            table.itemSelectionChanged.connect(lambda t=table: self.project_selection_changed(t))

        # Expandable activity: doesn't obscure the workspace when idle.
        log_panel = QFrame()
        log_panel.setObjectName('logPanel')
        activity = QVBoxLayout(log_panel)
        activity.setContentsMargins(32, 7, 30, 6)
        activity.setSpacing(8)
        action_line = QHBoxLayout()
        action_line.setSpacing(12)
        self.activity_label = QLabel('●  Ожидание настройки')
        self.activity_label.setObjectName('activityLabel')
        action_line.addWidget(self.activity_label, 1)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        self.progress.setFixedWidth(105)
        action_line.addWidget(self.progress)
        self.elapsed_label = QLabel('')
        self.elapsed_label.setObjectName('activityLabel')
        action_line.addWidget(self.elapsed_label)
        self.stop_button = button('Остановить', self.request_cancel)
        self.stop_button.setObjectName('danger')
        self.stop_button.setEnabled(False)
        self.stop_button.setVisible(False)
        action_line.addWidget(self.stop_button)
        self.log_toggle = button('Показать журнал  ▾', self.toggle_log)
        self.log_toggle.setObjectName('ghost')
        action_line.addWidget(self.log_toggle)
        activity.addLayout(action_line)
        self.log_panel = QWidget()
        log_layout = QVBoxLayout(self.log_panel)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_toolbar = QHBoxLayout()
        log_toolbar.addWidget(QLabel('Журнал операций'), 1)
        log_toolbar.addWidget(button('Очистить', lambda: self.log.clear()))
        log_layout.addLayout(log_toolbar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(190)
        self.log.setPlaceholderText('Здесь появятся подробности проверки и синхронизации…')
        log_layout.addWidget(self.log)
        activity.addWidget(self.log_panel)
        self.log_panel.setVisible(False)
        c.addWidget(log_panel)
        self.statusBar().showMessage('Готово — данные не изменены')
        outer.addWidget(content, 1)
        self.nav.setCurrentRow(0)

    def toggle_log(self):
        visible = not self.log_panel.isVisible()
        self.log_panel.setVisible(visible)
        self.log_toggle.setText('Скрыть журнал  ▴' if visible else 'Показать журнал  ▾')

    def change_theme(self):
        try:
            self.theme_manager.set_mode(self.theme_combo.currentData())
        except OSError:
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(self.theme_combo.findData(self.theme_manager.mode))
            self.theme_combo.blockSignals(False)
            QMessageBox.warning(self, 'Оформление не сохранено',
                                'Проверьте доступ к папке настроек и свободное место. Прежняя тема сохранена.')

    def update_connection_badge(self, *_):
        label, _, _ = connection_state(bool(self.cfg), self.last_connection_ok)
        self.connection.setText(label)
        state = ('warning' if not self.cfg else 'success' if self.last_connection_ok is True
                 else 'danger' if self.last_connection_ok is False else 'neutral')
        self.connection.setProperty('state', state)
        self.connection.style().unpolish(self.connection)
        self.connection.style().polish(self.connection)
        checked = self.last_connection_check
        self.connection_checked.setText(
            'Последняя проверка в этом сеансе: ' + checked.toString('HH:mm:ss')
            if checked else 'Соединение ещё не проверялось в этом сеансе')

    def project_selection_changed(self, table):
        selected = table.selectedItems()
        name = table.item(table.currentRow(), 0).text() if selected and table.currentRow() >= 0 else None
        other = self.project_table if table is self.overview_table else self.overview_table
        other.blockSignals(True)
        if name:
            for row in range(other.rowCount()):
                if other.item(row, 0) and other.item(row, 0).text() == name:
                    other.selectRow(row)
                    break
        else:
            other.clearSelection()
            other.setCurrentCell(-1, -1)
        other.blockSignals(False)
        self.update_project_actions()

    def update_project_actions(self):
        name = self.current_name()
        initialized = next((view.initialized for view in self._scan_results if view.name == name), None)
        for control in (self.selected_sync_button, self.projects_primary_button):
            control.setText('Синхронизировать проект' if initialized else 'Первый перенос…')
            control.setEnabled(bool(name) and initialized is not None and not self.running())
        for control in (self.selected_plan_button, self.projects_plan_button):
            control.setEnabled(bool(name) and not self.running())
        self.selected_init_button.hide()
        self.diagnostic_project_combo.blockSignals(True)
        self.diagnostic_project_combo.setCurrentIndex(self.diagnostic_project_combo.findText(name) if name else 0)
        self.diagnostic_project_combo.blockSignals(False)
        self.diagnostic_project.setText('Выбран проект: ' + name if name else
                                       'Выберите проект в разделе «Обзор» или «Проекты».')

    def selected_primary_action(self):
        if self.running():
            return
        name = self.current_name()
        view = next((v for v in self._scan_results if v.name == name), None)
        if view is None:
            return
        if view.initialized:
            self.selected_action('run')
        else:
            self.initialize_project()

    def diagnostic_selection_changed(self, index):
        name = self.diagnostic_project_combo.itemData(index)
        for table in (self.overview_table, self.project_table):
            table.blockSignals(True)
            table.clearSelection()
            table.setCurrentCell(-1, -1)
            for row in range(table.rowCount()):
                if table.item(row, 0).text() == name:
                    table.selectRow(row)
                    break
            table.blockSignals(False)
        self.update_project_actions()

    def top_primary_action(self):
        self.welcome_primary_action() if home_state(self.cfg).page == 'welcome' else self.execute('run')

    def welcome_primary_action(self):
        if home_state(self.cfg).action == 'setup':
            self.wizard()
        else:
            self.add_project()

    def dashboard(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(17)
        v.addLayout(heading('Ваши проекты',
                            'Состояние папок — перед вами. Выберите проект или синхронизируйте всё сразу.'))
        self.metrics_widget = QWidget()
        metrics = QHBoxLayout(self.metrics_widget)
        metrics.setContentsMargins(0, 0, 0, 0)
        metrics.setSpacing(12)
        self.count_label = QLabel('0')
        self.ready_label = QLabel('0')
        self.conflict_label = QLabel('0')
        for title, metric in [('Всего проектов', self.count_label),
                              ('Локальная база в порядке', self.ready_label),
                              ('Возможные конфликты', self.conflict_label)]:
            box = QFrame()
            box.setObjectName('metricCard')
            layout = QVBoxLayout(box)
            layout.setContentsMargins(19, 15, 19, 15)
            layout.setSpacing(7)
            t = QLabel(title)
            t.setObjectName('metricLabel')
            metric.setObjectName('metricValue')
            layout.addWidget(t)
            layout.addWidget(metric)
            metrics.addWidget(box, 1)
        v.addWidget(self.metrics_widget)
        route = QFrame()
        route.setObjectName('storageRoute')
        route_layout = QVBoxLayout(route)
        route_layout.setContentsMargins(14, 9, 14, 9)
        self.storage_route = QLabel('Этот компьютер  ↔  SSD Keenetic')
        self.storage_route.setWordWrap(True)
        route_layout.addWidget(self.storage_route)
        self.connection_checked = QLabel('Соединение ещё не проверялось в этом сеансе')
        self.connection_checked.setObjectName('activityLabel')
        self.connection_checked.setWordWrap(True)
        route_layout.addWidget(self.connection_checked)
        v.addWidget(route)

        self.overview_switch = QStackedWidget()
        empty = QFrame()
        empty.setObjectName('emptyCard')
        empty_layout = QVBoxLayout(empty)
        empty_layout.setContentsMargins(44, 28, 44, 28)
        empty_layout.setSpacing(14)
        empty_layout.addStretch(1)
        marker = QLabel('01  /  НАЧАЛО РАБОТЫ')
        marker.setObjectName('onboardingMarker')
        marker.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(marker)
        headline = QLabel('Подключите хранилище и проекты')
        self.welcome_headline = headline
        headline.setObjectName('emptyTitle')
        headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(headline)
        desc = QLabel('DevMesh Sync хранит копии на Keenetic, а Codex, Claude и другие\n'
                      'инструменты продолжают работать с файлами на вашем компьютере.')
        self.welcome_description = desc
        desc.setObjectName('emptyDescription')
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setWordWrap(True)
        empty_layout.addWidget(desc)
        self.start_button = button('Настроить хранилище', self.welcome_primary_action, primary=True)
        self.start_button.setMinimumWidth(220)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.start_button)
        buttons.addStretch()
        empty_layout.addLayout(buttons)
        hint = QLabel('1. Настройте WebDAV    →    2. Добавьте проекты    →    3. Проверьте синхронизацию')
        self.welcome_hint = hint
        hint.setObjectName('emptyHint')
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(hint)
        empty_layout.addStretch(1)
        self.overview_switch.addWidget(empty)
        project_view = QWidget()
        project_layout = QVBoxLayout(project_view)
        project_layout.setContentsMargins(0, 0, 0, 0)
        project_layout.setSpacing(10)
        section = QHBoxLayout()
        section_title = QLabel('Ваши проекты')
        section_title.setObjectName('sectionTitle')
        section.addWidget(section_title, 1)
        section.addWidget(button('Добавить проект', self.add_project))
        project_layout.addLayout(section)
        self.overview_table = self.make_table()
        project_layout.addWidget(self.overview_table, 1)
        self.overview_actions_widget = QWidget()
        acts = QHBoxLayout(self.overview_actions_widget)
        acts.setContentsMargins(0, 4, 0, 0)
        acts.setSpacing(10)
        self.selected_sync_button = button('Первый перенос…', self.selected_primary_action, primary=True)
        self.selected_plan_button = button('Посмотреть план', lambda: self.selected_action('plan'))
        self.selected_init_button = button('Первый перенос…', self.initialize_project)
        for control in (self.selected_sync_button, self.selected_plan_button, self.selected_init_button):
            control.setEnabled(False)
            acts.addWidget(control)
        self.selected_init_button.hide()
        acts.addStretch()
        project_layout.addWidget(self.overview_actions_widget)
        self.overview_switch.addWidget(project_view)
        v.addWidget(self.overview_switch, 1)
        return w

    def make_table(self):
        table = QTableWidget(0, 4)
        table.setHorizontalHeaderLabels(['Проект', 'Папка на компьютере', 'Состояние', 'Конфликты'])
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(False)
        table.setShowGrid(False)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(66)
        table.horizontalHeader().setStretchLastSection(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(2, 230)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(3, 100)
        table.setMinimumHeight(240)
        return table

    def projects_page(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addLayout(heading('Проекты', 'У каждого проекта — собственный путь на данном компьютере и отдельная база bisync.'))
        self.project_table = self.make_table()
        v.addWidget(self.project_table)
        v.addLayout(layout_row(button('Добавить проект', self.add_project),
                               button('Отключить проект', self.remove_project),
                               button('Мастер настройки', self.wizard),
                               stretch_last=True))
        v.addLayout(layout_row(button('Найти проекты',
                               lambda: self.discover_projects(manual=True)), stretch_last=True))
        self.projects_primary_button = button('Первый перенос…', self.selected_primary_action, primary=True)
        self.projects_plan_button = button('Посмотреть план', lambda: self.selected_action('plan'))
        v.addLayout(layout_row(self.projects_primary_button, self.projects_plan_button, stretch_last=True))
        v.addWidget(QLabel('«Отключить проект» убирает его из настроек. Файлы на АРМ и SSD сохраняются.'))
        return w

    def conflicts_page(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addLayout(heading('Возможные конфликты', 'Список основан на локальных именах конфликтных файлов. Это не заменяет анализ журнала rclone.'))
        self.conflicts_text = QPlainTextEdit(); self.conflicts_text.setReadOnly(True)
        v.addWidget(self.conflicts_text)
        v.addLayout(layout_row(button('Обновить локальный список', self.refresh_info),
                               button('История rclone', lambda: self.execute('history')),
                               stretch_last=True))
        return w

    def history_page(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addLayout(heading('История версий', 'Просмотр локального архива и журналов. Автоматическое удаление прошлых версий не выполняется.'))
        label = QLabel('Команды истории не изменяют файлы на SSD. Для разрешения конфликта изучите лог и сохраните обе версии.')
        label.setWordWrap(True); v.addWidget(label)
        v.addLayout(layout_row(button('Показать локальную историю', lambda: self.execute('history')),
                               button('История на SSD (чтение)', lambda: self.execute('history-online')),
                               stretch_last=True))
        self.history_note = QPlainTextEdit(); self.history_note.setReadOnly(True)
        self.history_note.setPlainText('Результат команд появится в журнале операций внизу окна.\n\n'
                                       'Данные версий находятся в служебном каталоге утилиты и _Versions на SSD.')
        v.addWidget(self.history_note)
        return w

    def settings_page(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.setSpacing(16)
        v.addLayout(heading('Настройки', 'Подключение, расписание и параметры этого компьютера.'))
        connection, connection_layout = _section_card('Подключение и папки',
            'Адрес WebDAV, доступ к SSD и локальные папки настраиваются в одном окне. Пароль хранится только в rclone.')
        self.remote_label = QLabel('WebDAV: не настроен')
        self.remote_label.setWordWrap(True)
        connection_layout.addWidget(self.remote_label)
        self.connection_settings_button = button('Настроить подключение и папки', self.wizard)
        connection_layout.addLayout(layout_row(self.connection_settings_button, stretch_last=True))
        connection_layout.addWidget(button('Папки поиска проектов…', self.manage_discovery_roots))
        v.addWidget(connection)

        schedule, schedule_layout = _section_card('Синхронизация по расписанию',
            'Автоматическая синхронизация работает, пока DevMesh Sync открыт или находится в трее. '
            'После команды «Выйти» она останавливается. Сначала инициализируйте каждый проект.')
        interval = QHBoxLayout()
        interval.addWidget(QLabel('Повторять каждые:'))
        self.minutes = QSpinBox()
        self.minutes.setRange(5, 1440); self.minutes.setValue(self._auto_minutes)
        self.minutes.editingFinished.connect(self.save_auto_interval)
        self.minutes.setSuffix(' мин')
        self.minutes.setAccessibleName('Интервал автоматической синхронизации')
        interval.addWidget(self.minutes)
        interval.addStretch()
        schedule_layout.addLayout(interval)
        self.schedule_status = QLabel('Проверка прежнего системного расписания…')
        self.schedule_status.setWordWrap(True)
        schedule_layout.addWidget(self.schedule_status)
        self._schedule_state = None
        self.schedule_action_button = button('Включить расписание', self.schedule_action)
        schedule_layout.addLayout(layout_row(self.schedule_action_button, stretch_last=True))
        schedule_advanced, schedule_commands, self.schedule_advanced_panel, self.schedule_advanced_toggle = _expandable_section(
            'Прежнее системное расписание', 'Старое задание может запускать синхронизацию без приложения. '
            'Отключите его перед включением нового расписания. При неизвестном состоянии новый таймер не запускается.')
        self.schedule_disable_button = button('Отключить прежнее системное расписание', lambda: self.execute('schedule-remove'))
        schedule_commands.addWidget(self.schedule_disable_button)
        schedule_layout.addWidget(schedule_advanced)
        v.addWidget(schedule)

        startup, startup_layout = _section_card('Запуск и работа в фоне',
            'Крестик и сворачивание скрывают окно в трей. Для полного выхода используйте меню значка. '
            'Если трей недоступен, окно закрывается обычным способом.')
        self.autostart_checkbox = QCheckBox('Запускать при входе в систему')
        try:
            self.autostart_checkbox.setChecked(background.autostart_enabled())
        except (OSError, engine.SyncError) as exc:
            self._runtime_error = 'Не удалось определить состояние автозапуска: ' + str(exc)
        self.autostart_checkbox.toggled.connect(self.set_login_startup)
        startup_layout.addWidget(self.autostart_checkbox)
        v.addWidget(startup)

        performance, performance_layout = _section_card('Производительность',
            'Для USB 2.0 оставьте один проект за раз. Независимые проекты можно синхронизировать параллельно.')
        parallel_row = QHBoxLayout()
        self.parallel_label.setText('Проектов одновременно:')
        parallel_row.addWidget(self.parallel_label)
        parallel_row.addWidget(self.parallel)
        parallel_row.addStretch()
        performance_layout.addLayout(parallel_row)
        v.addWidget(performance)

        advanced, a, self.settings_advanced_panel, self.settings_advanced_toggle = _expandable_section(
            'Расширенные операции', 'Восстановление и миграция нужны только после изменения фильтров или по результатам диагностики.')
        warning = QLabel('После смены фильтров остановите расписание на всех АРМ и сделайте независимые резервные копии ОБЕИХ сторон.')
        warning.setWordWrap(True); a.addWidget(warning)
        a.addLayout(layout_row(button('План миграции', lambda: self.migration('filters-upgrade')),
                               button('Применить миграцию', lambda: self.migration('filters-upgrade', apply=True)), stretch_last=True))
        a.addLayout(layout_row(button('Проверить старый проект', lambda: self.migration('publish-legacy')),
                               button('Опубликовать старый проект', lambda: self.migration('publish-legacy', apply=True)), stretch_last=True))
        a.addLayout(layout_row(button('План восстановления базы', lambda: self.migration('rebaseline')),
                               button('Восстановить базу', lambda: self.migration('rebaseline', apply=True)), stretch_last=True))
        v.addWidget(advanced)
        v.addStretch()
        return w

    @Slot(int, object)
    def _schedule_received(self, generation, state):
        if generation == self._scan_generation:
            self.update_schedule_state(state)

    def update_schedule_state(self, state):
        self._schedule_state = state
        if state is not False:
            self._auto_timer.stop()
            self.schedule_status.setText('Обнаружено прежнее системное расписание: отключите его ниже.' if state is True else
                                         'Состояние системного расписания неизвестно. Автосинхронизация приостановлена, чтобы избежать двух расписаний.')
        else:
            self.schedule_status.setText('Расписание включено, пока приложение запущено.' if self._auto_enabled else 'Расписание выключено.')
            if self._auto_enabled and not self._auto_timer.isActive() and not self._quit_requested:
                self._auto_timer.start()
        self.schedule_action_button.setText('Выключить расписание' if self._auto_enabled else 'Включить расписание')
        self.schedule_action_button.setEnabled(not self.running() and (self._auto_enabled or state is False))

    def schedule_action(self):
        self.set_auto_sync(not self._auto_enabled)

    def set_auto_sync(self, enabled):
        if enabled:
            if self._schedule_state is not False:
                QMessageBox.warning(self, 'Расписание не включено', 'Сначала отключите прежнее системное расписание и дождитесь проверки его состояния.')
                return
            if not self.cfg or not self.cfg['projects']:
                QMessageBox.information(self, 'Нет проектов', 'Добавьте и инициализируйте проекты перед включением расписания.')
                return
            for project in self.cfg['projects']:
                local, remote, state = engine.project_state(self.cfg, project, read_only=True)
                if engine.local_baseline_status(local, remote, state) != 'Локальная база корректна; WebDAV не проверен':
                    QMessageBox.warning(self, 'Расписание не включено', 'Сначала инициализируйте и проверьте проект: ' + project['name'])
                    return
        try:
            background.save_preferences(self._runtime_path, enabled=enabled, minutes=self.minutes.value())
        except (OSError, engine.SyncError) as exc:
            QMessageBox.warning(self, 'Настройки не сохранены', str(exc)); return
        self._auto_enabled = enabled
        self._auto_timer.stop()
        self._auto_timer.setInterval(self.minutes.value() * 60 * 1000)
        self.update_schedule_state(self._schedule_state)

    def save_auto_interval(self):
        try:
            background.save_preferences(self._runtime_path, enabled=self._auto_enabled, minutes=self.minutes.value())
        except (OSError, engine.SyncError) as exc:
            self.minutes.setValue(self._auto_timer.interval() // 60000)
            QMessageBox.warning(self, 'Интервал не сохранён', str(exc)); return
        self._auto_timer.setInterval(self.minutes.value() * 60000)

    def _background_tick(self):
        if (not self._auto_enabled or self._quit_requested or self._schedule_state is not False
                or self.running() or QApplication.activeModalWidget() is not None
                or not self.cfg or not self.cfg['projects']):
            return
        self.execute('run')

    def set_login_startup(self, enabled):
        try:
            background.set_autostart(enabled)
        except (OSError, engine.SyncError) as exc:
            self.autostart_checkbox.blockSignals(True)
            self.autostart_checkbox.setChecked(not enabled)
            self.autostart_checkbox.blockSignals(False)
            QMessageBox.warning(self, 'Автозапуск не изменён', str(exc))

    def diagnostics_page(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.setSpacing(16)
        v.addLayout(heading('Диагностика', 'Начните с основных проверок. Итог и подробности появятся здесь.'))
        basic, basic_layout = _section_card('Основные проверки',
            'Сначала проверьте компьютер, затем соединение с хранилищем. Эти проверки не синхронизируют файлы.')
        self.local_diagnostic_button = button('Проверить этот компьютер', lambda: self.execute('doctor'))
        self.online_diagnostic_button = button('Проверить WebDAV и доступ', lambda: self.execute('doctor-online'))
        basic_layout.addLayout(layout_row(self.local_diagnostic_button, self.online_diagnostic_button, stretch_last=True))
        v.addWidget(basic)

        project, project_layout = _section_card('Выбранный проект',
            'Проверка состояния выбранной папки и её базы синхронизации. Выбор общий с разделами «Обзор» и «Проекты».')
        self.diagnostic_project = QLabel('Выберите проект в разделе «Обзор» или «Проекты».')
        self.diagnostic_project.setWordWrap(True)
        project_layout.addWidget(self.diagnostic_project)
        self.diagnostic_project_combo = QComboBox()
        self.diagnostic_project_combo.setAccessibleName('Проект для диагностики')
        self.diagnostic_project_combo.addItem('Выберите проект', None)
        self.diagnostic_project_combo.currentIndexChanged.connect(self.diagnostic_selection_changed)
        project_layout.addWidget(self.diagnostic_project_combo)
        project_layout.addLayout(layout_row(button('Проверить проект', lambda: self.selected_action('check')), stretch_last=True))
        v.addWidget(project)
        self.diagnostic_summary = QLabel('Проверки в этом сеансе ещё не запускались.')
        self.diagnostic_summary.setWordWrap(True)
        v.addWidget(self.diagnostic_summary)
        self.diagnostic_results = QPlainTextEdit()
        self.diagnostic_results.setReadOnly(True)
        self.diagnostic_results.setPlaceholderText('Здесь появятся результаты последней проверки.')
        self.diagnostic_results.setMinimumHeight(100)
        v.addWidget(self.diagnostic_results, 1)

        advanced, a, self.diagnostics_advanced_panel, self.diagnostics_advanced_toggle = _expandable_section(
            'Дополнительные проверки', 'Тесты блокировки и пробный запуск, подробный статус и самопроверка движка.')
        notice = QLabel('Тест блокировки и пробный запуск создают и удаляют временные файлы на SSD; '
                        'каждое действие требует подтверждения. Пользовательские файлы при этих тестах не синхронизируются.')
        notice.setWordWrap(True); a.addWidget(notice)
        a.addLayout(layout_row(button('Проверить блокировку SSD', self.test_lock),
                               button('Пробный запуск без копирования', self.preview_with_notice), stretch_last=True))
        a.addLayout(layout_row(button('Показать подробный статус', lambda: self.execute('status')),
                               button('Проверить движок приложения', lambda: self.execute('selftest')), stretch_last=True))
        v.addWidget(advanced)
        v.addStretch()
        return w

    def refresh(self):
        try:
            cfg, digest = read_settings()
        except UIError as exc:
            self.cfg, self.digest = None, None
            self.statusBar().showMessage(str(exc))
            self.log_message(f'ОШИБКА: {exc}')
            self.refresh_info()
            return
        self.cfg, self.digest = cfg, digest
        self.refresh_info()

    def refresh_info(self):
        """Schedule filesystem scan; do not block Qt event loop."""
        if not hasattr(self, 'overview_table'):
            return
        self.remote_label.setText('SSD: ' + (self.cfg['remote_root'] if self.cfg else 'не настроен'))
        self.storage_route.setText('Этот компьютер  ↔  ' + (self.cfg['remote_root'] + ' · SSD Keenetic'
                                                          if self.cfg else 'Подключите SSD Keenetic'))
        state = home_state(self.cfg)
        self.overview_switch.setCurrentIndex(0 if state.page == 'welcome' else 1)
        self.metrics_widget.setVisible(state.page == 'projects')
        self.sync_all_button.setText(state.primary)
        self.sync_all_button.setEnabled(not self.running())
        self.parallel.setEnabled(state.page == 'projects' and not self.running())
        self.parallel.setVisible(state.page == 'projects')
        self.parallel_label.setVisible(state.page == 'projects')
        if state.page == 'welcome':
            self.welcome_headline.setText(state.empty_title)
            self.welcome_description.setText(state.empty_description)
            self.welcome_hint.setText(state.hint)
            self.start_button.setText('Настроить хранилище' if state.action == 'setup' else 'Выбрать папку проекта')
        self.update_connection_badge()
        self.update_project_actions()
        if self.activity_label.text() in ('●  Ожидание настройки', '●  Ожидание действия'):
            self.activity_label.setText('●  Ожидание действия' if self.cfg else '●  Ожидание настройки')
        self._scan_generation += 1
        if self._scan_thread is not None:
            self._scan_pending = True
            return
        self._launch_scan()

    def _launch_scan(self):
        generation = self._scan_generation
        self._scan_pending = False
        self._scan_thread = QThread(self)
        self._scan_worker = ProjectScanWorker(self.cfg, generation)
        self._scan_worker.moveToThread(self._scan_thread)
        self._scan_thread.started.connect(self._scan_worker.run)
        self._scan_worker.schedule_finished.connect(self._schedule_received)
        self._scan_worker.finished.connect(self._scan_received)
        self._scan_worker.finished.connect(self._scan_thread.quit)
        self._scan_thread.finished.connect(self._scan_worker.deleteLater)
        self._scan_thread.finished.connect(self._scan_complete)
        self._scan_thread.finished.connect(self._scan_thread.deleteLater)
        self._scan_thread.start()

    @Slot(int, object, object)
    def _scan_received(self, generation, views, conflict_map):
        if generation != self._scan_generation:
            return
        if '__error__' in conflict_map:
            self.log_message('Ошибка сканирования: ' + '; '.join(conflict_map['__error__']))
        self._scan_results = views
        self._scan_conflicts = conflict_map
        self.count_label.setText(str(len(views)))
        self.ready_label.setText(str(sum(x.status.startswith('Локальная база корректна') for x in views)))
        self.conflict_label.setText(str(sum(x.conflict_count for x in views)))
        for table in (self.overview_table, self.project_table):
            table.blockSignals(True)
            old = (table.item(table.currentRow(), 0).text()
                   if table.selectedItems() and table.currentRow() >= 0 and table.item(table.currentRow(), 0) else None)
            table.setRowCount(len(views))
            for i, item in enumerate(views):
                for j, value in enumerate((item.name, item.local, item.status, str(item.conflict_count))):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip(value)
                    if j == 0:
                        font = cell.font(); font.setBold(True); cell.setFont(font)
                    table.setItem(i, j, cell)
                if old == item.name:
                    table.selectRow(i)
            table.resizeColumnToContents(0)
            table.blockSignals(False)
        self.diagnostic_project_combo.blockSignals(True)
        self.diagnostic_project_combo.clear()
        self.diagnostic_project_combo.addItem('Выберите проект', None)
        for item in views:
            self.diagnostic_project_combo.addItem(item.name, item.name)
        self.diagnostic_project_combo.blockSignals(False)
        self.update_project_actions()
        conflict_items = []
        for name, matches in conflict_map.items():
            if matches and name != '__error__':
                conflict_items.append(name + ':\n' + '\n'.join('  • ' + x for x in matches))
        self.conflicts_text.setPlainText('\n\n'.join(conflict_items) if conflict_items else
                                         'Потенциальных локальных конфликтов не найдено.')

    @Slot()
    def _scan_complete(self):
        # finished() can precede native thread-local cleanup. Keep both wrappers
        # alive until that cleanup completes, before allowing window shutdown.
        self._scan_thread.wait()
        self._scan_thread = None
        self._scan_worker = None
        if self._closing_requested:
            QTimer.singleShot(0, self.close)
        elif self._scan_pending:
            self._launch_scan()

    def preview_with_notice(self):
        if QMessageBox.warning(self, 'Временная запись на SSD',
                               'Dry-run НЕ копирует пользовательские файлы, но создаёт и удаляет служебные WebDAV-файлы. Продолжить?',
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.execute('preview')

    def _update_elapsed(self):
        if self._elapsed.isValid() and self.running():
            self.elapsed_label.setText(f'Выполняется: {self._elapsed.elapsed() // 1000} с. Точный процент передачи неизвестен.')

    def request_cancel(self):
        if not self.running() or self.cancel_file is None:
            return
        if QMessageBox.warning(self, 'Остановить синхронизацию',
                               'Остановка произойдёт после отмены текущей внешней команды. '
                               'После отмены проверьте состояние bisync перед следующим запуском. Продолжить?',
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.cancel_file.parent.mkdir(parents=True, exist_ok=True)
            self.cancel_file.write_text('cancel', encoding='ascii')
        except OSError as exc:
            QMessageBox.warning(self, 'Отмена не выполнена', str(exc))
            return
        self.stop_button.setEnabled(False)
        self.log_message('Запрошена безопасная остановка операции; ожидаем завершения внешнего процесса.')

    def current_name(self):
        table = self.project_table if self.nav.currentRow() == 1 else self.overview_table
        if not table.selectedItems():
            return None
        row = table.currentRow()
        if row < 0:
            return None
        cell = table.item(row, 0)
        return cell.text() if cell else None

    def selected_action(self, action):
        name = self.current_name()
        if not name:
            QMessageBox.information(self, 'Выбор проекта', 'Сначала выделите нужный проект в таблице.')
            return
        self.execute(action, project=name)

    def wizard(self):
        if self.running(): return
        dialog = SetupDialog(self.cfg, self, digest=self.digest)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.cfg, self.digest = dialog.result_cfg, dialog.result_digest
        self.last_connection_ok = True
        self.last_connection_check = QDateTime.currentDateTime()
        self.log_message('Подключение проверено, настройки сохранены. Синхронизация не запускалась.')
        self.refresh()
        if dialog.requested_transfer:
            self.initialize_project(project_name=dialog.requested_transfer)

    def save_and_reload(self, cfg):
        try:
            _, self.digest = save_settings(cfg, self.digest)
        except (UIError, engine.SyncError, OSError) as exc:
            QMessageBox.critical(self, 'Настройки не сохранены', str(exc)); return False
        self.last_connection_ok = None  # changed target/credentials require new online verification
        self.last_connection_check = None
        self.log_message('Настройки сохранены. Проверьте WebDAV и инициализируйте новые проекты.')
        self.refresh()
        QTimer.singleShot(1500, self.discover_projects)
        return True

    def manage_discovery_roots(self):
        try:
            roots = engine.load_discovery_roots()
        except engine.SyncError as exc:
            if QMessageBox.question(self, 'Папки поиска',
                    str(exc) + '\nСбросить список папок поиска?') == QMessageBox.StandardButton.Yes:
                try:
                    engine.save_discovery_roots([])
                except (engine.SyncError, OSError) as error:
                    QMessageBox.warning(self, 'Папки поиска не сохранены', str(error))
            return
        try:
            actions = ['Добавить папку…', 'Удалить папку из списка…'] if roots else ['Добавить папку…']
            choice, ok = QInputDialog.getItem(self, 'Папки поиска проектов',
                '\n'.join(map(str, roots)) or 'Сохранённых папок пока нет.', actions, editable=False)
            if not ok:
                return
            if choice == actions[0]:
                selected = QFileDialog.getExistingDirectory(self, 'Где искать проекты?', str(Path.home()))
                if not selected:
                    return
                roots.append(Path(selected))
            else:
                selected, ok = QInputDialog.getItem(self, 'Удалить папку из поиска',
                    'Выберите папку. Её файлы останутся на месте.', list(map(str, roots)), editable=False)
                if not ok:
                    return
                roots.remove(Path(selected))
            engine.save_discovery_roots(roots)
        except (engine.SyncError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, 'Папки поиска не сохранены', str(exc))

    def discover_projects(self, manual=False):
        """Nonblocking read-only search, never imports a project silently."""
        if not self.cfg or self.running() or self.discovery_proc is not None:
            return
        proc = QProcess(self)
        self.discovery_proc = proc
        self._discovery_digest = self.digest
        binary, argv = engine_process_command('discover-projects', '--json')
        proc.setProgram(binary)
        proc.setArguments(argv)
        proc.setWorkingDirectory(str(BASE))
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONIOENCODING', 'utf-8')
        proc.setProcessEnvironment(env)
        proc.finished.connect(lambda exit_code, status: self._discovery_finished(proc, exit_code, status, manual))
        proc.errorOccurred.connect(lambda error: self._discovery_start_error(proc, error))
        proc.start()
        # This operation only reads; terminate an excessively slow scan safely.
        QTimer.singleShot(90000, lambda: self._discovery_timeout(proc))

    def _discovery_timeout(self, proc):
        if self.discovery_proc is proc and proc.state() != QProcess.ProcessState.NotRunning:
            self.log_message('Поиск проектов превысил 90 секунд; операция остановлена')
            proc.kill()

    def _discovery_start_error(self, proc, error):
        if error == QProcess.ProcessError.FailedToStart and self.discovery_proc is proc:
            self.log_message('Поиск проектов: не удалось запустить процесс')
            self.discovery_proc = None
            proc.deleteLater()

    def _discovery_finished(self, proc, code, status, manual):
        if self.discovery_proc is not proc:
            return
        self.discovery_proc = None
        if self._closing_requested:
            proc.deleteLater()
            return
        raw = bytes(proc.readAllStandardOutput()).decode('utf-8', 'replace')
        error_text = bytes(proc.readAllStandardError()).decode('utf-8', 'replace')
        proc.deleteLater()
        if self._discovery_digest != self.digest:
            self.log_message('Список найденных проектов устарел после изменения настроек; поиск будет повторён')
            return
        if code != 0 or status != QProcess.ExitStatus.NormalExit:
            self.log_message('Поиск проектов не завершён: ' + error_text[:350])
            return
        if error_text.strip():
            self.log_message(error_text.strip()[:350])
        try:
            data = json.loads(raw)
            remote = data['remote_projects']
            local = data['local_projects']
            if not isinstance(remote, list) or not isinstance(local, list):
                raise ValueError('неверная структура ответа')
        except (ValueError, KeyError, TypeError) as exc:
            self.log_message('Некорректный ответ поиска: ' + str(exc))
            return
        if data.get('remote_error'):
            self.log_message('Удалённый поиск: ' + str(data['remote_error']))
        if not self.isVisible() or QApplication.activeModalWidget() is not None:
            if (remote or local) and not self._discovery_deferred:
                self.log_message('Найдены проекты. Предложения будут показаны после открытия окна.')
                if self.tray:
                    self.tray.showMessage('DevMesh Sync', 'Найдены проекты. Откройте окно для просмотра.', QSystemTrayIcon.MessageIcon.Information)
            self._discovery_deferred = bool(remote or local)
            return
        if manual:
            self._discovery_prompted.clear()
        configured_names = {p['name'].casefold() for p in (self.cfg or {}).get('projects', [])}
        configured_paths = {str(engine.safe_local(p['local'])).casefold()
                            for p in (self.cfg or {}).get('projects', [])}
        remote_new = [name for name in remote if isinstance(name, str)
                      and engine.SLUG.fullmatch(name) and name.casefold() not in configured_names
                      and ('remote', name.casefold()) not in self._discovery_prompted]
        local_new = [path for path in local if isinstance(path, str)
                     and str(engine.safe_local(path)).casefold() not in configured_paths
                     and ('local', path.casefold()) not in self._discovery_prompted]
        if remote_new:
            name = remote_new[0]
            self._discovery_prompted.add(('remote', name.casefold()))
            self._offer_remote_project(name, remote)
        elif local_new:
            path = local_new[0]
            self._discovery_prompted.add(('local', path.casefold()))
            self._offer_local_project(path)
        elif manual:
            QMessageBox.information(self, 'Поиск проектов', 'Новых подтверждённых проектов не найдено.\n'
                                    'Если SSD недоступен, проверьте журнал операций.')

    def _offer_remote_project(self, name, discovered):
        answer = QMessageBox.question(self, 'Новый проект на SSD',
            f'На Keenetic обнаружен проект «{name}» с проверенным манифестом.\n'
            'Добавить его на этот АРМ? Скачивание автоматически НЕ начнётся.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        suggested = str(Path.home() / 'Codex-Projects' / name)
        dest, ok = QInputDialog.getText(self, 'Папка на этом АРМ',
                                        'Новая или пустая локальная папка:', text=suggested)
        if not ok:
            return
        try:
            cfg = attach_discovered_project(self.cfg, name, dest.strip(), discovered)
            _, self.digest = save_settings(cfg, self.digest)
        except (UIError, engine.SyncError, OSError) as exc:
            QMessageBox.warning(self, 'Подключение отклонено', str(exc)); return
        self.log_message(f'Проект {name} добавлен в настройки (файлы ещё не загружены)')
        self.refresh()
        if QMessageBox.question(self, 'Инициализация с SSD',
                f'Проект «{name}» добавлен. Для скачивания требуется отдельная резервная копия\n'
                'и первый запуск с источником remote. Перейти к подтверждению?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        token, ok = QInputDialog.getText(self, 'Подтверждение копирования',
            'Вы проверили пустой каталог назначения и имеете независимую копию проекта?\n'
            'Для запуска скачивания с SSD введите BACKUP:')
        if ok and token.strip() == 'BACKUP':
            self.execute('init-apply', project=name, source='remote', acknowledged=True)

    def _offer_local_project(self, path):
        if QMessageBox.question(self, 'Новый локальный проект',
                f'Обнаружен проект:\n{path}\n\nДобавить в синхронизацию? Данные пока не отправляются.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        dialog = AddProjectDialog(self, candidate=path)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                name = dialog.name.text().strip()
                cfg = add_project(self.cfg, name, dialog.local.text())
                if not self.save_and_reload(cfg):
                    return
            except (UIError, engine.SyncError) as exc:
                QMessageBox.warning(self, 'Проект не добавлен', str(exc))
                return
            if QMessageBox.question(self, 'Отправить новый проект на SSD',
                    f'Проект «{name}» зарегистрирован. Перед первой загрузкой на SSD\n'
                    'необходимо убедиться, что удалённый каталог пуст, и создать независимую копию.\n'
                    'Перейти к подтверждению?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            token, ok = QInputDialog.getText(self, 'Подтверждение первой синхронизации',
                'Убедитесь, что исходники на этом АРМ — правильные и сохранена отдельная копия.\n'
                'Введите BACKUP для запуска с источником local:')
            if ok and token.strip() == 'BACKUP':
                self.execute('init-apply', project=name, source='local', acknowledged=True)

    def add_project(self):
        if not self.cfg or self.running():
            return self.wizard() if not self.cfg else None
        dialog = AddProjectDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                cfg = add_project(self.cfg, dialog.name.text(), dialog.local.text())
            except UIError as exc:
                QMessageBox.warning(self, 'Путь не добавлен', str(exc)); return
            self.save_and_reload(cfg)

    def remove_project(self):
        if not self.cfg or self.running(): return
        name = self.current_name()
        if not name:
            QMessageBox.information(self, 'Проект', 'Выберите проект в таблице.'); return
        if QMessageBox.warning(self, 'Отключить проект',
                               f'Убрать «{name}» из настроек этого АРМ? Файлы на ПК и SSD не удаляются.',
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            cfg = remove_project(self.cfg, name)
        except UIError as exc:
            QMessageBox.warning(self, 'Не удалось', str(exc)); return
        self.save_and_reload(cfg)

    def initialize_project(self, project_name=None):
        name = project_name if isinstance(project_name, str) else self.current_name()
        if not name:
            QMessageBox.information(self, 'Выбор проекта', 'Выберите проект в таблице.'); return
        project = next((p for p in self.cfg['projects'] if p['name'] == name), None)
        if project is None:
            QMessageBox.warning(self, 'Проект не найден', 'Обновите список проектов перед первым переносом.')
            return
        directions = ['С АРМ на SSD — первая загрузка', 'С SSD на АРМ — первое скачивание']
        direction, ok = QInputDialog.getItem(self, 'Первый перенос проекта',
            'Откуда взять исходные файлы? После первого переноса синхронизация работает в обе стороны.',
            directions, 1 if project.get('initial_source') == 'remote' else 0, False)
        if not ok: return
        if direction not in directions:
            return
        source = 'local' if direction == directions[0] else 'remote'
        local, remote = project['local'], engine.project_remote(self.cfg, project)
        origin, destination = (local, remote) if source == 'local' else (remote, local)
        answer, ok = QInputDialog.getText(self, 'Подтверждение бэкапа',
           f'Проект: {name}\nИсточник: {origin}\nНазначение: {destination}\n\n'
           'Папка назначения должна быть пустой. Отсутствующая папка на АРМ будет создана автоматически. '
           'Риск потери данных при неверном выборе источника.\nОстановите расписание на других АРМ, сделайте независимые бэкапы обеих сторон.\nВведите BACKUP для запуска:')
        if not ok or answer.strip() != 'BACKUP': return
        self.execute('init-apply', project=name, source=source, acknowledged=True)

    def migration(self, action, apply=False):
        name = self.current_name()
        if not name:
            names = [p['name'] for p in (self.cfg or {}).get('projects', [])]
            name, ok = QInputDialog.getItem(self, 'Выбор проекта', 'Проект:', names, 0, False) if names else ('', False)
            if not ok: return
        source = None
        if action == 'rebaseline':
            source, ok = QInputDialog.getItem(self, 'Приоритет данных', 'Источник:', ['remote', 'local'], 0, False)
            if not ok: return
        if apply:
            token, ok = QInputDialog.getText(self, 'Опасная операция — подтверждение',
                 'Вы ознакомились с планом, остановили расписание на ВСЕХ АРМ и сделали независимые копии ОБЕИХ сторон?\nВведите BACKUP для продолжения:')
            if not ok or token.strip() != 'BACKUP': return
        else:
            if QMessageBox.warning(self, 'Миграция — предварительная проверка',
                                   'Будет выполнен только просмотр плана. Продолжить?',
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.execute(action, project=name, source=source, apply=apply, acknowledged=apply)

    def test_lock(self):
        name = self.current_name()
        if not name:
            names = [p['name'] for p in (self.cfg or {}).get('projects', [])]
            name, ok = QInputDialog.getItem(self, 'Проект для проверки', 'Выберите проект:', names, 0, False) if names else ('', False)
            if not ok: return
        if QMessageBox.warning(self, 'Временная запись WebDAV',
                               'На SSD будет создан и удалён тестовый файл блокировки. Продолжить?',
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.execute('lock-test', project=name, acknowledged=True)

    def rclone_help(self):
        self.wizard()

    def execute(self, action, project='all', jobs=None, source=None, acknowledged=False, apply=False):
        if self.running():
            QMessageBox.information(self, 'Занято', 'Сначала завершите текущую операцию.')
            return
        if not self.cfg and action not in ('selftest',):
            QMessageBox.information(self, 'Настройка', 'Сначала создайте конфигурацию проектов.'); return
        if action == 'schedule-install':
            if QMessageBox.question(self, 'Автозапуск',
                    'Включить автоматическую синхронизацию? Убедитесь, что все проекты инициализированы и испытаны.',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        if jobs is None:
            jobs = self.parallel.value() if project == 'all' and action in ('run', 'preview') else 1
        try:
            args = command_args(action, project=project, jobs=jobs, source=source,
                                minutes=self.minutes.value(), apply=apply, acknowledged=acknowledged)
        except UIError as exc:
            QMessageBox.warning(self, 'Недопустимая операция', str(exc)); return
        self.log_message('▶ ' + ' '.join([args[0], *args[1:]]))
        self.last_action = action
        if action in ('doctor', 'doctor-online', 'check', 'status', 'selftest', 'lock-test', 'preview'):
            self.diagnostic_results.clear()
            self.diagnostic_summary.setText('Проверка выполняется: ' + action + (' · ' + project if project != 'all' else ''))
        self.stdout_decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.stderr_decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.proc = QProcess(self)
        binary, argv = engine_process_command(*args)
        self.proc.setProgram(binary)
        self.proc.setArguments(argv)
        self.proc.setWorkingDirectory(str(BASE))
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONIOENCODING', 'utf-8')
        self.cancel_file = engine.APP_DIR / ('gui-cancel-' + uuid.uuid4().hex + '.flag')
        env.insert('CODEX_SYNC_CANCEL_FILE', str(self.cancel_file))
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(lambda: self.pipe_output(False))
        self.proc.readyReadStandardError.connect(lambda: self.pipe_output(True))
        self.proc.errorOccurred.connect(self.process_error)
        self.proc.finished.connect(self.process_finished)
        self.progress.setRange(0, 0); self.progress.setVisible(True)
        self.stop_button.setVisible(True)
        self.activity_label.setText('●  Выполняется: ' + action)
        self.stop_button.setEnabled(True)
        self._elapsed.start()
        self._elapsed_timer.start(1000)
        self.sync_all_button.setEnabled(False)
        for control in (self.selected_sync_button, self.selected_plan_button, self.selected_init_button,
                        self.projects_primary_button, self.projects_plan_button, self.schedule_action_button):
            control.setEnabled(False)
        self.statusBar().showMessage('Выполняется: ' + action + ' — не отключайте SSD')
        self.proc.start()

    def process_error(self, error):
        self.log_message('Ошибка процесса: ' + str(error))
        if error == QProcess.ProcessError.FailedToStart:
            if self.last_action in ('doctor', 'doctor-online', 'check', 'status', 'selftest', 'lock-test', 'preview'):
                self.diagnostic_summary.setText('Не удалось запустить проверку. Подробности ниже.')
            self.progress.setVisible(False)
            self.stop_button.setVisible(False)
            self.activity_label.setText('●  Ошибка запуска')
            self.stop_button.setEnabled(False)
            self._elapsed_timer.stop()
            self._clear_cancel_flag()
            self.statusBar().showMessage('Не удалось запустить Python-процесс')
            if self.proc:
                self.proc.deleteLater()
                self.proc = None
            self.refresh_info()

    def pipe_output(self, error=False):
        if not self.proc: return
        bytes_out = bytes(self.proc.readAllStandardError() if error else self.proc.readAllStandardOutput())
        if bytes_out:
            decoder = self.stderr_decoder if error else self.stdout_decoder
            self.log_message(decoder.decode(bytes_out).rstrip('\n'))

    def process_finished(self, exit_code, status):
        self.pipe_output(False); self.pipe_output(True)
        self.log_message(self.stdout_decoder.decode(b'', final=True))
        self.log_message(self.stderr_decoder.decode(b'', final=True))
        ok = exit_code == 0 and status == QProcess.ExitStatus.NormalExit
        self.log_message(('✓ Завершено' if ok else '✕ Ошибка') + f': код {exit_code}')
        if self.last_action in ('doctor', 'doctor-online', 'check', 'status', 'selftest', 'lock-test', 'preview'):
            self.diagnostic_summary.setText(('Проверка завершена успешно' if ok else 'Проверка завершилась ошибкой')
                                            + f': {self.last_action}. Подробности ниже.')
        self.statusBar().showMessage('Операция завершена' if ok else 'Операция завершилась ошибкой — изучите журнал')
        self.progress.setVisible(False)
        self.stop_button.setVisible(False)
        self.activity_label.setText('●  Успешно завершено' if ok else '●  Ошибка — откройте журнал')
        self.stop_button.setEnabled(False)
        self._elapsed_timer.stop()
        self.elapsed_label.setText('')
        self._clear_cancel_flag()
        if self.last_action == 'doctor-online':
            self.last_connection_ok = ok
            self.last_connection_check = QDateTime.currentDateTime()
        if self.proc:
            self.proc.deleteLater()
            self.proc = None
        self.refresh()
        if not ok:
            if self.isVisible():
                QMessageBox.warning(self, 'Операция не завершилась', 'Посмотрите подробности в журнале. Состояние проекта требует проверки перед повтором.')
            elif self.tray:
                self.tray.showMessage('DevMesh Sync', 'Синхронизация завершилась ошибкой. Откройте приложение и проверьте журнал.', QSystemTrayIcon.MessageIcon.Warning)

    def _clear_cancel_flag(self):
        if self.cancel_file:
            try:
                self.cancel_file.unlink(missing_ok=True)
            except OSError:
                pass
            self.cancel_file = None

    def log_message(self, text):
        if text and hasattr(self, 'diagnostic_results') and self.last_action in (
                'doctor', 'doctor-online', 'check', 'status', 'selftest', 'lock-test', 'preview'):
            self.diagnostic_results.appendPlainText(text)
        if hasattr(self, 'log') and text:
            if 'ОШИБКА' in text or 'Ошибка:' in text:
                self.activity_label.setText('●  Есть ошибка — откройте журнал')
            self.log.appendPlainText(text)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def running(self):
        return self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning

    def enable_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        if self.tray:
            return True
        self.tray = QSystemTrayIcon(application_icon(), self)
        self.tray.setToolTip('DevMesh Sync — синхронизация проектов')
        self.tray_menu = QMenu(self)
        self.tray_menu.addAction('Открыть DevMesh Sync', self.restore_window)
        self.tray_sync_action = self.tray_menu.addAction('Синхронизировать всё', self.tray_sync)
        self.tray_menu.addAction('Настройки', self.tray_settings)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction('Выйти', self.request_quit)
        self.tray_menu.aboutToShow.connect(lambda: self.tray_sync_action.setEnabled(not self.running()))
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.tray_activated)
        self.tray.messageClicked.connect(self.restore_window)
        self.tray.show()
        QApplication.instance().setQuitOnLastWindowClosed(False)
        self._tray_watch = QTimer(self)
        self._tray_watch.timeout.connect(self.check_tray_available)
        self._tray_watch.start(5000)
        return True

    def check_tray_available(self):
        if self.tray and not QSystemTrayIcon.isSystemTrayAvailable() and not self.isVisible():
            self.restore_window()

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore_window()

    def restore_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._discovery_deferred:
            self._discovery_deferred = False
            QTimer.singleShot(0, self.discover_projects)

    def tray_settings(self):
        self.restore_window()
        self.nav.setCurrentRow(4)

    def tray_sync(self):
        if not self.cfg or self.running():
            self.restore_window()
            if not self.cfg:
                self.wizard()
            return
        self.execute('run')

    def request_quit(self):
        if self.running() or QApplication.activeModalWidget() is not None:
            self.restore_window()
            QMessageBox.warning(self, 'Выход пока невозможен', 'Завершите синхронизацию или закройте мастер настройки перед выходом.')
            return
        self._quit_requested = True
        self._auto_timer.stop()
        self.close()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.Type.WindowStateChange and self.isMinimized()
                and getattr(self, 'tray', None) and QSystemTrayIcon.isSystemTrayAvailable()):
            QTimer.singleShot(0, self.hide)

    def closeEvent(self, event):
        if self.tray and not self._quit_requested and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
            event.ignore()
            return
        if self.discovery_proc is not None:
            self.discovery_proc.kill()  # Read-only lookup; no WebDAV lock to release.
        if self._scan_thread is not None:
            self._closing_requested = True
            self.statusBar().showMessage('Завершение после фонового сканирования файлов...')
            event.ignore()
            return
        if self.running():
            QMessageBox.warning(self, 'Синхронизация выполняется',
                                'Завершение приложения во время bisync может нарушить состояние. Дождитесь завершения задания.')
            event.ignore()
        else:
            self._auto_timer.stop()
            event.accept()
            if self.tray:
                self.tray.hide()
                QTimer.singleShot(0, QApplication.instance().quit)


def main():
    prepare_process_identity()
    app = QApplication(sys.argv)
    configure_application(app)
    translator = QTranslator(app)
    translator.load('qtbase_ru', QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    app.installTranslator(translator)
    app.setStyle('Fusion')
    window = MainWindow()
    tray_available = window.enable_tray()
    if '--background' not in sys.argv or not tray_available:
        window.show()
    if '--setup-webdav' in sys.argv:
        QTimer.singleShot(0, window.wizard)
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
