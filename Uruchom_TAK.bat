@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [TAK] Tworzenie lokalnego srodowiska Python (.venv) bez uprawnien administratora...
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 (
        echo [BLAD] Nie znaleziono Pythona 3.12+. Zainstaluj Python lub uzyj paczki portable TAK.exe.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
    ".venv\Scripts\python.exe" -m pip install -e . --quiet
)

".venv\Scripts\python.exe" -m tak.launcher
endlocal
