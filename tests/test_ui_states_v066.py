"""Independent state-machine tests for the landing dashboard; no Qt dependency."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ui_presentation import home_state, connection_state


class HomeStateTests(unittest.TestCase):
    def test_first_run_asks_for_storage_setup(self):
        v = home_state(None)
        self.assertEqual((v.page, v.action, v.primary), ('welcome', 'setup', 'Настроить'))
        self.assertIn('хранилище', v.empty_title.lower())

    def test_configured_without_projects_proposes_project_addition(self):
        v = home_state({'remote_root': 'keenetic:Codex-Projects', 'projects': []})
        self.assertEqual((v.page, v.action, v.primary), ('welcome', 'add-project', 'Добавить проект'))
        self.assertIn('проект', v.empty_title.lower())

    def test_configured_with_projects_shows_dashboard(self):
        v = home_state({'remote_root': 'keenetic:Codex-Projects', 'projects': [{'name': 'alpha'}]})
        self.assertEqual((v.page, v.action, v.primary), ('projects', 'sync', 'Синхронизировать всё'))

    def test_webdav_badge_not_falsely_positive(self):
        self.assertIn('не проверен', connection_state(True, None)[0])
        self.assertIn('недоступ', connection_state(True, False)[0])
        self.assertIn('доступен', connection_state(True, True)[0])
        self.assertIn('настро', connection_state(False, None)[0])


if __name__ == '__main__':
    unittest.main()
