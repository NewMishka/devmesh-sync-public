@echo off
if not exist "%~dp0DevMeshSync.exe" exit /b 1
start "" "%~dp0DevMeshSync.exe" --setup-webdav
