"""Real Qt interactions for the approved Calm Center layout."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class CalmCenterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gui
        cls.gui = gui
        cls.app = gui.QApplication.instance() or gui.QApplication([])
        cls.app.setStyle('Fusion')
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.qt_errors = []
        p = patch.object(sys, 'excepthook', lambda *exc: self.qt_errors.append(str(exc[1])))
        p.start(); self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for key, value in [('APP_DIR', self.root / 'state'), ('CONFIG', self.root / 'state/config.json')]:
            p = patch.object(self.gui.engine, key, value)
            p.start(); self.addCleanup(p.stop)
        self.config = {'version': 3, 'remote_root': 'keenetic:Projects', 'projects': []}
        for name in ('Portfolio', 'DevTools'):
            local = self.root / name
            local.mkdir()
            self.config['projects'].append({'name': name, 'local': str(local)})
        self.gui.engine.CONFIG.parent.mkdir()
        self.gui.engine.CONFIG.write_text(json.dumps(self.config))
        self.original = self.gui.engine.CONFIG.read_bytes()
        p = patch.object(self.gui.MainWindow, 'discover_projects')
        p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui, 'schedule_state', return_value=None)
        p.start(); self.addCleanup(p.stop)
        self.window = self.gui.MainWindow()
        self.window.show()
        self.idle()

    def idle(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if self.window._scan_thread is None:
                return
            time.sleep(.005)
        self.fail('scan did not stop')

    def tearDown(self):
        self.idle()
        self.window.close()
        self.window.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(self.qt_errors, [], 'Unhandled exception in a Qt callback')

    def test_schedule_refresh_survives_project_scan_failure(self):
        worker = self.gui.ProjectScanWorker(self.config, 7)
        received = []
        finished = []
        worker.schedule_finished.connect(lambda generation, state: received.append((generation, state)))
        worker.finished.connect(lambda *args: finished.append(args))
        with patch.object(self.gui, 'scan_snapshot', side_effect=OSError('unreadable project')), \
             patch.object(self.gui, 'schedule_state', return_value=None):
            worker.run()
        self.assertEqual(received, [(7, None)])
        self.assertEqual(finished[0][0], 7)
        self.assertIn('unreadable project', finished[0][2]['__error__'][0])

    def test_selected_primary_does_not_offer_transfer_while_busy(self):
        w = self.window
        w.overview_table.selectRow(0)
        with patch.object(w, 'running', return_value=True), patch.object(w, 'initialize_project') as initialize:
            w.selected_primary_action()
            w.update_project_actions()
            self.assertFalse(w.projects_primary_button.isEnabled())
        initialize.assert_not_called()

    def test_failed_diagnostic_start_updates_inline_summary(self):
        w = self.window
        w.last_action = 'doctor'
        w.diagnostic_summary.setText('Проверка выполняется: doctor')
        w.process_error(self.gui.QProcess.ProcessError.FailedToStart)
        self.idle()
        self.assertIn('Не удалось запустить', w.diagnostic_summary.text())

    def test_primary_action_uses_first_transfer_until_initialized(self):
        from dataclasses import replace
        w = self.window
        w.overview_table.selectRow(0)
        self.assertEqual(w.selected_sync_button.text(), 'Первый перенос…')
        self.assertTrue(w.selected_init_button.isHidden())
        with patch.object(w, 'initialize_project') as initialize, patch.object(w, 'execute') as execute:
            w.selected_sync_button.click()
        initialize.assert_called_once_with()
        execute.assert_not_called()
        w._scan_results = [replace(v, initialized=True) for v in w._scan_results]
        w.update_project_actions()
        self.assertEqual(w.selected_sync_button.text(), 'Синхронизировать проект')
        with patch.object(w, 'execute') as execute:
            w.selected_sync_button.click()
        execute.assert_called_once_with('run', project='Portfolio')

    def test_diagnostics_project_selector_updates_shared_selection(self):
        w = self.window
        w.nav.setCurrentRow(5)
        w.diagnostic_project_combo.setCurrentIndex(w.diagnostic_project_combo.findText('DevTools'))
        self.assertEqual(w.current_name(), 'DevTools')
        self.assertEqual(w.project_table.item(w.project_table.currentRow(), 0).text(), 'DevTools')
        w.overview_table.selectRow(0)
        self.assertEqual(w.diagnostic_project_combo.currentText(), 'Portfolio')
        w.last_action = 'doctor'
        w.log_message('Synthetic diagnostic result')
        self.assertIn('Synthetic diagnostic result', w.diagnostic_results.toPlainText())

    def test_known_schedule_state_shows_only_corresponding_action(self):
        w = self.window
        w.nav.setCurrentRow(4)
        self.idle()
        w.update_schedule_state(True)
        self.assertFalse(w.schedule_action_button.isEnabled())
        self.assertFalse(w._auto_timer.isActive())
        w.update_schedule_state(False)
        with patch.object(self.gui.engine, 'local_baseline_status', return_value='Локальная база корректна; WebDAV не проверен'):
            w.schedule_action_button.click()
        self.assertTrue(w._auto_timer.isActive())
        self.assertEqual(w.schedule_action_button.text(), 'Выключить расписание')
        self.assertTrue(json.loads((self.root / 'state/runtime.json').read_text())['enabled'])
        w.schedule_action_button.click()
        self.assertFalse(w._auto_timer.isActive())
        w.update_schedule_state(None)
        self.assertFalse(w.schedule_action_button.isEnabled())
        self.assertIn('неизвестно', w.schedule_status.text())

    def test_schedule_is_explicitly_unknown_without_a_reliable_query(self):
        w = self.window
        self.assertIn('неизвестно', w.schedule_status.text())
        w.nav.setCurrentRow(4)
        self.assertFalse(w.schedule_disable_button.isVisible())
        w.schedule_advanced_toggle.click()
        self.assertTrue(w.schedule_disable_button.isVisible())

    def test_theme_selector_preserves_selection_config_and_process_state(self):
        w = self.window
        w.overview_table.selectRow(1)
        self.assertEqual(w.current_name(), 'DevTools')
        for mode in ('dark', 'light', 'system'):
            w.theme_combo.setCurrentIndex(w.theme_combo.findData(mode))
            self.app.processEvents()
            self.assertEqual(w.theme_manager.mode, mode)
            self.assertEqual(w.current_name(), 'DevTools')
            self.assertIsNone(w.proc)
            self.assertEqual(self.gui.engine.CONFIG.read_bytes(), self.original)
        self.assertTrue(w.theme_combo.isVisible())

    def test_first_transfer_defaults_to_saved_direction_and_shows_paths(self):
        w = self.window
        w.overview_table.selectRow(0)
        project = w.cfg['projects'][0]
        for source, index in [('local', 0), ('remote', 1)]:
            project['initial_source'] = source
            def choose(*args):
                self.assertEqual(args[4], index)
                self.assertIn('С АРМ на SSD', args[3][0])
                self.assertIn('С SSD на АРМ', args[3][1])
                return args[3][index], True
            with patch.object(self.gui.QInputDialog, 'getItem', side_effect=choose), \
                 patch.object(self.gui.QInputDialog, 'getText', return_value=('BACKUP', True)) as confirm, \
                 patch.object(w, 'execute') as execute:
                w.initialize_project()
            text = confirm.call_args.args[2]
            self.assertIn(project['local'], text)
            self.assertIn(w.cfg['remote_root'] + '/' + project['name'], text)
            execute.assert_called_once_with('init-apply', project=project['name'], source=source, acknowledged=True)

    def test_cancelled_direction_never_runs_first_transfer(self):
        w = self.window
        w.overview_table.selectRow(0)
        with patch.object(self.gui.QInputDialog, 'getItem', return_value=('', False)), \
             patch.object(w, 'execute') as execute:
            w.initialize_project()
        execute.assert_not_called()

    def test_wizard_handoff_requires_explicit_saved_transfer_request(self):
        w = self.window
        for request in (None, 'Portfolio'):
            with patch.object(self.gui, 'SetupDialog') as dialog, patch.object(w, 'initialize_project') as initialize:
                dialog.return_value.exec.return_value = self.gui.QDialog.DialogCode.Accepted
                dialog.return_value.result_cfg = w.cfg
                dialog.return_value.result_digest = w.digest
                dialog.return_value.requested_transfer = request
                w.wizard()
            if request:
                initialize.assert_called_once_with(project_name=request)
            else:
                initialize.assert_not_called()

    def test_selected_and_all_sync_buttons_keep_dispatch(self):
        w = self.window
        requests = []
        w.execute = lambda action, **kw: requests.append((action, kw))
        w.sync_all_button.click()
        self.assertEqual(requests, [('run', {})])
        from dataclasses import replace
        w._scan_results = [replace(v, initialized=True) for v in w._scan_results]
        w.overview_table.selectRow(1)
        w.selected_sync_button.click()
        self.assertEqual(requests[-1], ('run', {'project': 'DevTools'}))
        w.selected_plan_button.click()
        self.assertEqual(requests[-1], ('plan', {'project': 'DevTools'}))

    def test_selection_follows_user_between_project_pages_and_diagnostics(self):
        w = self.window
        w.overview_table.selectRow(1)
        w.nav.setCurrentRow(1)
        self.assertEqual(w.current_name(), 'DevTools')
        w.project_table.selectRow(0)
        w.nav.setCurrentRow(5)
        self.assertEqual(w.current_name(), 'Portfolio')
        self.assertIn('Portfolio', w.diagnostic_project.text())

    def test_no_selected_project_disables_context_actions(self):
        w = self.window
        w.overview_table.clearSelection()
        w.overview_table.setCurrentCell(-1, -1)
        self.app.processEvents()
        self.assertFalse(w.selected_sync_button.isEnabled())
        self.assertFalse(w.selected_plan_button.isEnabled())
        w.overview_table.selectRow(0)
        self.assertTrue(w.selected_sync_button.isEnabled())

    def test_refresh_does_not_restore_a_deselected_project(self):
        w = self.window
        w.overview_table.selectRow(1)
        w.overview_table.clearSelection()  # Current cell remains, selection does not.
        w.refresh_info(); self.idle()
        for table in (w.overview_table, w.project_table):
            self.assertEqual(table.selectedItems(), [])
        self.assertIsNone(w.current_name())
        self.assertFalse(w.selected_sync_button.isEnabled())

    def test_theme_does_not_reset_active_operation_controls(self):
        w = self.window
        w.progress.setRange(0, 0)
        w.progress.show()
        w.stop_button.show()
        w.stop_button.setEnabled(False)  # Stop requested, awaiting safe completion.
        w.sync_all_button.setEnabled(False)
        w.theme_combo.setCurrentIndex(w.theme_combo.findData('dark'))
        self.assertTrue(w.progress.isVisible())
        self.assertEqual(w.progress.maximum(), 0)
        self.assertFalse(w.stop_button.isEnabled())
        self.assertFalse(w.sync_all_button.isEnabled())

    def test_all_sections_and_parallelism_remain_accessible(self):
        w = self.window
        self.assertEqual(w.nav.count(), 6)
        for row in range(6):
            w.nav.setCurrentRow(row)
            self.app.processEvents()
            self.assertEqual(w.stack.currentIndex(), row)
        w.nav.setCurrentRow(4)
        self.assertTrue(w.parallel.isVisible())
        self.assertEqual((w.parallel.minimum(), w.parallel.maximum(), w.parallel.value()), (1, 3, 1))
        self.assertEqual((w.minutes.minimum(), w.minutes.maximum()), (5, 1440))

    def test_first_run_still_opens_setup_without_automatic_sync(self):
        w = self.window
        self.gui.engine.CONFIG.unlink()
        w.refresh(); self.idle()
        self.assertEqual(w.sync_all_button.text(), 'Настроить')
        self.assertEqual(w.overview_switch.currentIndex(), 0)
        self.assertIsNone(w.proc)
        opened = []
        w.wizard = lambda: opened.append('setup')
        w.sync_all_button.click()
        self.assertEqual(opened, ['setup'])
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_failed_appearance_save_restores_selector_without_touching_config(self):
        w = self.window
        w.theme_combo.setCurrentIndex(w.theme_combo.findData('light'))
        blocker = self.root / 'blocked'
        blocker.touch()
        w.theme_manager.path = blocker / 'appearance.json'
        with patch.object(self.gui.QMessageBox, 'warning'):
            w.theme_combo.setCurrentIndex(w.theme_combo.findData('dark'))
        self.assertEqual(w.theme_combo.currentData(), 'light')
        self.assertEqual(w.theme_manager.effective, 'light')
        self.assertEqual(self.gui.engine.CONFIG.read_bytes(), self.original)

    def test_connection_badge_keeps_verification_state_across_themes(self):
        w = self.window
        for verified, expected in [(None, 'neutral'), (True, 'success'), (False, 'danger')]:
            w.last_connection_ok = verified
            for mode in ('dark', 'light'):
                w.theme_manager.set_mode(mode)
                self.assertEqual(w.connection.property('state'), expected)
                self.assertEqual(w.last_connection_ok, verified)

    def test_small_window_keeps_main_action_and_appearance_inside_bounds(self):
        from PySide6.QtCore import QPoint
        w = self.window
        w.resize(1050, 700)
        self.app.processEvents()
        for widget in (w.sync_all_button, w.theme_combo, w.selected_plan_button):
            point = widget.mapTo(w.centralWidget(), QPoint(0, 0))
            self.assertGreaterEqual(point.x(), 0)
            self.assertLessEqual(point.x() + widget.width(), w.centralWidget().width())
        self.assertLess(w.overview_table.geometry().bottom(), w.overview_actions_widget.geometry().top(),
                        'Project actions must not overlap rows in a small window')
