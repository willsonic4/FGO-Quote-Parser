@echo off
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    set "PY=python"
)

%PY% -c "import requests" >nul 2>nul
if %errorlevel% neq 0 (
    echo Installing required package: requests...
    %PY% -m pip install requests
)

%PY% fgo_quotes_web.py
if %errorlevel% neq 0 pause
