"""Create one self-contained amd64 .deb from PyInstaller directory and pinned rclone."""
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
STAGING = ROOT / 'build' / 'deb-root'
PKG = STAGING / 'opt' / 'devmesh-sync' / 'DevMeshSync'
VERSION = '0.6.12-1'
DESKTOP='''[Desktop Entry]
Type=Application
Name=DevMesh Sync
Comment=Project synchronization across Windows and Ubuntu
Exec=/usr/bin/devmesh-sync
TryExec=/usr/bin/devmesh-sync
Icon=devmesh-sync
Terminal=false
Categories=Development;Utility;
StartupNotify=true
StartupWMClass=devmesh-sync
'''
SETUP_DESKTOP='''[Desktop Entry]
Type=Application
Name=DevMesh Sync — настройка WebDAV
Exec=/usr/bin/devmesh-sync --setup-webdav
Icon=devmesh-sync
Terminal=false
Categories=Development;Utility;
StartupWMClass=devmesh-sync
'''
WRAPPER='''#!/bin/sh
set -eu
ROOT=/opt/devmesh-sync/DevMeshSync
export PATH="$ROOT/tools:$PATH"
if [ "${1:-}" = "--cli" ]; then
    shift
    exec "$ROOT/DevMeshCLI" "$@"
fi
exec "$ROOT/DevMeshSync" "$@"
'''
CONTROL=f'''Package: devmesh-sync
Version: {VERSION}
Section: utils
Priority: optional
Architecture: amd64
Maintainer: DevMesh Sync project
Depends: libc6 (>= 2.35), libx11-6, libgl1, libegl1, libopengl0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-xinerama0, libxcb-xinput0
Description: DevMesh Sync offline desktop application
 Synchronizes multiple developer projects using rclone bisync and WebDAV.
 Includes its own Python, Qt and a verified rclone 1.75.2 binary.
'''
POSTINST='''#!/bin/sh
set -e
R=/opt/devmesh-sync/DevMeshSync
[ -x "$R/DevMeshSync" ] && [ -x "$R/DevMeshCLI" ] && [ -x "$R/tools/rclone" ]
"$R/tools/rclone" version >/dev/null
"$R/DevMeshCLI" --help >/dev/null
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
exit 0
'''
POSTRM='''#!/bin/sh
set -e
if [ -d /usr/share/icons/hicolor ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
exit 0
'''


def install_branding_icons(staging):
    """Use the same reviewed vector and PNGs as the runtime application."""
    source = ROOT / 'assets/branding'
    target = staging / 'usr/share/icons/hicolor'
    vector = target / 'scalable/apps/devmesh-sync.svg'
    vector.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / 'devmesh-sync.svg', vector)
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256, 512):
        png = target / f'{size}x{size}/apps/devmesh-sync.png'
        png.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / f'devmesh-sync-{size}.png', png)

def write(path:Path,data:str,mode=0o644):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(data,encoding='utf-8')
    path.chmod(mode)


def build():
    source=ROOT/'dist'/'DevMeshSync'
    if not (source/'DevMeshSync').exists() or not (source/'DevMeshCLI').exists():
        raise SystemExit('Run installer/build_app.py on Linux first')
    if STAGING.exists(): shutil.rmtree(STAGING)
    shutil.copytree(source,PKG,symlinks=True)
    write(STAGING/'usr/bin/devmesh-sync',WRAPPER,0o755)
    write(STAGING/'usr/share/applications/devmesh-sync.desktop',DESKTOP)
    write(STAGING/'usr/share/applications/devmesh-sync-setup.desktop',SETUP_DESKTOP)
    install_branding_icons(STAGING)
    write(STAGING/'DEBIAN/control',CONTROL)
    write(STAGING/'DEBIAN/postinst',POSTINST,0o755)
    write(STAGING/'DEBIAN/postrm',POSTRM,0o755)
    # Shared CI/workspace mounts may set setgid on new directories.
    # dpkg-deb rejects SGID on the control directory.
    (STAGING/'DEBIAN').chmod(0o755)
    output=ROOT/'dist'/'installers'/f'devmesh-sync_{VERSION}_amd64.deb'
    output.parent.mkdir(parents=True,exist_ok=True)
    # Lossless, explicit compression: Ubuntu's default zstd favors build speed
    # over distribution size. Keep every runtime file and permission unchanged.
    subprocess.run(['dpkg-deb','-Zxz','-z9','--build','--root-owner-group',str(STAGING),str(output)],check=True)
    subprocess.run(['dpkg-deb','--info',str(output)],check=True)
    print(f'Created {output} ({output.stat().st_size} bytes)')

if __name__=='__main__': build()
