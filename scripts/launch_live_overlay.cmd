@echo off
setlocal
set OPENBLAS_NUM_THREADS=1
set OMP_NUM_THREADS=1
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
for %%I in ("%~dp0..") do set "APP_ROOT=%%~fI"
cd /d "%APP_ROOT%"
set "PY_EXE="
if exist "%APP_ROOT%\.venv\Scripts\pythonw.exe" (
    set "PY_EXE=%APP_ROOT%\.venv\Scripts\pythonw.exe"
) else if exist "%APP_ROOT%\python-embed\pythonw.exe" (
    set "PY_EXE=%APP_ROOT%\python-embed\pythonw.exe"
) else (
    set "PY_EXE=pythonw"
)
if exist "%APP_ROOT%\python-embed\tcl\tcl8.6" set "TCL_LIBRARY=%APP_ROOT%\python-embed\tcl\tcl8.6"
if exist "%APP_ROOT%\python-embed\tcl\tk8.6" set "TK_LIBRARY=%APP_ROOT%\python-embed\tcl\tk8.6"
start "" "%PY_EXE%" "%APP_ROOT%\scripts\run_overlay_v2.py" --mode live --no-prompt
endlocal
