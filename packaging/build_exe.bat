@echo off
REM ---------------------------------------------------------------------------
REM Terrain3D — construction de l'executable Windows (PyInstaller)
REM A lancer depuis la racine du depot, avec le venv deja cree :
REM     python -m venv .venv
REM     .venv\Scripts\python -m pip install -r packaging\requirements.txt
REM     packaging\build_exe.bat
REM Resultat : dist\Terrain3D\Terrain3D.exe (+ dossier _internal)
REM ---------------------------------------------------------------------------

set VENV=.venv\Scripts

"%VENV%\pyinstaller.exe" --noconfirm --windowed --name Terrain3D ^
  --add-data "viewer_template.html;." ^
  --add-data "vendor\three.min.js;vendor" ^
  --add-data ".venv\Lib\site-packages\pyogrio.libs;pyogrio.libs" ^
  --hidden-import lazrs ^
  --hidden-import tkintermapview ^
  --hidden-import pyogrio ^
  --collect-all pyogrio ^
  app.py

echo.
echo Termine. Executable : dist\Terrain3D\Terrain3D.exe
