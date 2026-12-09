"""Installer regression: packaged CLI/GUI launch rules and supply-chain invariants."""
import ast
import importlib.util
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

class InstallerContract(unittest.TestCase):
    def test_packaged_entrypoint_and_gui_child_command(self):
        text=(ROOT/'gui.py').read_text(encoding='utf-8')
        self.assertIn('def engine_process_command(', text)
        self.assertIn("getattr(sys, 'frozen', False)", text)
        self.assertEqual(text.count('proc.setProgram(*engine_process_command'),0)
        self.assertIn('engine_process_command(',text)

    def test_both_platforms_have_native_installer_metadata(self):
        for path in ('installer/devmesh.iss','installer/build_app.py','installer/build_deb.py',
                     'installer/app_entry.py','installer/cli_entry.py','.github/workflows/build-installers.yml'):
            self.assertTrue((ROOT/path).is_file(),path)
        self.assertIn('DefaultDirName=',(ROOT/'installer/devmesh.iss').read_text(encoding='utf-8'))
        self.assertIn('desktop', (ROOT/'installer/build_deb.py').read_text(encoding='utf-8'))

    def test_rclone_pinned_hashes_and_secure_download(self):
        spec=importlib.util.spec_from_file_location('download_rclone',ROOT/'installer/download_rclone.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        self.assertEqual(module.VERSION,'1.75.2')
        for target,expected in {'windows-amd64':'8a9db2bad1dc79a65b3348fd857069598e2aab7cf4d118b77b1df23055aff818',
                                'linux-amd64':'349ac8fba6ff65d6247043f1750cdcb518ec5d500ef91463a10d37c0ccdf3702'}.items():
            self.assertEqual(module.CHECKSUMS[target],expected)
        self.assertIn('sha256', (ROOT/'installer/download_rclone.py').read_text())

    def test_bundled_launcher_keeps_config_in_user_profile(self):
        p=(ROOT/'installer/app_entry.py').read_text(encoding='utf-8')
        self.assertNotIn('config.json',p)
        self.assertIn('PATH',p)

if __name__=='__main__': unittest.main()
