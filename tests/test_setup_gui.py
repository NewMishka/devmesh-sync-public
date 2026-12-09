"""Actual Qt setup interactions; all credentials and files are synthetic."""
import importlib.util
import gc
import os
from pathlib import Path
import tempfile
import time
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HAS_QT = importlib.util.find_spec('PySide6') is not None


@unittest.skipUnless(HAS_QT, 'PySide6 unavailable')
class SetupGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gui
        cls.gui = gui
        cls.app = gui.QApplication.instance() or gui.QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'rclone.conf'
        self.path.write_text('[keenetic]\ntype = webdav\nurl = https://example.invalid/\nuser = user\npass = OLD\n')
        self.original = self.path.read_bytes()
        for target, value in [('CONFIG', self.root / 'state/config.json'), ('APP_DIR', self.root / 'state')]:
            p = patch.object(self.gui.engine, target, value)
            p.start(); self.addCleanup(p.stop)
        self.warnings = patch.object(self.gui.QMessageBox, 'warning', return_value=self.gui.QMessageBox.StandardButton.Yes)
        self.warning = self.warnings.start(); self.addCleanup(self.warnings.stop)
        p = patch.object(self.gui.webdav_setup, 'config_path', return_value=self.path)
        p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui.engine, 'discover_candidates', return_value=[])
        p.start(); self.addCleanup(p.stop)
        self.dialog = self.gui.SetupDialog()
        self.dialog.show()
        self.wait_idle()

    def tearDown(self):
        self.wait_idle()
        self.dialog.close()
        self.dialog.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        gc.collect()

    def wait_idle(self, dialog=None):
        dialog = dialog if dialog is not None else self.dialog
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.app.processEvents()
            if dialog.task is None:
                self.app.processEvents()
                if dialog.task is None:
                    return
            time.sleep(.005)
        self.fail('setup task did not complete')

    def test_setup_has_three_stages_and_explicit_staging_labels(self):
        d = self.dialog
        self.assertEqual(d.stage_stack.count(), 3)
        self.assertEqual(d.stage_stack.currentIndex(), 0)
        self.assertEqual(d.stage_title.text(), '1. Подключение → 2. Проекты → 3. Проверка и первый перенос')
        self.assertEqual(d.add_local_button.text(), 'Добавить для загрузки →')
        self.assertEqual(d.attach_ssd_button.text(), '← Добавить для скачивания')
        self.assertFalse(d.buttons.button(self.gui.QDialogButtonBox.StandardButton.Save).isVisible())
        d.next_stage_button.click()
        self.assertEqual(d.stage_stack.currentIndex(), 1)
        self.assertTrue(d.local_column.isVisible())
        self.assertTrue(d.ssd_column.isVisible())
        d.next_stage_button.click()
        self.assertEqual(d.stage_stack.currentIndex(), 2)
        self.assertTrue(d.buttons.button(self.gui.QDialogButtonBox.StandardButton.Save).isVisible())
        self.assertFalse(d.transfer_button.isEnabled())
        self.assertIn('0', d.review_summary.text())
        self.assertFalse(self.gui.engine.CONFIG.exists())
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_review_shows_first_transfer_source_target_and_initialized_projects_are_save_only(self):
        d = self.dialog
        self.project()
        d.projects[0]['initial_source'] = 'remote'
        d.refresh_table()
        d.table.selectRow(0)
        d.set_stage(2)
        self.assertIn('Источник: keenetic:Codex-Projects/Demo', d.transfer_review.text())
        self.assertIn('Назначение: ' + str(Path(d.projects[0]['local']).resolve()), d.transfer_review.text())
        state = self.root / 'initialized-state'
        state.mkdir()
        (state / 'initialized.json').write_text('{}')
        with patch.object(self.gui.engine, 'project_state', return_value=(Path(d.projects[0]['local']), '', state)):
            d.update_transfer_selection()
            self.assertFalse(d.transfer_button.isEnabled())
            self.assertIn('уже выполнен', d.transfer_review.text())
            with patch.object(d, 'save_with_request') as save:
                d.save_and_transfer()
            save.assert_not_called()
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_navigation_has_no_connection_or_storage_side_effects_and_footer_fits_laptop(self):
        from PySide6.QtCore import QPoint
        d = self.dialog
        d.resize(960, 720)
        with patch.object(self.gui.webdav_setup, 'prepare_connection') as prepare, \
             patch.object(self.gui.webdav_setup, 'check_connection') as check, \
             patch.object(self.gui.webdav_setup, 'commit_connection') as commit:
            for stage in (0, 1, 2, 1, 0, 2):
                d.set_stage(stage)
                self.app.processEvents()
                for control in (d.buttons, d.back_stage_button):
                    if control.isVisible():
                        point = control.mapTo(d, QPoint(0, 0))
                        self.assertLessEqual(point.y() + control.height(), d.height())
            prepare.assert_not_called()
            check.assert_not_called()
            commit.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def project(self):
        local = self.root / 'project'
        local.mkdir()
        self.dialog.projects = [{'name': 'Demo', 'local': str(local)}]

    def test_russian_buttons_password_hidden_and_cancel_preserves_files(self):
        d = self.dialog
        self.assertEqual(d.password.echoMode(), self.gui.QLineEdit.EchoMode.Password)
        self.assertEqual(d.buttons.button(self.gui.QDialogButtonBox.StandardButton.Save).text(), 'Сохранить')
        self.assertEqual(d.buttons.button(self.gui.QDialogButtonBox.StandardButton.Cancel).text(), 'Отмена')
        d.password.setText('do-not-store')
        d.reject()
        self.assertFalse(self.gui.engine.CONFIG.exists())
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_invalid_settings_stay_open_without_network_or_save(self):
        self.dialog.folder.setText('../invalid')
        with patch.object(self.gui.webdav_setup, 'check_connection') as check:
            self.dialog.accept()
        check.assert_not_called()
        self.assertTrue(self.dialog.isVisible())
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_drive_letter_remote_errors_in_gui_without_rclone_or_config_writes(self):
        d = self.dialog
        d.remote_name.setText('C')
        for operation in (d.check, d.accept, d.create_remote_folder):
            with self.subTest(operation=operation.__name__), patch.object(self.gui.webdav_setup, '_run') as run:
                operation(); self.wait_idle()
                run.assert_not_called()
                self.assertTrue(d.isVisible())
                self.assertIn('одной латинской буквы', self.warning.call_args.args[2])
                self.assertEqual(self.path.read_bytes(), self.original)
                self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_connection_failure_stays_open_and_never_saves(self):
        self.project()
        with patch.object(self.gui.webdav_setup, 'check_connection', side_effect=self.gui.UIError('Нет связи')):
            self.dialog.accept()
            self.wait_idle()
        self.assertTrue(self.dialog.isVisible())
        self.assertFalse(self.gui.engine.CONFIG.exists())
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertIn('Нет связи', self.dialog.connection_status.text())

    def test_disk_failure_rolls_back_remote_and_keeps_dialog_open(self):
        self.project()
        with patch.object(self.gui.webdav_setup, 'check_connection', return_value=True), \
             patch.object(self.gui, 'save_settings', side_effect=self.gui.UIError('disk full')):
            self.dialog.accept()
            self.wait_idle()
        self.assertTrue(self.dialog.isVisible())
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_success_only_closes_after_both_files_saved(self):
        self.project()
        with patch.object(self.gui.webdav_setup, 'check_connection', return_value=True):
            self.dialog.accept()
            self.wait_idle()
        self.assertEqual(self.dialog.result(), self.gui.QDialog.DialogCode.Accepted)
        self.assertTrue(self.gui.engine.CONFIG.exists())
        self.assertNotIn('pass', self.gui.engine.CONFIG.read_text())
        self.assertEqual(self.dialog.result_cfg['projects'][0]['name'], 'Demo')

    def test_manual_folder_add_works_without_discovery_markers(self):
        folder = self.root / 'ordinary-folder'; folder.mkdir()
        with patch.object(self.gui.AddProjectDialog, 'exec', return_value=self.gui.QDialog.DialogCode.Accepted), \
             patch.object(self.gui, 'canonical_project', return_value={'name': 'Demo', 'local': str(folder)}):
            self.dialog.add(str(folder))
        self.assertEqual(self.dialog.projects, [{'name': 'Demo', 'local': str(folder), 'initial_source': 'local'}])

    def test_new_remote_name_keeps_parameters_already_entered(self):
        d = self.dialog
        d.url.setText('https://new.invalid/webdav/')
        d.login.setText('new-user')
        d.password.setText('new-password')
        d.remote_name.setText('second')
        d.load_remote()
        self.assertEqual(d.url.text(), 'https://new.invalid/webdav/')
        self.assertEqual(d.login.text(), 'new-user')
        self.assertEqual(d.password.text(), 'new-password')

    def test_unchanged_remote_name_does_not_reset_edits_on_focus_change(self):
        d = self.dialog
        d.url.setText('https://edited.invalid/')
        d.login.setText('edited-user')
        d.password.setText('edited-password')
        d.remote_name.editingFinished.emit()
        self.assertEqual(d.url.text(), 'https://edited.invalid/')
        self.assertEqual(d.login.text(), 'edited-user')
        self.assertEqual(d.password.text(), 'edited-password')

    def test_incompatible_default_remote_can_be_replaced_by_a_new_name(self):
        d = self.dialog
        self.path.write_text('[keenetic]\ntype = local\n', encoding='utf-8')
        original = self.path.read_bytes()
        d.rclone_path = None
        d.load_connection()
        deadline = time.monotonic() + 5
        while d.task is not None and time.monotonic() < deadline:
            self.app.processEvents(); time.sleep(.005)
        self.assertEqual(d.rclone_path, self.path)
        self.assertEqual(d.original_rclone, original)
        self.assertIn('занято', d.connection_status.text())
        d.remote_name.setText('second')
        d.load_remote()
        d.url.setText('https://new.invalid/')
        d.login.setText('user')
        d.password.setText('synthetic-password')
        self.project()
        with patch.object(self.gui.webdav_setup, '_run', return_value='OBSCURED'), \
             patch.object(self.gui.webdav_setup, 'check_connection', return_value=True):
            d.accept()
            self.wait_idle()
        self.assertEqual(d.result(), self.gui.QDialog.DialogCode.Accepted)
        self.assertIn(original, self.path.read_bytes())
        self.assertIn(b'[second]', self.path.read_bytes())
        self.assertEqual(d.result_cfg['remote_root'], 'second:Codex-Projects')

    def test_repeated_worker_completion_uses_gui_thread_and_releases_threads(self):
        from PySide6.QtCore import QEvent
        ui_thread = threading.get_ident()
        for _ in range(25):
            worker, completed = [], []
            self.dialog.run_task(lambda: worker.append(threading.get_ident()),
                                 lambda value: completed.append(threading.get_ident()))
            self.wait_idle()
            self.assertNotEqual(worker, [ui_thread])
            self.assertEqual(completed, [ui_thread])
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertEqual(self.dialog.findChildren(self.gui.SetupTask), [])
            gc.collect()

    def test_repeated_dialog_open_close_finishes_threads_before_deletion(self):
        from PySide6.QtCore import QEvent
        for _ in range(12):
            dialog = self.gui.SetupDialog()
            dialog.show()
            self.wait_idle(dialog)
            self.assertEqual(dialog.rclone_path, self.path)
            dialog.close()
            dialog.deleteLater()
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
            gc.collect()


if __name__ == '__main__': unittest.main()
