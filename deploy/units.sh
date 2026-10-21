# shellcheck shell=bash
# SUN-HIGHTECH: systemd unitlari va root skriptlarini o'rnatish — deploy/sozla.sh va yangilash.sh "source" qiladi.
#   sun_install_units <deploy papkasi> <APP> <foydalanuvchi>
# Qiladi: unitlar (yo'l APP ga almashtiriladi) -> /etc/systemd/system, root skriptlari -> /usr/local/sbin (root:root),
# sun_health uchun sudoers, daemon-reload, timerlar enable + RESTART (OnCalendar qayta hisoblansin, POYDEVOR 7.5).
# Servislarning o'zini (sun-operator ...) qayta ishga tushirmaydi — buni chaqiruvchi o'zi hal qiladi.

SUN_UNITS="sun-operator sun-dialer sun-wss sun-health sun-watchdog sun-tozalash sun-backup"
SUN_TIMERS="sun-health sun-watchdog sun-tozalash sun-backup"

sun_install_units() {
  local dir="$1" app="$2" user="$3" s t systemctl_bin
  for s in $SUN_UNITS; do
    sed "s|/opt/sunhightech|$app|g" "$dir/$s.service" > "/etc/systemd/system/$s.service"
    if [ -f "$dir/$s.timer" ]; then
      sed "s|/opt/sunhightech|$app|g" "$dir/$s.timer" > "/etc/systemd/system/$s.timer"
    fi
  done
  # Root ishlatadigan skriptlar — root:root nusxa (sunop o'zgartira oladigan kodni root ishlatmasin)
  install -o root -g root -m 755 "$dir/sun-watchdog.sh" /usr/local/sbin/sun-watchdog
  install -o root -g root -m 755 "$dir/sun-backup.sh" /usr/local/sbin/sun-backup
  # sun_health.py (sunop) faqat botni qayta ishga tushira oladi — boshqa hech narsa
  systemctl_bin="$(command -v systemctl)"
  cat > /etc/sudoers.d/sun-health.tmp <<EOF
# SUN-HIGHTECH: sun_health.py ($user) bot qotib qolsa uni qayta ishga tushiradi (faqat shu ikki buyruq)
$user ALL=(root) NOPASSWD: $systemctl_bin restart --no-block sun-operator, $systemctl_bin kill --signal=SIGKILL sun-operator
EOF
  if visudo -cf /etc/sudoers.d/sun-health.tmp >/dev/null 2>&1; then
    install -o root -g root -m 440 /etc/sudoers.d/sun-health.tmp /etc/sudoers.d/sun-health
  else
    echo "  ⚠ sudoers fayli yaroqsiz — sun_health restart qila olmaydi"
  fi
  rm -f /etc/sudoers.d/sun-health.tmp
  systemctl daemon-reload
  for t in $SUN_TIMERS; do
    systemctl enable "$t.timer" >/dev/null 2>&1 || true
    systemctl restart "$t.timer"
  done
}
