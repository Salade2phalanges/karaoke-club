@echo off
rem Karaoke Club: start the server (Windows)
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
python server.py
pause
