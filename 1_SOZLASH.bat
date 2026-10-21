@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title KUMUSH NUR AI operator - sozlash
if exist venv\Scripts\python.exe goto deps
set "PY="
for %%v in (3.12 3.11 3.13 3.10 3.14) do (
  if not defined PY (
    py -%%v -c "import sys" >nul 2>&1 && set "PY=py -%%v"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo Python 3.10 yoki yangisi topilmadi - python.org dan o'rnating.
  pause
  exit /b 1
)
echo Python: %PY%
%PY% -m venv venv
if errorlevel 1 (
  echo venv yaratilmadi
  pause
  exit /b 1
)
:deps
echo Kutubxonalar o'rnatilmoqda, 1-2 daqiqa...
venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt && goto setup
echo To'liq ro'yxat o'rnatilmadi - asosiylari o'rnatilmoqda...
venv\Scripts\python -m pip install -q --disable-pip-version-check google-genai==2.20.0 python-dotenv aiohttp "httpx[http2]"
venv\Scripts\python -m pip install -q --disable-pip-version-check numpy soxr==1.0.0 >nul 2>&1 || echo numpy/soxr o'rnatilmadi - VoiceLab tekshiruvi ishlamaydi
:setup
venv\Scripts\python sozlash_windows.py
pause
