@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo No se encontro Python. Instala Python 3 desde https://www.python.org/downloads/ ^(marca "Add to PATH"^) y vuelve a abrir este archivo.
  pause
  exit /b 1
)
python -c "import numpy, PIL, mss, pyaudiowpatch" >nul 2>nul
if errorlevel 1 (
  echo Instalando lo necesario ^(solo la primera vez, ~30 segundos^)...
  python -m pip install --user --disable-pip-version-check -q -r requirements.txt
  if errorlevel 1 ( echo Fallo la instalacion. & pause & exit /b 1 )
)
where pythonw >nul 2>nul
if errorlevel 1 ( start "" python contador_cofres.py ) else ( start "" pythonw contador_cofres.py )
