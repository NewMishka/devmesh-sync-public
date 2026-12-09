"""Wizard and discovery acceptance contracts: user input is never inferred silently."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('cs_wizard',Path(__file__).resolve().parents[1]/'codex_sync.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class WizardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.patches=[patch.object(m,'APP_DIR',self.root/'state'),
                      patch.object(m,'CONFIG',self.root/'state'/'config.json')]
        for p in self.patches:
            p.start();self.addCleanup(p.stop)
    def test_project_discovery_bounded_and_requires_signal(self):
        root=self.root/'Projects'
        (root/'recognized'/'.git').mkdir(parents=True)
        (root/'unrecognized').mkdir()
        with patch.object(m,'HOME',self.root):
            found=m.discover_candidates()
        self.assertIn(str((root/'recognized').resolve()),found)
        self.assertNotIn(str((root/'unrecognized').resolve()),found)

    def test_saved_roots_use_project_structure_and_offer_plain_folders_explicitly(self):
        root = self.root / 'workspace'
        project = root / 'project'
        (project / 'src').mkdir(parents=True)
        (project / 'Makefile').touch()
        plain = root / 'plain'
        plain.mkdir()
        (plain / 'AGENTS.md').touch()
        (root / 'node_modules' / 'package').mkdir(parents=True)
        (root / 'node_modules' / 'package' / 'package.json').touch()
        m.save_discovery_roots([root, root / '.'])
        with patch.object(m, 'HOME', self.root):
            self.assertEqual(m.load_discovery_roots(), [root.resolve()])
            self.assertEqual(m.discover_candidates(include_hints=False), [str(project.resolve())])
            self.assertEqual(dict(m.discover_candidates([root], include_plain=True, explain=True)), {
                str(project.resolve()): 'Makefile', str(plain.resolve()): 'Дополнительный признак: AGENTS.md',
            })

    def test_explicit_nested_root_renews_depth_budget(self):
        outer = self.root / 'workspace'
        inner = outer / 'one' / 'two' / 'three'
        project = inner / 'nested'
        (project / '.git').mkdir(parents=True)
        self.assertEqual(m.discover_candidates([outer, inner]), [str(project.resolve())])
    def test_setup_never_persists_password_in_app_config(self):
        calls=[]
        def fake_rclone(*args, **kw):
            calls.append((args,kw))
            if args[:2]==('config','dump'):
                return SimpleNamespace(stdout='{}')
            if args[:2]==('obscure','-'):
                self.assertEqual(kw['input_text'],'super-secret\n')
                return SimpleNamespace(stdout='OBSCURED_VALUE\n')
            return SimpleNamespace(stdout='')
        path=str(self.root/'Dev'/'one')
        with patch.object(m,'ensure_rclone'),patch.object(m,'rclone',side_effect=fake_rclone),\
             patch.object(m,'discover_candidates',return_value=[]),\
             patch.object(m,'remote_details',return_value=({},'')),\
             patch.object(m.getpass,'getpass',return_value='super-secret'),\
             patch('builtins.input', side_effect=['','https://storage.example.org/webdav/','','',path,'one','']):
            m.wizard()
        stored=m.CONFIG.read_text()
        self.assertNotIn('super-secret',stored)
        self.assertNotIn('OBSCURED_VALUE',stored)
        self.assertEqual(json.loads(stored)['projects'][0]['name'],'one')
        create=[args for args,kw in calls if args[:2]==('config','create')]
        self.assertEqual(len(create),1)
        self.assertIn('https://storage.example.org/webdav/',create[0])
        self.assertIn('OBSCURED_VALUE',create[0])
        self.assertNotIn('super-secret',create[0])
    def test_existing_config_cannot_be_replaced_without_explicit_confirmation(self):
        cfg={'version':3,'remote_root':'keenetic:Codex-Projects',
             'projects':[{'name':'old','local':str(self.root/'old')} ]}
        m.atomic_json(m.CONFIG,cfg)
        path=str(self.root/'new')
        with patch.object(m,'ensure_rclone'),\
             patch.object(m,'rclone',return_value=SimpleNamespace(stdout='{"keenetic":{"type":"webdav"}}')),\
             patch.object(m,'discover_candidates',return_value=[]),\
             patch.object(m,'remote_details',return_value=({},'')),\
             patch('builtins.input', side_effect=['','',''+path,'new','','NO']):
            with self.assertRaisesRegex(m.SyncError,'отменена'):
                m.wizard()
        self.assertEqual(json.loads(m.CONFIG.read_text()),cfg)

if __name__=='__main__':unittest.main()
