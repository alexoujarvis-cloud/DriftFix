@echo off
rem Lance DriftFix avec la fenetre (double-clic).
cd /d "%~dp0"
set PYEXE=
for %%P in ("%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe") do if exist %%P set PYEXE=%%P
if not defined PYEXE (
  where python >nul 2>&1 && set PYEXE=python
)
if not defined PYEXE (
  echo Python 3 est introuvable sur ce PC.
  echo Installe-le depuis https://www.python.org/downloads/ puis relance ce fichier.
  pause
  exit /b 1
)
"%PYEXE%" driftfix.py %*
if errorlevel 1 pause
