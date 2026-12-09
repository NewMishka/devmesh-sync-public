# DevMesh Sync shortcuts for the current Windows user. Run without elevation.
$ErrorActionPreference = 'Stop'
$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$launcher = Join-Path $appDir 'start_gui_windows.cmd'
$icon = Join-Path $appDir 'installer\devmesh.ico'
. (Join-Path $appDir 'installer\shortcut_identity.ps1')
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw "Cannot find $launcher. Run the installer from the DevMesh Sync folder."
}
if (-not (Test-Path -LiteralPath $icon -PathType Leaf)) {
    throw "Cannot find the application icon: $icon"
}
$desktopDir = [Environment]::GetFolderPath('DesktopDirectory')
$startMenuDir = [Environment]::GetFolderPath('Programs')
if (-not $desktopDir -or -not $startMenuDir) {
    throw 'Unable to locate current Windows user Desktop or Start Menu.'
}
$wsh = New-Object -ComObject WScript.Shell
foreach ($folder in @($desktopDir, $startMenuDir)) {
    $path = Join-Path $folder 'DevMesh Sync.lnk'
    $shortcut = $wsh.CreateShortcut($path)
    $shortcut.TargetPath = $launcher
    $shortcut.WorkingDirectory = $appDir
    $shortcut.Description = 'DevMesh Sync — project synchronization'
    $shortcut.IconLocation = "$icon,0"
    $shortcut.Save()
    Set-DevMeshShortcutIdentity -Path $path
    Write-Host "Shortcut created: $path"
}
