@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  echo Avval 1_SOZLASH.bat ni ishga tushiring
  pause
  exit /b 1
)
venv\Scripts\python odoo_tekshir.py --sinov
pause
