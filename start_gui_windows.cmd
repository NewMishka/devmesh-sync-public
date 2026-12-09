@echo off
chcp 65001 >nul
if exist "%~dp0.venv\Scripts\python.exe" (
  "%~dp0.venv\Scripts\python.exe" "%~dp0gui.py"
) else (
  where py >nul 2>&1
  if not errorlevel 1 (
    py -3 "%~dp0gui.py"
  ) else (
    python "%~dp0gui.py"
  )
)
if errorlevel 1 pause
