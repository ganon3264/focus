@echo off
setlocal
if "%FOCUS_HOST%"=="" set FOCUS_HOST=127.0.0.1
if "%FOCUS_PORT%"=="" set FOCUS_PORT=8000

set "PYTHON=python"
where py >nul 2>nul && py -3 -c "import sys" >nul 2>nul && set "PYTHON=py -3"

if not exist ".git" goto :updated
choice /c yn /n /t 3 /d n /m "Update from git? [y/N] "
if errorlevel 2 goto :updated
git checkout --quiet master || goto :updated
git pull --ff-only || echo Update skipped - local changes or no upstream.
:updated

%PYTHON% vendor-sync.py --check || %PYTHON% vendor-sync.py
bin\tailwindcss-windows-x64.exe -i static\tailwind-input.css -o static\tailwind.css --minify

REM A .venv carried over from another machine/OS points at an interpreter this one cannot reach.
if exist ".venv" if not exist ".venv\Scripts\python.exe" rmdir /s /q ".venv"

where uv >nul 2>nul
if %errorlevel% equ 0 (
    uv run python main.py --host=%FOCUS_HOST% --port=%FOCUS_PORT%
) else (
    echo UV not found, using regular python venv.
    %PYTHON% -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)" 2>nul
    if errorlevel 1 (
        echo Error: Focus needs Python 3.11 or newer. Download it from https://www.python.org/downloads/
        echo and tick "Add python.exe to PATH" during setup.
        exit /b 1
    )
    REM A venv uv created has no pip, so it cannot be installed into.
    if not exist ".venv\Scripts\pip.exe" %PYTHON% -m venv --clear .venv
    .venv\Scripts\python venv-stamp.py
    if errorlevel 1 (
        .venv\Scripts\python -m pip install --require-hashes -r requirements.lock.txt
        if errorlevel 1 (
            echo Error: dependency install failed.
            exit /b 1
        )
        .venv\Scripts\python -m pip install -e . --no-deps
        if errorlevel 1 (
            echo Error: Could not install Focus.
            exit /b 1
        )
        .venv\Scripts\python venv-stamp.py --write
    )
    .venv\Scripts\python main.py --host=%FOCUS_HOST% --port=%FOCUS_PORT%
)
