#!/usr/bin/env bash
# Kod yoki .env o'zgargandan keyin:      sudo bash ~/sun_hightech/yangilash.sh
# Oxirgi yangilashni orqaga qaytarish:   sudo bash ~/sun_hightech/yangilash.sh orqaga
# (paket o'rnatmaydi — birinchi marta deploy/sozla.sh)
#
# Tartib: git toza? -> sinovlar -> zaxira (/root/zaxira/sun_<vaqt>) -> kod (rsync --delete) -> salom keshi (ESKI bot
# hali xizmat qilmoqda) -> unitlar -> Asterisk -> faol qo'ng'iroqlar tugashini kutish -> restart -> tekshiruv.
# YANGILASH_MAJBUR=1 — git toza bo'lmasa yoki salom keshi yozilmasa ham davom etish.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
# BIOLIFE (Kumush'dan): bu nusxa Biolife yoki Kumush repo'si bo'lsa (deploy/biolife yoki deploy/kumush bor) — to'xtaydi:
# bu Sun skripti /opt/sunhightech ga yozadi va umumiy serverdagi Sun-Hightech'ni buzadi.
# Biolife uchun FAQAT: sudo bash deploy/biolife/install.sh (ORNATISH.md)
if [ -d "$SRC/deploy/biolife" ] || [ -d "$SRC/deploy/kumush" ]; then
  echo "  ⛔ Bu Sun-Hightech repo'si emas: yangilash.sh Sun-Hightech'niki (/opt/sunhightech) — ishlatilmaydi."
  echo "     Biolife uchun: sudo bash deploy/biolife/install.sh --dry-run   (ORNATISH.md)"
  exit 1
fi
APP=/opt/sunhightech
U=sunop
ZAXIRA_DIR=/root/zaxira
POINTER=/root/.sun_oxirgi_zaxira
MAJBUR="${YANGILASH_MAJBUR:-0}"
[ "$(id -u)" = 0 ] || { echo "sudo bilan"; exit 1; }
[ -x "$APP/venv/bin/python" ] || { echo "Avval: sudo bash deploy/sozla.sh"; exit 1; }
umask 027

# envget KALIT fayl... — oxirgi qiymat (qo'shtirnoqsiz); topilmasa bo'sh
envget() { local k="$1"; shift; { grep -hE "^[[:space:]]*${k}[[:space:]]*=" "$@" 2>/dev/null || true; } | tail -n1 | cut -d= -f2- \
  | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//'; }
yes_() { case "$(echo "${1:-}" | tr '[:upper:]' '[:lower:]')" in 1|true|yes|ha) return 0 ;; *) return 1 ;; esac; }

# Faol Sun qo'ng'iroqlari tugashini kutadi (har 5 s, 10 daqiqagacha). Asterisk javob bermasa — 0 (POYDEVOR 3.7, DEP-4)
idle_wait() {
  local i n=0
  for i in $(seq 1 120); do
    n="$( { timeout 10 asterisk -rx "core show channels concise" 2>/dev/null || true; } | grep -c 'sun-' || true)"
    n="${n:-0}"
    [ "$n" -eq 0 ] 2>/dev/null && return 0
    [ "$i" = 1 ] && echo "  faol Sun qo'ng'iroqlari: $n — tugashini kutyapman (10 daqiqagacha)"
    sleep 5
  done
  echo "  ⚠ 10 daqiqa o'tdi, hali $n ta qo'ng'iroq — davom etamiz (servis to'xtashda ularni kutadi)"
}

restart_services() {
  cd "$APP"
  systemctl restart sun-operator
  if yes_ "$(envget DIALER_YOQIQ .env)"; then
    systemctl enable sun-dialer >/dev/null 2>&1 && systemctl restart sun-dialer
  else
    systemctl disable --now sun-dialer >/dev/null 2>&1 || true
  fi
  if yes_ "$(envget SIP_WSS sozlamalar.env .env)"; then
    systemctl enable sun-wss >/dev/null 2>&1 && systemctl restart sun-wss
  else
    systemctl disable --now sun-wss >/dev/null 2>&1 || true
  fi
  local port i
  port="$(envget BRIDGE_PORT .env)"
  port="${port:-9093}"
  for i in $(seq 1 30); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
      echo "  bot porti $port ochiq"
      return 0
    fi
    sleep 2
  done
  echo "  ⚠ bot porti $port 60 s da ochilmadi — journalctl -u sun-operator -n 50"
}

asterisk_conf() {
  cd "$APP"
  venv/bin/python -m sunop.asterisk_conf --env "$APP/.env" --out /etc/asterisk
  chown root:asterisk /etc/asterisk/pjsip_sun.conf && chmod 640 /etc/asterisk/pjsip_sun.conf
  venv/bin/python -m sunop.asterisk_conf --modules /etc/asterisk/modules.conf
  asterisk -rx "core reload" >/dev/null 2>&1 || true
}

RSYNC_EXCLUDES=(--exclude venv --exclude data --exclude .env --exclude 'tts_cache_*' --exclude timing_logs
                --exclude __pycache__ --exclude .git --exclude sinov_natijalari)

# Zaxira: app (venv/data/keshsiz, .env bilan), unitlar, root skriptlari, sun.db (sqlite backup API, tizim python3)
make_backup() {
  local ts b
  ts="$(date +%Y%m%d_%H%M%S)"
  b="$ZAXIRA_DIR/sun_$ts"
  install -d -m 700 "$ZAXIRA_DIR" "$b" "$b/app" "$b/units" "$b/sbin"
  rsync -a "${RSYNC_EXCLUDES[@]}" "$APP/" "$b/app/"
  cp -p "$APP/.env" "$b/app/.env" 2>/dev/null || true
  cp -p /etc/systemd/system/sun-*.service /etc/systemd/system/sun-*.timer "$b/units/" 2>/dev/null || true
  cp -p /usr/local/sbin/sun-watchdog /usr/local/sbin/sun-backup "$b/sbin/" 2>/dev/null || true
  if [ -f "$APP/data/sun.db" ]; then
    /usr/bin/python3 - "$APP/data/sun.db" "$b/sun.db" <<'PY' || echo "  ⚠ sun.db zaxirasi olinmadi"
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1], timeout=30), sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close(); src.close()
PY
    chmod 600 "$b/sun.db" 2>/dev/null || true
  fi
  echo "$b" > "$POINTER"
  chmod 600 "$POINTER"
  # oxirgi 10 ta zaxira saqlanadi
  find "$ZAXIRA_DIR" -maxdepth 1 -mindepth 1 -type d -name 'sun_*' | sort | head -n -10 | xargs -r rm -rf
  echo "  zaxira: $b"
}

# Zaxiradan app va unitlarni tiklaydi (servislarni restart qilmaydi)
restore_from() {
  local b="$1" f name
  [ -d "$b/app" ] || { echo "  ⛔ zaxira topilmadi: $b"; exit 1; }
  rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$b/app/" "$APP/"
  [ -f "$b/app/.env" ] && install -m 600 -o "$U" -g "$U" "$b/app/.env" "$APP/.env"
  # zaxirada yo'q (keyin qo'shilgan) sun-* unitlari o'chiriladi
  for f in /etc/systemd/system/sun-*.service /etc/systemd/system/sun-*.timer; do
    [ -e "$f" ] || continue
    name="$(basename "$f")"
    if [ ! -f "$b/units/$name" ]; then
      systemctl disable --now "$name" >/dev/null 2>&1 || true
      rm -f "$f"
      echo "  o'chirildi (zaxirada yo'q): $name"
    fi
  done
  cp -p "$b"/units/* /etc/systemd/system/ 2>/dev/null || true
  for name in sun-watchdog sun-backup; do
    if [ -f "$b/sbin/$name" ]; then
      install -o root -g root -m 755 "$b/sbin/$name" "/usr/local/sbin/$name"
    else
      rm -f "/usr/local/sbin/$name"
    fi
  done
  systemctl daemon-reload
  for f in "$b"/units/sun-*.timer; do
    [ -e "$f" ] || continue
    systemctl enable "$(basename "$f")" >/dev/null 2>&1 || true
    systemctl restart "$(basename "$f")" || true
  done
  chown -R "$U:$U" "$APP"
  chmod 750 "$APP"
  chmod 600 "$APP/.env"
}

# ─────────────────────────── orqaga ───────────────────────────
if [ "${1:-}" = "orqaga" ]; then
  [ -f "$POINTER" ] || { echo "  ⛔ zaxira yo'q ($POINTER)"; exit 1; }
  B="$(cat "$POINTER")"
  echo "== Orqaga: $B -> $APP"
  restore_from "$B"
  echo "== Asterisk (zaxiradagi kod bilan)"
  asterisk_conf
  echo "== Faol qo'ng'iroqlar"
  idle_wait
  echo "== Servislar"
  restart_services
  echo "  versiya: $(cat "$APP/VERSION" 2>/dev/null || echo "noma'lum")"
  echo "  ⚠ data/sun.db tiklanmadi (avtomatik emas). Kerak bo'lsa, servisni to'xtatib: cp $B/sun.db $APP/data/sun.db"
  exit 0
fi
[ -z "${1:-}" ] || { echo "Foydalanish: sudo bash yangilash.sh [orqaga]"; exit 1; }

# ─────────────────────────── yangilash ───────────────────────────
GIT=(git -c safe.directory="$SRC" -C "$SRC")
echo "== Versiya"
if "${GIT[@]}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  DIRTY="$("${GIT[@]}" status --porcelain 2>/dev/null || true)"
  if [ -n "$DIRTY" ]; then
    echo "  ⛔ $SRC da commit qilinmagan o'zgarishlar bor (serverda qo'lda tahrir yo'q — POYDEVOR 7.1):"
    printf '%s\n' "$DIRTY" | head -n 20 | sed 's/^/     /'
    if [ "$MAJBUR" != 1 ]; then
      echo "  commit qiling yoki YANGILASH_MAJBUR=1 sudo -E bash yangilash.sh"
      exit 1
    fi
    echo "  YANGILASH_MAJBUR=1 — baribir davom etamiz"
  fi
  VERSION="$("${GIT[@]}" describe --always --tags --dirty 2>/dev/null || echo "noma'lum")"
else
  echo "  ⚠ $SRC git repozitoriy emas — versiya noma'lum"
  VERSION="git-emas-$(date +%Y%m%d_%H%M)"
fi
echo "  $VERSION"
chmod 600 "$SRC/.env"
sed -i 's/\r$//' "$SRC/.env" "$SRC"/deploy/*.sh "$SRC"/deploy/*.service "$SRC"/deploy/*.timer 2>/dev/null || true

echo "== Sinovlar (tarmoqsiz)"
"$APP/venv/bin/pip" install -q -r "$SRC/requirements.txt"    # yangi kutubxonalar
( cd "$SRC" && "$APP/venv/bin/python" -m tests ) || { echo "  ⚠ Sinov o'tmadi — o'rnatilmadi"; exit 1; }

echo "== Zaxira"
make_backup
BACKUP="$(cat "$POINTER")"

echo "== Kod: $SRC -> $APP (data, venv, .env, keshlar saqlanadi)"
rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$SRC/" "$APP/"
install -m 600 -o "$U" -g "$U" "$SRC/.env" "$APP/.env"     # .env alohida: --delete undan himoyalangan
echo "$VERSION" > "$APP/VERSION"
cd "$APP"
venv/bin/pip install -q -r requirements.txt
mkdir -p data timing_logs tts_cache_live tts_cache_voicelab
chown -R "$U:$U" "$APP"
chmod 750 "$APP"
chmod 600 "$APP/.env"

echo "== Salom ovozi (eski bot hali xizmat qilmoqda)"
if ! sudo -u "$U" venv/bin/python sun_operator.py --make-greeting; then
  if [ "$MAJBUR" = 1 ]; then
    echo "  ⚠ salom yozilmadi — YANGILASH_MAJBUR=1, davom etamiz"
  else
    echo "  ⛔ salom keshi yozilmadi (VoiceLab kaliti/balans?) — o'rnatish bekor qilindi, eski kod tiklanmoqda"
    restore_from "$BACKUP"
    echo "  eski kod tiklandi (servislar restart qilinmadi). Majburan: YANGILASH_MAJBUR=1 sudo -E bash yangilash.sh"
    exit 1
  fi
fi

echo "== Unitlar va timerlar"
# shellcheck source=deploy/units.sh
. "$APP/deploy/units.sh"
sun_install_units "$APP/deploy" "$APP" "$U"

echo "== Asterisk (.env dagi SIP)"
asterisk_conf

echo "== Faol qo'ng'iroqlar"
idle_wait

echo "== Servislar"
restart_services
sleep 3
echo "  operator: $(systemctl is-active sun-operator || true)   dialer: $(systemctl is-active sun-dialer || true)   wss: $(systemctl is-active sun-wss || true)"
journalctl -u sun-operator -n 8 --no-pager -o cat || true
asterisk -rx "pjsip show registrations" 2>/dev/null | grep -E "sun-(in|out)" || true
sudo -u "$U" venv/bin/python sun_health.py --dry-run || true
if [ -z "$(envget ALERT_TG_TOKEN .env)" ] || [ -z "$(envget ALERT_TG_CHAT .env)" ]; then
  echo "  ⚠ ALERT_TG_TOKEN / ALERT_TG_CHAT yo'q — muammolar haqida Telegram xabari kelmaydi"
fi
systemctl list-timers 'sun-*' --no-pager || true
echo "  versiya: $VERSION   zaxira: $BACKUP   (orqaga: sudo bash yangilash.sh orqaga)"
