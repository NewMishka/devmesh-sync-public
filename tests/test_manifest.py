"""Independent fail-closed compatibility tests for shared project manifest."""
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch
import unittest

p=Path(__file__).resolve().parents[1]/'codex_sync.py'
spec=importlib.util.spec_from_file_location('codex_sync_manifest',p)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class ManifestTests(unittest.TestCase):
    def setUp(self): self.record={}
    def req(self, method, url, *, content=None, headers=None):
        if method=='GET':
            if url not in self.record:return 404,b'',None
            return 200,self.record[url],'"id"'
        if method=='PUT':
            if url in self.record: return 412,b'',None
            self.record[url]=content
            return 201,b'', '"id"'
        raise AssertionError('unexpected request')
    def test_created_and_second_device_compatible(self):
        with patch.object(m.HttpDav,'request',self.req):
            d=m.HttpDav(('x','y'))
            m.ensure_manifest(d,'https://host/projects/a/','a',create=True)
            m.ensure_manifest(d,'https://host/projects/a/','a',create=False)
        self.assertEqual(len(self.record),1)
    def test_changed_filters_detected_without_modification(self):
        with patch.object(m.HttpDav,'request',self.req):
            d=m.HttpDav(('x','y'))
            m.ensure_manifest(d,'https://host/projects/a/','a',create=True)
            old=dict(self.record)
            with patch.object(m,'filter_digest',return_value='DIFFERENT'):
                with self.assertRaisesRegex(m.SyncError,'Фильтры'):
                    m.ensure_manifest(d,'https://host/projects/a/','a',create=False)
            self.assertEqual(self.record,old)
    def test_corrupt_manifest_stops(self):
        self.record['https://host/projects/a/.codex-sync-manifest.json']=b'garbage'
        with patch.object(m.HttpDav,'request',self.req):
            with self.assertRaisesRegex(m.SyncError,'Повреждён'):
                m.ensure_manifest(m.HttpDav(('x','y')),'https://host/projects/a/','a')
    def test_missing_manifest_on_run_stops(self):
        with patch.object(m.HttpDav,'request',self.req):
            with self.assertRaises(m.SyncError):
                m.ensure_manifest(m.HttpDav(('x','y')),'https://host/projects/a/','a',create=False)

if __name__ == '__main__':unittest.main()
