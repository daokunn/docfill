@echo off
setlocal
REM ============================================================
REM  DocFill launcher - all cache and deps live on D drive
REM ============================================================
set "PROJ=%~dp0"
set "VENV=%PROJ%.venv\Scripts\python.exe"
set "CACHE=%PROJ%.cache"
set "PIP_CACHE_DIR=%CACHE%\pip"
set "TMP=%CACHE%\tmp"
set "TEMP=%CACHE%\tmp"
set "TMPDIR=%CACHE%\tmp"

if not exist "%CACHE%\pip" mkdir "%CACHE%\pip"
if not exist "%CACHE%\tmp" mkdir "%CACHE%\tmp"

if not exist "%VENV%" (
    echo Creating virtual environment on D drive...
    python -m venv "%PROJ%.venv"
    "%VENV%" -m pip install -r "%PROJ%requirements.txt" lxml -i https://mirrors.cloud.tencent.com/pypi/simple/ --trusted-host mirrors.cloud.tencent.com --timeout 120 --retries 8
)

cd /d "%PROJ%"
"%VENV%" main.py
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [ERROR] Program exited with code %RC%. Please screenshot this window.
    pause
)
endlocal
