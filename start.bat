@echo off
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  py -m venv .venv
)
call .venv\Scripts\activate
echo Installing requirements (first time takes 1-2 minutes)...
pip install -q -r requirements.txt
echo.
echo Starting server. Open http://localhost:8000 in your browser.
python run.py
pause
