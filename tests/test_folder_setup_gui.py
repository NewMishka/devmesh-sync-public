"""Folder navigation and creation are explicit GUI actions, never implicit saves."""
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 unavailable')
class FolderSetupTests(unittest.TestCase):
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
        for target, value in [('config_path', self.path)]:
            p = patch.object(self.gui.webdav_setup, target, return_value=value)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui.engine, 'discover_candidates', return_value=[])
        p.start(); self.addCleanup(p.stop)
        p = patch.object(self.gui.QMessageBox, 'warning', return_value=self.gui.QMessageBox.StandardButton.Yes)
        self.warning = p.start(); self.addCleanup(p.stop)
        self.dialog = self.gui.SetupDialog()
        self.dialog.show()
        self.wait_idle()

    def wait_idle(self):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            self.app.processEvents()
            if self.dialog.task is None:
                self.app.processEvents()
                if self.dialog.task is None:
                    return
            time.sleep(.005)
        self.fail('folder operation did not finish')

    def tearDown(self):
        self.wait_idle()
        self.dialog.close()
        self.dialog.deleteLater()
        from PySide6.QtCore import QEvent
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_browse_and_select_existing_folder_never_save_configs(self):
        d = self.dialog
        entries = [{'name': 'Existing', 'path': 'Existing', 'supported': True}]
        with patch.object(self.gui.webdav_setup, 'list_remote_folders', return_value=entries, create=True):
            d.browse_remote_button.click(); self.wait_idle()
        d.remote_folders.setCurrentRow(0)
        d.choose_remote_button.click()
        self.assertEqual(d.folder.text(), 'Existing')
        self.assertEqual(d.remote.text(), 'keenetic:Existing')
        self.assertFalse(d.remote_browser.isVisible())
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.gui.engine.CONFIG.exists())
        self.assertTrue(d.isVisible())

    def test_nested_navigation_uses_selected_child_and_up_returns_parent(self):
        d = self.dialog
        def listing(prepared, parent=''):
            return ([{'name': 'SSD', 'path': 'SSD', 'supported': True}] if not parent else
                    [{'name': 'Projects', 'path': 'SSD/Projects', 'supported': True}])
        with patch.object(self.gui.webdav_setup, 'list_remote_folders', side_effect=listing, create=True):
            d.browse_remote_button.click(); self.wait_idle()
            d.remote_folders.setCurrentRow(0)
            d.open_remote_button.click(); self.wait_idle()
            self.assertEqual(d.remote_location, 'SSD')
            d.remote_folders.setCurrentRow(0)
            d.choose_remote_button.click()
            self.assertEqual(d.folder.text(), 'SSD/Projects')
            d.up_remote_button.click(); self.wait_idle()
            self.assertEqual(d.remote_location, '')

    def test_cancelled_creation_does_not_call_remote_or_save(self):
        d = self.dialog
        self.warning.return_value = self.gui.QMessageBox.StandardButton.No
        writes = []
        with patch.object(self.gui.webdav_setup, 'create_remote_folder', side_effect=lambda p: writes.append(p), create=True):
            d.create_path_button.click(); self.wait_idle()
        self.assertEqual(writes, [])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_confirmed_creation_leaves_setup_open_and_requires_explicit_save(self):
        d = self.dialog
        with patch.object(self.gui.webdav_setup, 'create_remote_folder', return_value=True, create=True):
            d.create_path_button.click(); self.wait_idle()
        self.assertIn('создана', d.connection_status.text())
        self.assertTrue(d.isVisible())
        self.assertFalse(self.gui.engine.CONFIG.exists())
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_changing_credentials_invalidates_old_remote_listing(self):
        d = self.dialog
        entries = [{'name': 'Projects', 'path': 'Projects', 'supported': True}]
        with patch.object(self.gui.webdav_setup, 'list_remote_folders', return_value=entries, create=True):
            d.browse_remote_button.click(); self.wait_idle()
        self.assertEqual(d.remote_folders.count(), 1)
        d.url.setText('https://another.invalid/')
        self.assertEqual(d.remote_folders.count(), 0)

    def test_folder_browser_works_before_a_target_folder_is_entered(self):
        d = self.dialog
        d.folder.clear()
        entries = [{'name': 'Existing', 'path': 'Existing', 'supported': True}]
        with patch.object(self.gui.webdav_setup, 'list_remote_folders', return_value=entries):
            d.browse_remote_button.click(); self.wait_idle()
        self.assertEqual(d.remote_folders.count(), 1)
        self.assertEqual(d.folder.text(), '')

    def test_create_child_uses_selected_storage_folder_without_saving(self):
        d = self.dialog
        entries = [{'name': 'SSD', 'path': 'SSD', 'supported': True}]
        with patch.object(self.gui.webdav_setup, 'list_remote_folders', return_value=entries):
            d.browse_remote_button.click(); self.wait_idle()
        d.remote_folders.setCurrentRow(0)
        created = []
        def create(prepared):
            created.append(prepared.remote_root)
            return True
        with patch.object(self.gui.QInputDialog, 'getText', return_value=('Projects', True)), \
             patch.object(self.gui.webdav_setup, 'create_remote_folder', side_effect=create):
            d.create_child_button.click(); self.wait_idle()
        self.assertEqual(created, ['keenetic:SSD/Projects'])
        self.assertEqual(d.folder.text(), 'SSD/Projects')
        self.assertFalse(d.remote_browser.isVisible())
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_create_child_from_chosen_path_without_reopening_browser(self):
        d = self.dialog
        d.folder.setText('SSD/Projects')
        created = []
        with patch.object(self.gui.QInputDialog, 'getText', return_value=('Team', True)), \
             patch.object(self.gui.webdav_setup, 'create_remote_folder', side_effect=lambda p: created.append(p.remote_root)):
            d.create_remote_button.click(); self.wait_idle()
        self.assertEqual(created, ['keenetic:SSD/Projects/Team'])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_create_inside_current_browsed_empty_folder(self):
        d = self.dialog
        with patch.object(self.gui.webdav_setup, 'list_remote_folders', return_value=[]):
            d.browse_remote('SSD'); self.wait_idle()
        self.assertTrue(d.create_child_button.isEnabled())
        created = []
        with patch.object(self.gui.QInputDialog, 'getText', return_value=('Projects', True)), \
             patch.object(self.gui.webdav_setup, 'create_remote_folder', side_effect=lambda p: created.append(p.remote_root)):
            d.create_child_button.click(); self.wait_idle()
        self.assertEqual(created, ['keenetic:SSD/Projects'])

    def test_empty_workstation_saves_connection_without_project_or_data_writes(self):
        d = self.dialog
        with patch.object(self.gui.webdav_setup, 'check_connection', return_value=True), \
             patch.object(self.gui.webdav_setup, 'create_remote_folder') as create:
            d.accept(); self.wait_idle()
        self.assertEqual(d.result(), self.gui.QDialog.DialogCode.Accepted)
        self.assertEqual(d.result_cfg['projects'], [])
        self.assertIsNone(d.requested_transfer)
        create.assert_not_called()
        self.assertNotIn('pass', self.gui.engine.CONFIG.read_text())

    def test_choose_ssd_project_without_saved_config_and_no_local_copy(self):
        d = self.dialog
        root = self.root / 'downloads'; root.mkdir()
        with patch.object(self.gui.webdav_setup, 'discover_projects', return_value=['Demo'], create=True):
            d.find_ssd_button.click(); self.wait_idle()
        d.ssd_projects.setCurrentRow(0)
        with patch.object(self.gui.QFileDialog, 'getExistingDirectory', return_value=str(root)):
            d.attach_ssd_button.click()
        self.assertEqual(d.projects, [{'name': 'Demo', 'local': str((root / 'Demo').resolve()), 'initial_source': 'remote'}])
        self.assertEqual(d.table.currentRow(), 0)
        self.assertTrue(d.transfer_button.isEnabled())
        self.assertFalse((root / 'Demo').exists())
        self.assertFalse(self.gui.engine.CONFIG.exists())
        self.assertEqual(self.path.read_bytes(), self.original)
        d.folder.setText('Other')
        self.assertEqual(d.ssd_projects.count(), 0)

    def test_project_sources_are_side_by_side_and_direction_is_explicit(self):
        from PySide6.QtCore import QPoint
        d = self.dialog
        d.set_stage(1)
        self.app.processEvents()
        left = d.local_column.mapTo(d, QPoint(0, 0))
        right = d.ssd_column.mapTo(d, QPoint(0, 0))
        self.assertEqual(left.y(), right.y())
        self.assertLess(left.x(), right.x())
        self.assertEqual('Добавить для загрузки →', d.add_local_button.text())
        self.assertEqual('← Добавить для скачивания', d.attach_ssd_button.text())
        self.assertEqual(d.table.columnCount(), 3)

    def test_local_arrow_stages_selected_folder_for_upload_without_copying(self):
        d = self.dialog
        local = self.root / 'Demo'; local.mkdir()
        (local / 'main.py').write_text('keep')
        d.discovered.clear(); d.discovered.addItem(str(local)); d.discovered.setCurrentRow(0)
        with patch.object(self.gui.AddProjectDialog, 'exec', return_value=self.gui.QDialog.DialogCode.Accepted):
            d.add_local_button.click()
        self.assertEqual(d.projects, [{'name': 'Demo', 'local': str(local.resolve()), 'initial_source': 'local'}])
        self.assertEqual(d.table.currentRow(), 0)
        self.assertTrue(d.transfer_button.isEnabled())
        self.assertEqual((local / 'main.py').read_text(), 'keep')
        self.assertFalse(self.gui.engine.CONFIG.exists())

    def test_save_and_transfer_only_requests_selected_project_after_save(self):
        d = self.dialog
        d.projects = [{'name': 'Demo', 'local': str(self.root / 'download'), 'initial_source': 'remote'}]
        d.refresh_table(); d.table.selectRow(0)
        with patch.object(self.gui.webdav_setup, 'check_connection', return_value=True):
            d.transfer_button.click(); self.wait_idle()
        self.assertEqual(d.result(), self.gui.QDialog.DialogCode.Accepted)
        self.assertEqual(d.requested_transfer, 'Demo')
        self.assertEqual(d.result_cfg['projects'][0]['initial_source'], 'remote')
        self.assertFalse((self.root / 'download').exists())

    def test_ssd_import_rejects_nonempty_destination_atomically(self):
        d = self.dialog
        root = self.root / 'downloads'; root.mkdir()
        (root / 'Demo').mkdir(); (root / 'Demo/file.txt').write_text('keep')
        with patch.object(self.gui.webdav_setup, 'discover_projects', return_value=['Clean', 'Demo'], create=True):
            d.find_ssd_button.click(); self.wait_idle()
        for i in range(d.ssd_projects.count()):
            d.ssd_projects.item(i).setSelected(True)
        with patch.object(self.gui.QFileDialog, 'getExistingDirectory', return_value=str(root)):
            d.attach_ssd_button.click()
        self.assertEqual(d.projects, [])
        self.assertEqual((root / 'Demo/file.txt').read_text(), 'keep')
        self.assertFalse((root / 'Clean').exists())

    def test_ssd_import_cancel_and_changed_credentials_never_register(self):
        d = self.dialog
        with patch.object(self.gui.webdav_setup, 'discover_projects', return_value=['Demo']):
            d.find_ssd_button.click(); self.wait_idle()
        d.ssd_projects.setCurrentRow(0)
        with patch.object(self.gui.QFileDialog, 'getExistingDirectory', return_value=''):
            d.attach_ssd_button.click()
        self.assertEqual(d.projects, [])
        d.password.setText('changed-secret')
        self.assertEqual(d.ssd_projects.count(), 0)
        self.assertFalse(d.attach_ssd_button.isEnabled())
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_empty_save_network_failure_preserves_both_configs(self):
        d = self.dialog
        with patch.object(self.gui.webdav_setup, 'check_connection', side_effect=self.gui.UIError('Нет связи')):
            d.accept(); self.wait_idle()
        self.assertTrue(d.isVisible())
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.gui.engine.CONFIG.exists())
