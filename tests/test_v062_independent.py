"""Adversarial v0.6.2 tests authored independently of implementation internals.

No network and no real rclone: simulated transport boundary, not live Keenetic.
"""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import redirect_stdout

import codex_sync as app
import gui_model as presentation


class Discovery062(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.local = self.base/'existing'
        self.local.mkdir()
        self.cfg = {'version': 3, 'remote_root': 'keenetic:Codex-Projects',
                    'projects': [{'name':'Existing','local':str(self.local)}]}
        patches = [patch.object(app, 'APP_DIR', self.base/'state'),
                   patch.object(app, 'CONFIG', self.base/'state'/'config.json')]
        for p in patches:
            p.start(); self.addCleanup(p.stop)

    def run_fake_discovery(self, dirs, manifests=None, markers=None):
        manifests = manifests or {}
        markers = markers or {}
        commands = []
        def fake_rclone(*parts, **opts):
            commands.append(parts)
            if parts[:2] == ('lsf', '--dirs-only'):
                return SimpleNamespace(stdout=''.join(n+'\n' for n in dirs))
            if parts[0] == 'cat':
                if '/_Ready/' in parts[1]:
                    name=parts[1].rsplit('/',1)[-1].removesuffix('.json')
                    if name not in manifests or name not in markers or app.MARKER not in markers[name]:
                        raise app.SyncError('completion missing')
                    return SimpleNamespace(stdout=json.dumps({**app.ready_payload(name), 'generation':'a'*32}))
                name=parts[1].split('/')[-2]
                if name not in manifests:
                    raise app.SyncError('file missing')
                return SimpleNamespace(stdout=json.dumps(manifests[name]))
            if parts[:2] == ('lsf','--files-only'):
                name=parts[2].split('/')[-1]
                return SimpleNamespace(stdout='\n'.join(markers.get(name, [])))
            raise AssertionError('unexpected rclone call '+repr(parts))
        with patch.object(app, 'remote_details', return_value=({'type':'webdav'},'https://test/webdav/')):
            with patch.object(app,'rclone',side_effect=fake_rclone):
                result = app.discover_remote_projects(self.cfg)
        return result,commands

    def test_accepts_only_complete_projects_with_current_manifest_and_marker(self):
        expected=app.manifest_expected('NewProject')
        ret,cmds=self.run_fake_discovery(
            ['NewProject/','Broken/','HalfInit/','Existing/','_Versions/','../'],
            {'NewProject':expected,'HalfInit':app.manifest_expected('HalfInit'),
             'Existing':app.manifest_expected('Existing'),'Broken':{'project':'Broken'}},
            {'NewProject':[app.MARKER,'main.py'], 'Existing':[app.MARKER]})
        self.assertEqual(ret,['NewProject'])
        self.assertFalse(any(c[0] in ('mkdir','copyto','put','rcat','bisync') for c in cmds))

    def test_unreadable_manifest_does_not_create_false_candidate(self):
        out,_=self.run_fake_discovery(['Unknown/','Another/'])
        self.assertEqual(out,[])

    def test_rejects_case_collisions_on_ssd(self):
        with self.assertRaisesRegex(app.SyncError,'регистром'):
            self.run_fake_discovery(['ABC/','abc/'])

    def test_refuses_unbounded_catalog(self):
        with self.assertRaisesRegex(app.SyncError,'слишком много'):
            self.run_fake_discovery(['Item%d/'%i for i in range(251)])

    def test_rejects_old_filter_manifest(self):
        expected=app.manifest_expected('NewProject')
        expected['filters_sha256']='different'
        got,_=self.run_fake_discovery(['NewProject/'],{'NewProject':expected},{'NewProject':[app.MARKER]})
        self.assertEqual(got,[])

    def test_onboarding_does_not_create_destination_or_transfer(self):
        destination=self.base/'Codex-Projects'/'NewProject'
        added=presentation.attach_discovered_project(self.cfg,'NewProject',str(destination),['NewProject'])
        self.assertEqual(added['projects'][-1]['name'],'NewProject')
        self.assertFalse(destination.exists())
        self.assertFalse(app.CONFIG.exists())

    def test_different_configured_project_refuses_name_collision(self):
        with self.assertRaises((app.SyncError,presentation.UIError)):
            presentation.attach_discovered_project(self.cfg,'existing',str(self.base/'other'),['existing'])

    def test_onboarding_cannot_be_silent_or_overwrite_nonempty(self):
        folder=self.base/'target'; folder.mkdir()
        (folder/'valuable.txt').write_text('KEEP THIS')
        with self.assertRaisesRegex(presentation.UIError,'не пуст'):
            presentation.attach_discovered_project(self.cfg,'New',str(folder),['New'])
        self.assertEqual((folder/'valuable.txt').read_text(),'KEEP THIS')
        with self.assertRaisesRegex(presentation.UIError,'не подтверждён'):
            presentation.attach_discovered_project(self.cfg,'Unverified',str(self.base/'new'),['New'])

    def test_two_remotes_or_incompatible_target_rejected(self):
        existing=self.base/'not-empty'
        existing.write_text('file')
        with self.assertRaises(presentation.UIError):
            presentation.attach_discovered_project(self.cfg,'New',str(existing),['New'])
        with self.assertRaises(presentation.UIError):
            presentation.attach_discovered_project(self.cfg,'New',str(self.local/'inside'),['New'])

    def test_remote_failure_does_not_hide_local_candidates(self):
        p=self.base/'local-new'; p.mkdir()
        (p/'AGENTS.md').write_text('present')
        with patch.object(app,'load_config',return_value=self.cfg),\
             patch.object(app,'discover_candidates',return_value=[str(p)]),\
             patch.object(app,'discover_remote_projects',side_effect=app.SyncError('offline')):
            buf=io.StringIO()
            with redirect_stdout(buf):
                app.cli(SimpleNamespace(action='discover-projects',json=True))
        result=json.loads(buf.getvalue())
        self.assertEqual(result['local_projects'],[str(p)])
        self.assertEqual(result['remote_projects'],[])
        self.assertTrue(result['remote_error'])
        self.assertFalse(app.CONFIG.exists())

    def test_cli_clean_machine_json(self):
        with patch.object(app,'load_config',return_value=self.cfg),\
             patch.object(app,'discover_remote_projects',return_value=['Project2']):
            buf=io.StringIO()
            with redirect_stdout(buf):
                app.cli(SimpleNamespace(action='discover-remote',json=True))
        self.assertEqual(json.loads(buf.getvalue()),{'projects':['Project2']})

    def test_existing_v3_config_unchanged(self):
        self.assertEqual(app.safe_config(self.cfg),self.cfg)
        self.assertEqual(self.cfg['version'],3)

    def test_no_onboarding_transfer_without_explicit_confirmed_direction(self):
        with self.assertRaises(presentation.UIError):
            presentation.command_args('init-apply', project='NewApp', source='remote', acknowledged=False)
        with self.assertRaises(presentation.UIError):
            presentation.command_args('init-apply', project='NewApp', source=None, acknowledged=True)
        self.assertEqual(presentation.command_args('init-apply', project='NewApp',
                                                  source='remote', acknowledged=True),
                         ['init','--project','NewApp','--source','remote','--apply'])
        self.assertEqual(presentation.command_args('init-apply', project='NewApp',
                                                  source='local', acknowledged=True),
                         ['init','--project','NewApp','--source','local','--apply'])


if __name__=='__main__':
    unittest.main()
