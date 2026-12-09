"""Build PyInstaller app + console CLI, embed checked rclone. Run on target OS."""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess
import sys
from download_rclone import download

ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.6.12'


def run(*args):
    print('>', ' '.join(map(str,args)), flush=True)
    subprocess.run([str(a) for a in args], cwd=ROOT, check=True)


def build():
    # Fail early if the source tree differs from the reviewed release manifest.
    run(sys.executable, ROOT / 'verify_release.py')
    sys_name = 'windows' if os.name == 'nt' else 'linux'
    target = f'{sys_name}-amd64'
    dist = ROOT / 'dist'
    tools = ROOT / '.build-tools'
    download(target,tools)
    build_common = ['--noconfirm','--clean','--paths',str(ROOT),
                    '--add-data',str(ROOT / 'filters.txt') + os.pathsep + '.',
                    '--distpath',str(dist),'--workpath',str(ROOT / 'build')]
    gui_args = ['--icon', str(ROOT / 'installer/devmesh.ico')] if os.name == 'nt' else []
    from PySide6.QtCore import QLibraryInfo
    translation = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)) / 'qtbase_ru.qm'
    if not translation.is_file():
        raise RuntimeError('Russian Qt translation is missing')
    gui_args += ['--add-data', str(translation) + os.pathsep + 'PySide6/translations']
    gui_args += ['--add-data', str(ROOT / 'assets/control-icons') + os.pathsep + 'assets/control-icons',
                 '--add-data', str(ROOT / 'assets/branding') + os.pathsep + 'assets/branding',
                 '--hidden-import', 'PySide6.QtSvg']
    run(sys.executable,'-m','PyInstaller',*build_common,*gui_args,'--windowed','--onedir',
        '--name','DevMeshSync', str(ROOT/'installer/app_entry.py'))
    cli_icon_args = ['--icon', str(ROOT / 'installer/devmesh.ico')] if os.name == 'nt' else []
    run(sys.executable,'-m','PyInstaller',*build_common,*cli_icon_args,'--console','--onefile',
        '--name','DevMeshCLI', str(ROOT/'installer/cli_entry.py'))
    suffix='.exe' if os.name=='nt' else ''
    app=dist/'DevMeshSync'
    shutil.copy2(dist/('DevMeshCLI'+suffix),app/('DevMeshCLI'+suffix))
    (app/'tools').mkdir(exist_ok=True)
    shutil.copy2(tools/('rclone'+suffix),app/'tools'/('rclone'+suffix))
    if os.name!='nt':
        (app/'DevMeshCLI').chmod(0o755)
    run(app/('DevMeshCLI'+suffix),'--help')
    run(app/'tools'/('rclone'+suffix),'version')
    if os.name == 'nt':
        run(app/('DevMeshSync'+suffix),'--self-check')
    else:
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        subprocess.run([str(app/'DevMeshSync'),'--self-check'],cwd=ROOT,env=env,check=True,timeout=40)
    print('Verified packaged CLI and rclone:',app)

if __name__ == '__main__':
    build()
