@echo off
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(sys.version_info[:2] < (3, 9))" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 (
        python -c "import sys; sys.exit(sys.version_info[:2] < (3, 9))" >nul 2>nul
        if not errorlevel 1 set "PY=python"
    )
)
if not defined PY (
    echo Python 3.9+ was not found on PATH.
    echo Install Python from https://www.python.org/downloads/ and enable "Add Python to PATH".
    pause
    exit /b 1
)

%PY% -c "import requests" >nul 2>nul
if errorlevel 1 (
    echo Installing required package: requests...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Failed to install requests. Check your internet connection and pip permissions.
        pause
        exit /b 1
    )
    %PY% -c "import requests" >nul 2>nul
    if errorlevel 1 (
        echo requests installed but still cannot be imported.
        pause
        exit /b 1
    )
)

if "%PY%"=="py -3" (
    where pyw >nul 2>nul
    if not errorlevel 1 (
        start "" pyw -3 fgo_quotes_web.py
        exit /b 0
    )
)
for /f "delims=" %%P in ('%PY% -c "import sys; print(sys.executable)"') do (
    if exist "%%~dpPpythonw.exe" (
        start "" "%%~dpPpythonw.exe" fgo_quotes_web.py
        exit /b 0
    )
)
%PY% fgo_quotes_web.py
if errorlevel 1 pause
