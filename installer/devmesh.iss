#define MyAppName "DevMesh Sync"
#define MyVersion "0.6.12"
#define MyAppExe "DevMeshSync.exe"
[Setup]
AppId={{7B7DE011-851F-4F3B-9ED3-B7CE571FF161}
AppName={#MyAppName}
AppVersion={#MyVersion}
AppPublisher=DevMesh Sync
DefaultDirName={localappdata}\Programs\DevMesh Sync
DefaultGroupName=DevMesh Sync
OutputDir=..\dist\installers
OutputBaseFilename=DevMeshSync-Setup-{#MyVersion}-win-x64
Compression=lzma2/ultra64
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
UninstallDisplayIcon={app}\DevMeshSync.exe
DisableProgramGroupPage=yes
WizardStyle=modern
SetupIconFile=devmesh.ico

[Files]
Source: "..\dist\DevMeshSync\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "configure-webdav.cmd"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\DevMesh Sync"; Filename: "{app}\DevMeshSync.exe"; WorkingDir: "{app}"; IconFilename: "{app}\DevMeshSync.exe"; AppUserModelID: "DevMesh.DevMeshSync"
Name: "{autoprograms}\DevMesh Sync — настройка WebDAV"; Filename: "{app}\DevMeshSync.exe"; Parameters: "--setup-webdav"; WorkingDir: "{app}"; IconFilename: "{app}\DevMeshSync.exe"; AppUserModelID: "DevMesh.DevMeshSync"
Name: "{autodesktop}\DevMesh Sync"; Filename: "{app}\DevMeshSync.exe"; WorkingDir: "{app}"; Tasks: desktopicon; IconFilename: "{app}\DevMeshSync.exe"; AppUserModelID: "DevMesh.DevMeshSync"

[Tasks]
Name: desktopicon; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Дополнительные ярлыки:"; Flags: checkedonce

[Run]
Filename: "{app}\tools\rclone.exe"; Parameters: "version"; Flags: runhidden waituntilterminated; StatusMsg: "Проверяем rclone..."
Filename: "{app}\DevMeshCLI.exe"; Parameters: "--help"; Flags: runhidden waituntilterminated; StatusMsg: "Проверяем компоненты..."
Filename: "{app}\DevMeshSync.exe"; Description: "Запустить DevMesh Sync"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN CodexKeeneticSync /F"; Flags: runhidden; RunOnceId: "DevMeshTimerCleanup"
