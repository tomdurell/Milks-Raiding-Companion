@echo off
cd /d "%~dp0"
if not exist deathwish.py (
  echo Extract the whole zip to a folder first, then run this from there.
  pause
  exit /b
)
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY python -c "" >nul 2>nul && set "PY=python"
if not defined PY (
  echo Python is not installed. Get it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b
)
%PY% -c "import tkinter" 2>nul || (
  echo This Python has no window support. Reinstall it from https://www.python.org/downloads/ with "tcl/tk" ticked.
  pause
  exit /b
)
%PY% -c "import sys,subprocess,os;w=os.path.join(os.path.dirname(sys.executable),'pythonw.exe');subprocess.Popen([w if os.path.exists(w) else sys.executable,'deathwish.py'])"
