@echo off
REM ---------------------------------------------------------------------------
REM Terrain3D — construction de l'executable Windows (PyInstaller)
REM A lancer depuis la racine du depot, avec le venv deja cree :
REM     python -m venv .venv
REM     .venv\Scripts\python -m pip install -r packaging\requirements.txt
REM     packaging\build_exe.bat
REM Resultat : dist\Terrain3D\Terrain3D.exe (+ dossier _internal)
REM
REM Toute la configuration vit dans Terrain3D.spec (versionne) : ce script ne
REM fait que l'executer, pour qu'une construction locale et une construction CI
REM produisent exactement le meme resultat.
REM ---------------------------------------------------------------------------

setlocal

if not exist ".venv\Scripts\python.exe" (
  echo ERREUR: .venv introuvable. Creez-le d'abord :
  echo     python -m venv .venv
  echo     .venv\Scripts\python -m pip install -r packaging\requirements.txt
  exit /b 1
)

if not exist "Terrain3D.spec" (
  echo ERREUR: Terrain3D.spec introuvable. Lancez ce script depuis la racine du depot.
  exit /b 1
)

".venv\Scripts\python.exe" -m PyInstaller --noconfirm Terrain3D.spec
if errorlevel 1 (
  echo.
  echo Construction echouee.
  exit /b 1
)

echo.
echo Termine. Executable : dist\Terrain3D\Terrain3D.exe
