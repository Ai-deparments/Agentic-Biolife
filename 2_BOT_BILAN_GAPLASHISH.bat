@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title SUN-HIGHTECH AI operator - kiruvchi qo'ng'iroq sinovi
if not exist venv\Scripts\python.exe (
  echo Avval 1_SOZLASH.bat ni ishga tushiring
  pause
  exit /b 1
)
echo Siz - mijoz. Yozing va Enter bosing. Tugatish: /tugat
venv\Scripts\python sun_chat.py
pause
