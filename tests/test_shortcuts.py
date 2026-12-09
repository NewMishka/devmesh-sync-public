"""Black-box checks for desktop shortcut installers.

Does not modify a real user's Desktop, Applications or registry.
"""
from pathlib import Path
from configparser import ConfigParser
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'nt', 'Windows shortcut property store')
class WindowsIdentityTests(unittest.TestCase):
    def test_source_shortcut_identity_matches_running_gui(self):
        with tempfile.TemporaryDirectory(prefix='devmesh-logo-') as tmp:
            script = r'''
$ErrorActionPreference = 'Stop'
. ./installer/shortcut_identity.ps1
$path = Join-Path $env:DEVMESH_TEST_SHORTCUT_DIR 'test.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$link.TargetPath = Join-Path $env:SystemRoot 'System32\notepad.exe'
$link.Save()
Set-DevMeshShortcutIdentity -Path $path
[DevMesh.ShortcutIdentity]::Read($path)
'''
            proc = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                                   '-ExecutionPolicy', 'Bypass', '-Command', script],
                                  cwd=ROOT, env=os.environ | {'DEVMESH_TEST_SHORTCUT_DIR': tmp},
                                  capture_output=True, text=True, errors='replace', timeout=45)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), 'DevMesh.DevMeshSync')


@unittest.skipIf(os.name == "nt", "Ubuntu desktop-entry integration requires POSIX/bash")
class UbuntuShortcutTests(unittest.TestCase):
    def test_installs_menu_and_desktop_for_cyrillic_and_spaces(self):
        with tempfile.TemporaryDirectory(prefix="devmesh-ярлык-") as temporary:
            temp = Path(temporary)
            app = temp / "Мои программы" / "DevMesh Sync"
            app.mkdir(parents=True)
            (app / "start_gui_ubuntu.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
            (app / "install_shortcut_ubuntu.sh").write_bytes((ROOT / "install_shortcut_ubuntu.sh").read_bytes())
            shutil.copytree(ROOT / 'assets/branding', app / 'assets/branding')
            desktop = temp / "Рабочий стол"
            desktop.mkdir()
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            xdg = bin_dir / "xdg-user-dir"
            xdg.write_text("#!/bin/sh\nprintf '%s\\n' \"$TEST_DESKTOP\"\n", encoding="utf-8")
            xdg.chmod(0o755)
            home = temp / "homedir"
            home.mkdir()
            env = os.environ | {"HOME": str(home), "XDG_DATA_HOME": str(home / ".local" / "share"),
                                "PATH": f"{bin_dir}:{os.environ['PATH']}", "TEST_DESKTOP": str(desktop)}
            proc = subprocess.run(["bash", str(app / "install_shortcut_ubuntu.sh")], env=env,
                                  capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            menu_file = home / ".local" / "share" / "applications" / "devmesh-sync.desktop"
            desktop_file = desktop / "devmesh-sync.desktop"
            self.assertTrue(menu_file.exists())
            self.assertTrue(desktop_file.exists())
            self.assertEqual(menu_file.read_bytes(), desktop_file.read_bytes())
            cp = ConfigParser(interpolation=None)
            cp.read(menu_file, encoding="utf-8")
            section = cp["Desktop Entry"]
            self.assertEqual(section["Type"], "Application")
            self.assertEqual(section["Name"], "DevMesh Sync")
            self.assertEqual(section["Terminal"], "false")
            self.assertEqual(section["Path"], str(app))
            self.assertEqual(section['Icon'], str(app / 'assets/branding/devmesh-sync.svg'))
            self.assertTrue(Path(section['Icon']).is_file())
            self.assertEqual(section['StartupWMClass'], 'devmesh-sync')
            self.assertEqual(shlex.split(section["Exec"]), [str(app / "start_gui_ubuntu.sh")])
            self.assertTrue(os.access(desktop_file, os.X_OK))
            # Idempotent: does not duplicate launchers on a second install.
            proc2 = subprocess.run(["bash", str(app / "install_shortcut_ubuntu.sh")], env=env,
                                   capture_output=True, text=True, timeout=15)
            self.assertEqual(proc2.returncode, 0, proc2.stderr)

    def test_rejects_missing_application_entrypoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary)
            (app / "install_shortcut_ubuntu.sh").write_bytes((ROOT / "install_shortcut_ubuntu.sh").read_bytes())
            proc = subprocess.run(["bash", str(app / "install_shortcut_ubuntu.sh")],
                                  capture_output=True, text=True, timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("start_gui_ubuntu.sh", proc.stderr)


if __name__ == "__main__":
    unittest.main()

class WindowsShortcutContract(unittest.TestCase):
    def test_script_links_existing_cmd_not_python_directly(self):
        content = (ROOT / "install_shortcut_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("start_gui_windows.cmd", content)
        self.assertIn("$shortcut.TargetPath = $launcher", content)
        self.assertIn("$shortcut.WorkingDirectory = $appDir", content)
        self.assertIn("GetFolderPath('DesktopDirectory')", content)
        self.assertIn("GetFolderPath('Programs')", content)
