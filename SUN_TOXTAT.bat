@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Sun HighTech - to'xtatish
echo  Sun HighTech (WSL) servislari to'xtatilmoqda va avtomatik ishga tushishi o'chirilmoqda...
wsl.exe -u root -e bash -c "echo '== oldin:'; for s in sun-wss sun-operator sun-dialer; do printf '  %%-14s %%s / %%s\n' $s $(systemctl is-active $s 2>/dev/null) $(systemctl is-enabled $s 2>/dev/null); done; systemctl disable --now sun-wss sun-operator sun-dialer >/dev/null 2>&1; pkill -f '[s]un_(wss|operator|dialer)\.py' 2>/dev/null; sleep 1; echo '== keyin:'; for s in sun-wss sun-operator sun-dialer; do printf '  %%-14s %%s / %%s\n' $s $(systemctl is-active $s 2>/dev/null) $(systemctl is-enabled $s 2>/dev/null); done; pgrep -af '[s]un_(wss|operator|dialer)\.py' || echo '  Sun jarayonlari ishlamayapti'" > "%~dp0sun_toxtat_natija.txt" 2>&1
type "%~dp0sun_toxtat_natija.txt"
echo.
echo  Tayyor. Qayta yoqish kerak bo'lsa (WSL ichida):  sudo systemctl enable --now sun-wss sun-operator
pause
