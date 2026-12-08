#!/usr/bin/env bash
# BIOLIFE SIP kuzatuvchisi (root, har daqiqa, biolife-watchdog.timer). O'rnatilgan joyi: /usr/local/sbin/biolife-watchdog
# (root:root 0755 — biolife o'zgartira olmaydi; deploy/biolife/install.sh qo'yadi).
#
# Kumush'ning kumush-watchdog.sh (u esa Sun'ning deploy/sun-watchdog.sh) naqshi, UMUMIY serverga moslangan:
#   - faqat biolife-in registratsiyasiga qaraydi (Sun, Adamari va Kumush'nikiga tegmaydi);
#   - HECH QACHON "systemctl restart asterisk" qilmaydi: restart Sun, Adamari va Kumush qo'ng'iroqlari va registratsiyalarini ham
#     uzadi. Bitta kompaniya liniyasi uchun butun xostni qayta yuklash yo'q — faqat o'z registratsiyasini qayta yuboradi
#     va odamga xabar beradi.
#
#   1) /run/biolife-watchdog/registrations (root:biolife 0640) — biolife_health.py (biolife, Asterisk CLI'ga kira
#      olmaydi) uchun: 1-qator "cli=ok" yoki "cli=xato", keyin faqat "biolife-in/..." qatorlari (parolsiz)
#   2) registratsiya 3 daqiqa ketma-ket "Registered" emas -> asterisk -rx "pjsip send register biolife-in"
#      (faqat bizning registratsiya; 15 daqiqada ko'pi bilan bir marta)
#   3) sabab messages.log'dan: 401/403 (login/parol — odam kerak) -> Telegram crit (30 daqiqada bir);
#      408 / javob yo'q -> faqat jurnal (biolife_health 270 s dan keyin "ro'yxatdan o'tmagan" crit beradi)
# IP-auth rejimida (pjsip_biolife.conf da type=registration yo'q) faqat 1-band (CLI holati) yoziladi.
#
# journal shovqini: unit'da LogLevelMax=notice; muhim qatorlar "<5>" (notice) bilan, qolgani tashlanadi.
set -euo pipefail

APP="${BIOLIFE_APP:-/opt/biolife}"
ST="${BIOLIFE_WATCHDOG_STATE:-/run/biolife-watchdog}"
PJSIP="${BIOLIFE_PJSIP_CONF:-/etc/asterisk/pjsip_biolife.conf}"
ASTERISK="${ASTERISK_BIN:-asterisk}"
U="${BIOLIFE_USER:-biolife}"
NAME=biolife-in
LIMIT=3                 # registratsiya: ketma-ket xato daqiqalar
REREG_COOLDOWN=900      # "pjsip send register" oralig'i, s
NOW="$(date +%s)"

umask 027
mkdir -p "$ST"
chmod 750 "$ST"
chgrp "$U" "$ST" 2>/dev/null || true             # registrations faylini faqat biolife (health) o'qiydi

say()  { echo "<5>biolife-watchdog: $*"; }       # notice — journal'ga tushadi
info() { echo "biolife-watchdog: $*"; }          # info — LogLevelMax=notice tashlaydi
get()  { cat "$ST/$1" 2>/dev/null || echo "${2:-0}"; }
put()  { echo "$2" > "$ST/$1"; }
ast()  { timeout 10 "$ASTERISK" -rx "$1" 2>/dev/null || true; }

alert() {   # alert <kalit> <daraja> <interval_s> <matn>
  local py="$APP/venv/bin/python"
  [ -x "$py" ] || { say "alert yuborilmadi (venv yo'q): $4"; return 0; }
  # biolife sifatida: root biolife yoza oladigan venv/kodni ishlatmasin; data/events.jsonl egasi ham biolife qoladi
  if ! id -u "$U" >/dev/null 2>&1 || ! command -v runuser >/dev/null 2>&1; then
    say "alert yuborilmadi ($U/runuser yo'q): $4"
    return 0
  fi
  ( cd "$APP" && timeout 25 runuser -u "$U" -- "$py" -c '
import sys, threading
sys.path.insert(0, sys.argv[1])
from sunop import alert
alert.send(sys.argv[2], sys.argv[5], sys.argv[3], interval=float(sys.argv[4]))
for t in threading.enumerate():
    if t is not threading.main_thread():
        t.join(20)
' "$APP" "$1" "$2" "$3" "$4" ) >/dev/null 2>&1 || say "alert yuborilmadi: $4"
}

REGS="$(ast "pjsip show registrations")"

# biolife_health.py uchun: faqat bizning qatorlar, parolsiz
{
  if [ -n "$REGS" ]; then echo "cli=ok"; else echo "cli=xato"; fi
  printf '%s\n' "$REGS" | grep -E "^[[:space:]]*${NAME}/" || true
} > "$ST/registrations.tmp"
chgrp "$U" "$ST/registrations.tmp" 2>/dev/null || true
chmod 640 "$ST/registrations.tmp"
mv -f "$ST/registrations.tmp" "$ST/registrations"

# IP-auth rejimi yoki SIP hali sozlanmagan: registratsiya yo'q — kuzatadigan narsa yo'q
if ! grep -qE '^type=registration' "$PJSIP" 2>/dev/null; then
  info "pjsip_biolife.conf da registratsiya yo'q (IP-auth yoki sozlanmagan) — faqat CLI holati yozildi"
  exit 0
fi
[ -n "$REGS" ] || { info "Asterisk CLI javob bermadi — biolife_health xabar beradi"; exit 0; }

line="$(printf '%s\n' "$REGS" | awk -v n="$NAME" '$1 ~ ("^" n "/") {print; exit}')"
if printf '%s\n' "$line" | grep -qE '[[:space:]]Registered([[:space:]]|$)'; then
  if [ "$(get reg_fails)" != 0 ]; then
    say "tiklandi: $NAME Registered"
  fi
  put reg_fails 0
  exit 0
fi

FAILS=$(( $(get reg_fails) + 1 ))
put reg_fails "$FAILS"
if [ "$FAILS" -lt "$LIMIT" ]; then
  info "kuzatuv: $NAME Registered emas ($FAILS/$LIMIT)"
  exit 0
fi

# Sabab: messages.log oxiridagi bizning client_uri bo'yicha ENG OXIRGI registratsiya xatosi
AUTH_RE="'(401|403)'|Unauthorized|Forbidden|uthenticat"
cause_text() {
  local log="" u last
  for f in ${BIOLIFE_ASTERISK_LOG:-/var/log/asterisk/messages.log /var/log/asterisk/messages}; do
    [ -r "$f" ] && { log="$f"; break; }
  done
  [ -n "$log" ] || { echo "sabab: messages.log topilmadi"; return 0; }
  u="$(grep -E '^client_uri=' "$PJSIP" 2>/dev/null | head -n1 | sed 's/^client_uri=//' || true)"
  [ -n "$u" ] || { echo "sabab: client_uri topilmadi"; return 0; }
  last="$(tail -n 3000 "$log" 2>/dev/null | grep -F -e "$u" | grep -E "No response received|$AUTH_RE" | tail -n1 || true)"
  if printf '%s\n' "$last" | grep -qE "$AUTH_RE"; then
    echo "sabab: login/parol rad etildi (401/403) — SIP_IN_USER / SIP_IN_AUTH_USER / SIP_IN_PASS va utel akkauntini tekshiring (SAVOLLAR T2)"
  elif [ -n "$last" ]; then
    echo "sabab: softswitch javob bermayapti (408 No response) — tarmoq yoki utel (server IP ruxsat etilganmi? SAVOLLAR T6)"
  else
    echo "sabab: messages.log'da aniqlanmadi"
  fi
}
CAUSE="$(cause_text)"

LAST="$(get last_rereg)"
if [ $(( NOW - LAST )) -ge "$REREG_COOLDOWN" ]; then
  ast "pjsip send register $NAME" >/dev/null
  put last_rereg "$NOW"
  say "$NAME $FAILS daqiqa Registered emas; $CAUSE — pjsip send register $NAME (Asterisk restart QILINMAYDI)"
else
  info "$NAME $FAILS daqiqa Registered emas; $CAUSE (qayta registratsiya cooldown)"
fi
if printf '%s' "$CAUSE" | grep -q "401/403"; then
  alert sip_auth crit 1800 "SIP $NAME (utel) ro'yxatdan o'tmayapti. $CAUSE. Umumiy server: Asterisk restart qilinmaydi."
fi
exit 0
