@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%PY%" goto start
set "PY=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%PY%" goto start
set "PY=python"
:start
chcp 65001 >nul
"%PY%" -X utf8 "%~dp0app\rubric.py" %*
if errorlevel 1 (
  echo RUBRIC could not start. See app\guide.md.
  pause
  exit /b 1
)
endlocal
