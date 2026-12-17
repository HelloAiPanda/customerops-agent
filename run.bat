@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] 未找到 python，请先安装 Python 3.10+ 并加入 PATH。
  pause
  exit /b 1
)

if "%~1"=="" (
  set "PORT=8123"
) else (
  set "PORT=%~1"
)

echo ============================================================
echo   CX Sentinel - Customer Service Analysis Agent
echo   http://127.0.0.1:%PORT%
echo   Ctrl+C to stop
echo ============================================================
python -m app.cli serve --port %PORT% --open
if errorlevel 1 pause
