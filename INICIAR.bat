@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe py -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt
if not defined AVIARIO_SECRET set AVIARIO_SECRET=local-development-change-this-secret-2026
python -c "import app; app.init_db()"
python -m flask --app app run --host 0.0.0.0
