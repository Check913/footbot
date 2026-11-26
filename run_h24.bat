@echo off
rem FootBot watchdog : relance le bot s'il quitte/crash. Log dans logs\watchdog.log
cd /d C:\Users\check\footbot
:loop
echo [%date% %time%] demarrage FootBot >> logs\watchdog.log 2>nul
python main.py run >> logs\bot_h24.log 2>&1
echo [%date% %time%] FootBot quitte code=%errorlevel%, redemarrage dans 30s >> logs\watchdog.log 2>nul
timeout /t 30 /nobreak >nul
goto loop
