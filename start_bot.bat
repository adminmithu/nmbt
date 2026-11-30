@echo off
cd /d "%~dp0"
if not exist ".venv" (
    echo Creating virtual environment...
    python -m venv .venv
)
call ".venv\Scripts\activate.bat"
echo Installing dependencies...
pip install -r requirements.txt
echo Running unit tests...
python -m unittest test_bot.py -v

:run_bot
echo Starting MK Network Telegram Bot...
python app.py
echo Bot stopped/crashed at %date% %time%. Auto-restarting in 5 seconds... (Press Ctrl+C to stop)
timeout /t 5 /nobreak >nul
goto run_bot
