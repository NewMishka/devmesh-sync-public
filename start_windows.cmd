@echo off
chcp 65001 >nul
where py >nul 2>&1
if not errorlevel 1 (
  py -3 "%~dp0codex_sync.py" %*
) else (
  python "%~dp0codex_sync.py" %*
)
if errorlevel 1 pause
