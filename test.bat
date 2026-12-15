@echo off
setlocal
set "PYTHON=python"
where py >nul 2>nul && py -3 -c "import sys" >nul 2>nul && set "PYTHON=py -3"

REM A .venv carried over from another machine/OS points at an interpreter this one cannot reach.
if exist ".venv" if not exist ".venv\Scripts\python.exe" rmdir /s /q ".venv"

where uv >nul 2>nul
if %errorlevel% equ 0 (
    uv sync --locked --group dev
    uv run pytest tests/ -v --cov=focus --cov-report=term-missing %*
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
    .venv\Scripts\python -m pytest tests/ -v --cov=focus --cov-report=term-missing %*
)
