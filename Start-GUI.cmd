@echo off
setlocal
cd /d "%~dp0"
set "CHECK=import sys,PyQt5.QtWidgets;sys.exit(0 if sys.version_info[:2]==(3,12) else 1)"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -B -c "%CHECK%" >nul 2>nul
  if not errorlevel 1 goto local
)
py.exe -3.12 -B -c "%CHECK%" >nul 2>nul
if not errorlevel 1 goto launcher
if exist "..\Adaptive_Swarm_v4.0\.venv\Scripts\python.exe" (
  "..\Adaptive_Swarm_v4.0\.venv\Scripts\python.exe" -B -c "%CHECK%" >nul 2>nul
  if not errorlevel 1 goto previous
)
python.exe -B -c "%CHECK%" >nul 2>nul
if not errorlevel 1 goto global
echo Python 3.12 with PyQt5 is required. See README.md, section 2.
pause
exit /b 1
:local
".venv\Scripts\python.exe" -B gui.py
goto done
:previous
"..\Adaptive_Swarm_v4.0\.venv\Scripts\python.exe" -B gui.py
goto done
:launcher
py.exe -3.12 -B gui.py
goto done
:global
python.exe -B gui.py
:done
if errorlevel 1 (
  pause
  exit /b 1
)
exit /b 0
