#!/usr/bin/env bash
# SUN-HIGHTECH SIP watchdog (POYDEVOR 3.2) — faqat sun-in / sun-out registratsiyalari (Adamari'nikiga tegmaydi).
# Har daqiqa (sun-watchdog.timer, OnCalendar=*:*:00), root. Holat: /run/sun-watchdog (tmpfs, boot'da tozalanadi).
# O'rnatilgan joyi: /usr/local/sbin/sun-watchdog (root:root 0755 — sunop o'zgartira olmaydi; deploy/sozla.sh qo'yadi).
#
#   registratsiya "Registered" emas 3 daqiqa ketma-ket  YOKI  contact "Unavail" 2 daqiqa ketma-ket
#     -> 1-qadam: asterisk -rx "pjsip send register <nom>" (Asterisk'ni restart qilmasdan qayta urinish)
#     -> keyingi daqiqada ham xato: faol qo'ng'iroq yo'q (core show channels count = 0) va oxirgi restartdan
#        900 s o'tgan bo'lsa — systemctl restart asterisk + Telegram alert
#   Sabab messages.log'dan ajratiladi: 408 "No response received" (provayder/tarmoq — restart kamdan-kam yordam
#   beradi) yoki 401/403 (login/parol — restart QILINMAYDI, odam kerak). Cooldown ichida ham alert ketadi.
#
# journal shovqini: unit'da LogLevelMax=notice; muhim qatorlar "<5>" (notice) bilan, qolgani tashlanadi.
set -euo pipefail

APP="${SUN_APP:-/opt/sunhightech}"
ST="${SUN_WATCHDOG_STATE:-/run/sun-watchdog}"
PJSIP_SUN="${SUN_PJSIP_CONF:-/etc/asterisk/pjsip_sun.conf}"
ASTERISK="${ASTERISK_BIN:-asterisk}"
SYSTEMCTL="${SYSTEMCTL_BIN:-systemctl}"
LIMIT=3                 # registratsiya: ketma-ket xato daqiqalar
CONTACT_LIMIT=2         # qualify (OPTIONS) Unavail: ketma-ket daqiqalar
COOLDOWN=900            # restartlar orasidagi eng kam vaqt, s
NOW="$(date +%s)"

mkdir -p "$ST"
chmod 755 "$ST"                 # registrations faylini sun_health.py (sunop) o'qiydi

say()  { echo "<5>sun-watchdog: $*"; }          # notice — journal'ga tushadi
info() { echo "sun-watchdog: $*"; }             # info — LogLevelMax=notice tashlaydi
get()  { cat "$ST/$1" 2>/dev/null || echo "${2:-0}"; }
put()  { echo "$2" > "$ST/$1"; }
ast()  { timeout 10 "$ASTERISK" -rx "$1" 2>/dev/null || true; }

alert() {   # alert <kalit> <daraja> <interval_s> <matn>
  local py="$APP/venv/bin/python"
  [ -x "$py" ] || { say "alert yuborilmadi (venv yo'q): $4"; return 0; }
  # sunop sifatida: root sunop yoza oladigan venv/kodni ishlatmasin; data/events.jsonl egasi ham sunop qoladi
  if ! id -u sunop >/dev/null 2>&1 || ! command -v runuser >/dev/null 2>&1; then
    say "alert yuborilmadi (sunop/runuser yo'q): $4"
    return 0
  fi
  ( cd "$APP" && timeout 25 runuser -u sunop -- "$py" -c '
import sys, threading
sys.path.insert(0, sys.argv[1])
from sunop import alert
alert.send(sys.argv[2], sys.argv[5], sys.argv[3], interval=float(sys.argv[4]))
for t in threading.enumerate():
    if t is not threading.main_thread():
        t.join(20)
' "$APP" "$1" "$2" "$3" "$4" ) >/dev/null 2>&1 || say "alert yuborilmadi: $4"
}

# Qaysi registratsiyalar bizniki: pjsip_sun.conf dagi [sun-in] / [sun-out] (type=registration)
NAMES=""
for n in sun-in sun-out; do
  grep -q "^\[$n\]" "$PJSIP_SUN" 2>/dev/null && NAMES="$NAMES $n"
done
NAMES="${SUN_WATCHDOG_NAMES:-$NAMES}"
if [ -z "${NAMES// /}" ]; then
  info "pjsip_sun.conf da sun-in/sun-out yo'q — tekshiriladigan narsa yo'q"
  exit 0
fi

# Sabab: messages.log oxiridagi shu liniyalar (client_uri) bo'yicha ENG OXIRGI registratsiya xatosi hal qiladi —
# 408 "No response received" (vaqtinchalik) yoki 401/403 (doimiy). Eski 403 qatori abadiy restartni to'smasin.
AUTH_RE="'(401|403)'|Unauthorized|Forbidden|uthenticat"
cause_text() {
  local log="" u last n408 nauth tailtxt
  local pats=()
  for f in ${SUN_ASTERISK_LOG:-/var/log/asterisk/messages.log /var/log/asterisk/messages}; do
    [ -r "$f" ] && { log="$f"; break; }
  done
  [ -n "$log" ] || { echo "sabab: messages.log topilmadi"; return 0; }
  for u in $(grep -E '^client_uri=' "$PJSIP_SUN" 2>/dev/null | sed 's/^client_uri=//' || true); do
    pats+=(-e "$u")
  done
  [ "${#pats[@]}" -gt 0 ] || { echo "sabab: client_uri topilmadi"; return 0; }
  tailtxt="$(tail -n 3000 "$log" 2>/dev/null | grep -F "${pats[@]}" | grep -E "No response received|$AUTH_RE" || true)"
  last="$(printf '%s\n' "$tailtxt" | tail -n1)"
  n408="$(printf '%s\n' "$tailtxt" | grep -c "No response received" || true)"
  nauth="$(printf '%s\n' "$tailtxt" | grep -cE "$AUTH_RE" || true)"
  if printf '%s\n' "$last" | grep -qE "$AUTH_RE"; then
    echo "sabab: login/parol rad etildi (401/403, $nauth qator) — restart yordam bermaydi, SIP_IN_USER/SIP_IN_PASS va hisobni tekshiring"
  elif [ -n "$last" ]; then
    echo "sabab: provayder javob bermayapti (408 No response, $n408 qator) — provayder/tarmoq muammosi, restart kamdan-kam yordam beradi"
  else
    echo "sabab: messages.log'da aniqlanmadi"
  fi
}

REGS="$(ast "pjsip show registrations")"
CONTACTS="$(ast "pjsip show contacts")"

# sun_health.py (sunop, Asterisk CLI'ga kira olmaydi) uchun: faqat bizning qatorlar, parolsiz
{
  if [ -n "$REGS" ]; then echo "cli=ok"; else echo "cli=xato"; fi
  printf '%s\n' "$REGS" | grep -E '^[[:space:]]*sun-(in|out)/' || true
} > "$ST/registrations.tmp"
chmod 644 "$ST/registrations.tmp"
mv -f "$ST/registrations.tmp" "$ST/registrations"

bad_reg=""
bad_contact=""
for n in $NAMES; do
  line="$(printf '%s\n' "$REGS" | awk -v n="$n" '$1 ~ ("^" n "/") {print; exit}')"
  if printf '%s\n' "$line" | grep -qE '[[:space:]]Registered([[:space:]]|$)'; then
    cline="$(printf '%s\n' "$CONTACTS" | awk -v n="$n" '$1 == "Contact:" && $2 ~ ("^" n "/") {print; exit}')"
    if printf '%s\n' "$cline" | grep -q "Unavail"; then
      bad_contact="$bad_contact $n"
    fi
  else
    bad_reg="$bad_reg $n"
  fi
done

bad_reg="${bad_reg# }"
bad_contact="${bad_contact# }"
if [ -n "$bad_reg" ]; then put reg_fails $(( $(get reg_fails) + 1 )); else put reg_fails 0; fi
if [ -n "$bad_contact" ]; then put contact_fails $(( $(get contact_fails) + 1 )); else put contact_fails 0; fi
REG_FAILS="$(get reg_fails)"
CONTACT_FAILS="$(get contact_fails)"

problem=""
targets=""
if [ "$REG_FAILS" -ge "$LIMIT" ]; then
  problem="registratsiya yo'q ($bad_reg) $REG_FAILS daqiqa ketma-ket"
  targets="$bad_reg"
elif [ "$CONTACT_FAILS" -ge "$CONTACT_LIMIT" ]; then
  problem="provayder OPTIONS'ga javob bermayapti (contact Unavail:$bad_contact) $CONTACT_FAILS daqiqa ketma-ket"
  targets="$bad_contact"
fi

if [ -z "$problem" ]; then
  if [ -n "$bad_reg$bad_contact" ]; then
    info "kuzatuv: reg $REG_FAILS/$LIMIT ($bad_reg), contact $CONTACT_FAILS/$CONTACT_LIMIT ($bad_contact)"
  fi
  if [ -f "$ST/tried_at" ]; then
    say "tiklandi"
    rm -f "$ST/tried_at"
  fi
  exit 0
fi

# 1-qadam: Asterisk'ni restart qilmasdan qayta registratsiya
if [ ! -f "$ST/tried_at" ]; then
  for n in $targets; do
    ast "pjsip send register $n" >/dev/null
  done
  put tried_at "$NOW"
  say "$problem — pjsip send register:$targets (keyingi daqiqada ham xato bo'lsa — restart)"
  exit 0
fi
if [ $(( NOW - $(get tried_at) )) -lt 50 ]; then
  exit 0
fi

CAUSE="$(cause_text)"
if [ -n "$bad_reg" ] && printf '%s' "$CAUSE" | grep -q "401/403"; then
  say "$problem; $CAUSE — restart qilinmaydi"
  alert sip_auth crit 1800 "SIP $bad_reg ro'yxatdan o'tmayapti. $CAUSE"
  exit 0
fi

CHANS="$(ast "core show channels count" | awk '/active channel/ {print $1; exit}')"
CHANS="${CHANS:-0}"                              # Asterisk javob bermasa — 0 (o'lgan, restart kerak)
if [ "$CHANS" -gt 0 ] 2>/dev/null; then
  say "$problem; faol kanal $CHANS — restart keyingi daqiqada (qo'ng'iroq uzilmasin)"
  exit 0
fi

LAST="$(get last_restart)"
if [ $(( NOW - LAST )) -lt "$COOLDOWN" ]; then
  say "$problem; $CAUSE; cooldown ($(( COOLDOWN - (NOW - LAST) )) s qoldi) — restart yo'q"
  alert sip_cooldown warn 900 "SIP muammo davom etyapti: $problem. $CAUSE. Restart cooldown ichida ($COOLDOWN s)."
  exit 0
fi

say "$problem; $CAUSE — systemctl restart asterisk"
"$SYSTEMCTL" restart asterisk || say "systemctl restart asterisk xato berdi"
put last_restart "$NOW"
put reg_fails 0
put contact_fails 0
rm -f "$ST/tried_at"
alert asterisk_restart warn 0 "Asterisk qayta ishga tushirildi (watchdog): $problem. $CAUSE"
