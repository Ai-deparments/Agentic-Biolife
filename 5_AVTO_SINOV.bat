@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title SUN-HIGHTECH AI operator - avtomatik sinov
if not exist venv\Scripts\python.exe (
  echo Avval 1_SOZLASH.bat ni ishga tushiring
  pause
  exit /b 1
)
echo AI "mijoz" bot bilan 7 xil vaziyatda gaplashadi: uy, viloyat, biznes, davlat, chiquvchi, noto'g'ri raqam, rus tili.
echo Odoo'ga hech narsa yozilmaydi. 5-10 daqiqa. To'xtatish: Ctrl+C
echo.
venv\Scripts\python sun_avto_sinov.py %*
pause
