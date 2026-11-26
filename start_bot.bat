@echo off
REM ============================================================
REM  FootBot v1.0.0 - demarrage de la boucle autonome 24/7
REM  Double-cliquez ce fichier (ou lancez-le depuis un planificateur)
REM ============================================================
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERREUR] Python introuvable dans le PATH. Installez Python 3.10+ puis relancez.
  pause
  exit /b 1
)

if not exist "config.json" (
  echo [ERREUR] config.json manquant. Copiez config.example.json vers config.json et renseignez le token Telegram.
  pause
  exit /b 1
)

if not exist "venv\Scripts\python.exe" (
  echo [INFO] Aucun venv detecte - utilisation du Python systeme.
  set "PY=python"
) else (
  set "PY=venv\Scripts\python.exe"
)

echo [INFO] Demarrage de FootBot... (Ctrl+C pour arreter, logs dans logs\footbot.log)
%PY% main.py run
echo.
echo [INFO] FootBot arrete (code %errorlevel%).
pause
