#!/usr/bin/env bash
# BIOLIFE AI operatori (Madina): UMUMIY serverga (Adamari, Sun-Hightech va Kumush Nur ishlab turgan xostga) ajratilgan
# o'rnatish/yangilash. Idempotent: qayta ishga tushirish xavfsiz (yangilash ham shu buyruq). Kumush'ning
# install.sh naqshi (D:\kumush_nur): xost darajasidagi narsalarga TEGMAYDI (swap, sysctl, needrestart, ufw siyosati, SSH,
# modules.conf, SIP transport, rtp.conf — ular Sun/Adamari'niki). Boshqalarning fayllaridan faqat asosiy pjsip.conf va
# extensions.conf ga bittadan "#include" qatori qo'shiladi (zaxira bilan) va chiquvchi spool papkalariga biolife uchun
# ACL yozuvi (faqat DIALER_YOQIQ=1 da). Asterisk'ni qayta yuklashni ("core reload") EGASI sokin paytda o'zi qiladi: --reload.
#
#   cd ~/biolife && cp .env.example .env && chmod 600 .env && nano .env
#   sudo bash deploy/biolife/install.sh --dry-run    # nima qilinishini ko'rsatadi, hech narsa o'zgarmaydi
#   sudo bash deploy/biolife/install.sh              # o'rnatish yoki yangilash
#   sudo bash deploy/biolife/install.sh --reload     # Asterisk "core reload" (faol qo'ng'iroq yo'q paytda) + dialer
#   sudo bash deploy/biolife/install.sh --tekshir    # legacy-host gate tekshiruvlari (faqat o'qiydi)
#   sudo bash deploy/biolife/install.sh --orqaga     # oxirgi o'rnatishdan oldingi kod/unit/Asterisk fayllariga qaytish
#   sudo bash deploy/biolife/install.sh --ajratish   # Biolife'ni Asterisk'dan uzish (#include izohga) va servislarni to'xtatish
#
# Sir chiqarmaydi: .env, SIP paroli, tokenlar ekranga ham, logga ham yozilmaydi (faqat "bor/yo'q").
# DIQQAT: shu repodagi deploy/sozla.sh va yangilash.sh — Sun'niki (/opt/sunhightech ga yozadi). Biolife uchun FAQAT shu fayl.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BDIR="$SRC/deploy/biolife"
APP=/opt/biolife
U=biolife
ENVF="$SRC/.env"
ETC_AST="${BIOLIFE_ETC_ASTERISK:-/etc/asterisk}"
SYSTEMD_DIR=/etc/systemd/system
SBIN=/usr/local/sbin
ZAXIRA_DIR=/root/zaxira
POINTER=/root/.biolife_oxirgi_zaxira
PY3=/usr/bin/python3
CALLS_DIR=/var/lib/asterisk/calls_biolife
YOZUV_DIR=/var/spool/asterisk/monitor/biolife
SOUNDS_DIR=/var/lib/asterisk/sounds/biolife
OUTGOING=/var/spool/asterisk/outgoing
OUTGOING_DONE=/var/spool/asterisk/outgoing_done
SPOOL_TMP=/var/spool/asterisk/tmp_biolife
TOZALASH_DROPIN="$SYSTEMD_DIR/biolife-yozuv-tozalash.service.d"
OTHER_ENVS=(/opt/sunhightech/.env /opt/adamari/.env /opt/kumushnur/.env)
UNITS=(biolife-operator.service biolife-dashboard.service biolife-dialer.service
       biolife-health.service biolife-watchdog.service biolife-backup.service biolife-tozalash.service
       biolife-yozuv-tozalash.service biolife-alert@.service biolife-qayta-mijoz.service biolife-ledbot.service biolife-zakaz.service
       biolife-health.timer biolife-watchdog.timer biolife-backup.timer biolife-tozalash.timer
       biolife-qayta-mijoz.timer)
ALWAYS_TIMERS=(biolife-health biolife-watchdog biolife-backup biolife-tozalash biolife-qayta-mijoz)
# kodni ko'chirish: data/venv/.env/keshlar saqlanadi; Sun'ning deploy skriptlari, anketa (manba/: shaxsiy ma'lumot) va
# .bat fayllar serverga bormaydi. .env.example (sirsiz namuna) ko'chiriladi: serverdagi sinovlar uni tekshiradi
# --chmod: SRC dagi 755/644 huquqlar ko'chmasin — kod va hujjatlar birinchi baytidan "boshqalar"ga yopiq (sinov paytida
# ham, sinov o'tmasa ham); bajariladigan bitlar saqlanadi
RSYNC_CHMOD=(--chmod=Dg-w,o-rwx,Fg-w,o-rwx)
RSYNC_FILTER=(--include /.env.example --exclude /.git --exclude /venv --exclude /data --exclude /.env --exclude '/.env.*'
              --exclude __pycache__
              --exclude '/tts_cache_*' --exclude /timing_logs --exclude /sinov_natijalari --exclude /_work
              --exclude /_sinov --exclude /manba --exclude '/*.bat' --exclude /yangilash.sh --exclude /VERSION
              --include /deploy/ --include '/deploy/biolife/***' --exclude '/deploy/*')

MODE=install
DRY=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --reload) MODE=reload ;;
    --tekshir) MODE=tekshir ;;
    --orqaga) MODE=orqaga ;;
    --ajratish) MODE=ajratish ;;
    -h|--yordam|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "Noma'lum parametr: $arg (--yordam)"; exit 2 ;;
  esac
done

WARNS=0
ASTERISK_CHANGED=0
say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf '  ⚠ %s\n' "$*"; WARNS=$((WARNS + 1)); }
die()  { printf '  ⛔ %s\n' "$*" >&2; exit 1; }
# o'zgartiruvchi buyruq: dry-run'da faqat ko'rsatiladi (argumentlarda hech qachon sir bo'lmaydi)
run()  { if [ "$DRY" = 1 ]; then printf '  [dry-run] %s\n' "$*"; else "$@"; fi; }
conf() { "$PY3" -I "$BDIR/biolife_conf.py" "$@"; }
val()  { conf qiymat --env "$ENVF" "$1"; }
has()  { conf bormi --env "$ENVF" "$1"; }
yes_() { case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in 1|true|yes|ha) return 0 ;; *) return 1 ;; esac; }
ast()  { timeout 10 asterisk -rx "$1" 2>/dev/null || true; }
as_biolife() { (cd "$APP" && runuser -u "$U" -- "$@"); }

[ "$(id -u)" = 0 ] || die "root kerak: sudo bash deploy/biolife/install.sh${*:+ $*}"
[ -x "$PY3" ] || die "$PY3 yo'q (apt install python3)"
umask 027
exec 9>/run/biolife-install.lock
flock -n 9 || die "install.sh allaqachon ishlayapti (boshqa terminalda)"

# ─────────────────────────── yordamchilar ───────────────────────────

# Port egasi (foydalanuvchi nomi); port bo'sh bo'lsa bo'sh qator
port_owner() {
  local line pid
  line="$(ss -Hltnp "sport = :$1" 2>/dev/null | head -n1 || true)"
  [ -n "$line" ] || { echo ""; return 0; }
  pid="$(printf '%s' "$line" | grep -oE 'pid=[0-9]+' | head -n1 | cut -d= -f2 || true)"
  if [ -n "$pid" ]; then ps -o user= -p "$pid" 2>/dev/null | tr -d ' ' || echo "?"; else echo "?"; fi
}

# check_port PORT NOM — bo'sh yoki biolife'niki (faqat 127.0.0.1 da) bo'lishi shart
check_port() {
  local owner addrs
  owner="$(port_owner "$1")"
  if [ -z "$owner" ]; then
    say "  port $1 ($2): bo'sh"
  elif [ "$owner" = "$U" ]; then
    addrs="$(ss -Hltn "sport = :$1" 2>/dev/null | awk '{print $4}' | sort -u | tr '\n' ' ')"
    if printf '%s\n' $addrs | grep -qvE '^(127\.0\.0\.1|\[::1\]):'; then
      die "port $1 ($2) biolife'da, lekin tashqi manzilda ochiq: $addrs — faqat 127.0.0.1 bo'lishi kerak"
    fi
    say "  port $1 ($2): biolife ishlatyapti, $addrs (qayta o'rnatish)"
  else
    die "port $1 ($2) band: '$owner' foydalanuvchisi ishlatyapti. Umumiy server: Adamari 9092/8088, Sun 9093/9094, Kumush 9095/8095 — Biolife'ga boshqa port (.env)"
  fi
}

# Biolife kanallari: kiruvchi, chiquvchi (dialer) va bosh operatorga ulash — hammasi PJSIP/biolife-in-...
biolife_calls() { ast "core show channels concise" | grep -c '^PJSIP/biolife-in-' || true; }
all_calls()     { ast "core show channels count" | awk '/active channel/ {print $1; exit}'; }

# Faol Biolife qo'ng'iroqlari tugashini kutadi (har 5 s, 10 daqiqagacha). Sun/Adamari/Kumush qo'ng'iroqlariga ta'sir yo'q
idle_wait_biolife() {
  local i n=0
  command -v asterisk >/dev/null 2>&1 || return 0
  systemctl is-active --quiet biolife-operator 2>/dev/null || return 0
  for i in $(seq 1 120); do
    n="$(biolife_calls)"
    n="${n:-0}"
    [ "$n" -eq 0 ] 2>/dev/null && return 0
    [ "$i" = 1 ] && say "  faol Biolife qo'ng'iroqlari: $n — tugashini kutyapman (10 daqiqagacha)"
    sleep 5
  done
  warn "10 daqiqa o'tdi, hali $n ta qo'ng'iroq — davom etamiz (servis to'xtashda ularni 270 s gacha kutadi)"
}

# ensure_include ASOSIY_FAYL KIRITILADIGAN — bitta "#include" qatori (zaxira bilan); bor bo'lsa tegilmaydi
ensure_include() {
  local main="$1" inc="$2" bak
  [ -f "$main" ] || die "$main yo'q — Asterisk sozlanmagan (bu Sun/Adamari serveri emasmi?)"
  if grep -qE "^[[:space:]]*#include[[:space:]]+\"?${inc//./\\.}\"?[[:space:]]*$" "$main"; then
    say "  $(basename "$main"): #include $inc bor"
    return 0
  fi
  bak="$main.biolife-$(date +%Y%m%d_%H%M%S).bak"
  run cp -p "$main" "$bak"
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] $(basename "$main") oxiriga qo'shiladi: #include $inc"
  else
    printf '\n; BIOLIFE AI operator (deploy/biolife/install.sh) — o'\''chirish: install.sh --ajratish\n#include %s\n' "$inc" >> "$main"
    say "  $(basename "$main"): #include $inc qo'shildi (zaxira: $bak)"
  fi
  ASTERISK_CHANGED=1
}

# Asterisk fayli: root'ning yopiq vaqtinchalik papkasida yaratiladi, keyin egasi/huquqi bilan atomar ko'chiriladi
put_ast_file() {   # put_ast_file VAQTINCHALIK NOM EGASI GURUH HUQUQ
  local tmp="$1" name="$2" owner="$3" group="$4" mode="$5" dst="$ETC_AST/$2"
  if [ -f "$dst" ] && cmp -s "$tmp" "$dst"; then
    say "  $name: o'zgarmadi"
    run chown "$owner:$group" "$dst"
    run chmod "$mode" "$dst"
    return 0
  fi
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] $name yangilanadi ($owner:$group $mode)"
    if [ "$name" = extensions_biolife.conf ] && [ -f "$dst" ]; then
      diff -u "$dst" "$tmp" | sed 's/^/    /' || true
    fi
  else
    ( umask 077 && cp "$tmp" "$ETC_AST/.$name.new" )
    chown "$owner:$group" "$ETC_AST/.$name.new"
    chmod "$mode" "$ETC_AST/.$name.new"
    mv -f "$ETC_AST/.$name.new" "$dst"
    say "  $name: yangilandi ($owner:$group $mode)"
  fi
  ASTERISK_CHANGED=1
}

# ensure_traverse PAPKA — biolife shu papkaga yetib borishi uchun ota-papkalardan O'TA olsin: yetishmasa faqat "x" ACL
# (ro'yxatni ko'ra olmaydi). Ubuntu'da /var/lib/asterisk odatda 0755 — hech narsa qo'shilmaydi
ensure_traverse() {
  local p
  p="$(dirname "$1")"
  while [ "$p" != / ] && [ -n "$p" ]; do
    if [ -d "$p" ] && ! runuser -u "$U" -- test -x "$p" 2>/dev/null; then
      run setfacl -m "u:$U:--x" "$p"
      say "  ACL: $U -> $p (faqat o'tish, x)"
    fi
    p="$(dirname "$p")"
  done
}

# Chiquvchi spool (faqat DIALER_YOQIQ=1): Sun'ning sozla.sh i outgoing'ni asterisk:sunspool 2775 qiladi — biolife
# sunspool guruhiga QO'SHILMAYDI (u calls_sun ni ham ochadi), faqat ACL: outgoing — rwx, outgoing_done — r-x.
# Sun sozla.sh ni qayta ishga tushirsa ham (chgrp/chmod) ACL yozuvi saqlanadi. tmp_biolife — biolife:biolife 0700,
# default ACL u:asterisk:rw: call-file rename bilan outgoing'ga o'tganda Asterisk unga "StartRetry"/"Status" yoza
# oladi (pbx_spool). O'chiq bo'lsa ACL olib tashlanadi (eng kam huquq)
spool_setup() {
  local d
  for d in "$OUTGOING" "$OUTGOING_DONE"; do
    [ -d "$d" ] || run install -d -o asterisk -g asterisk -m 750 "$d"
  done
  if [ -d "$SPOOL_TMP" ]; then
    run chown "$U:$U" "$SPOOL_TMP"
    run chmod 0700 "$SPOOL_TMP"
  else
    run install -d -o "$U" -g "$U" -m 0700 "$SPOOL_TMP"
  fi
  if [ "$DRY" = 0 ] && [ "$(stat -c %d "$SPOOL_TMP")" != "$(stat -c %d "$OUTGOING")" ]; then
    die "$SPOOL_TMP va $OUTGOING bir fayl tizimida emas — call-file atomar ko'chmaydi"
  fi
  ensure_traverse "$OUTGOING"
  run setfacl -m "u:$U:rwx" "$OUTGOING"
  run setfacl -m "u:$U:r-x" "$OUTGOING_DONE"
  run setfacl -m "d:u:asterisk:rw,d:m::rw" "$SPOOL_TMP"
  say "  spool: $OUTGOING (ACL $U rwx), $OUTGOING_DONE (ACL $U r-x), $SPOOL_TMP ($U 0700, default ACL asterisk rw)"
  if [ "$DRY" = 0 ]; then
    runuser -u "$U" -- test -w "$OUTGOING" -a -x "$OUTGOING" || die "$U $OUTGOING ga yoza olmayapti (ACL: getfacl $OUTGOING)"
    # Asterisk call-file'ga yoza oladimi (dialer 0664 qilsa): sinov fayli tmp_biolife da, outgoing'ga TUSHMAYDI
    local probe="$SPOOL_TMP/.biolife_sinov_$$"
    runuser -u "$U" -- sh -c "umask 027; : > '$probe' && chmod 664 '$probe'"
    if runuser -u asterisk -- test -w "$probe" 2>/dev/null; then
      say "  Asterisk call-file'ga yoza oladi (StartRetry/Status) — ACL ishlayapti"
    else
      warn "Asterisk tmp_biolife dagi faylga yoza olmaydi — getfacl $SPOOL_TMP (acl paketi, fayl tizimi ACL'ni qo'llaydimi?)"
    fi
    rm -f "$probe"
    if grep -q "os.chmod(tmp_path, 0o644)" "$APP/sunop/dialer.py" 2>/dev/null; then
      warn "sunop/dialer.py call-file'ni 0644 qiladi — Asterisk (egasi emas) unga StartRetry/Status yoza olmaydi: dialer 15 s dan keyin 'xato' deydi va javobsizni ajrata olmaydi. 0o664 bo'lishi kerak (ORNATISH.md 10-bo'lim)"
    fi
  fi
}

spool_revoke() {
  local d
  command -v setfacl >/dev/null 2>&1 || return 0
  for d in "$OUTGOING" "$OUTGOING_DONE"; do
    if [ -d "$d" ] && getfacl -cp "$d" 2>/dev/null | grep -q "^user:$U:"; then
      run setfacl -x "u:$U" "$d"
      say "  ACL olib tashlandi: $U -> $d (chiquvchi o'chiq)"
    fi
  done
}

dialer_live() {   # Asterisk'da biolife-chiquvchi konteksti yuklanganmi
  ast "dialplan show biolife-chiquvchi" | grep -q "Context 'biolife-chiquvchi'"
}

make_backup() {
  local ts b f
  ts="$(date +%Y%m%d_%H%M%S)"
  b="$ZAXIRA_DIR/biolife_$ts"
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] zaxira: $b (kod, .env, unitlar, root skriptlari, Asterisk biolife fayllari)"
    return 0
  fi
  install -d -m 700 "$ZAXIRA_DIR" "$b" "$b/app" "$b/units" "$b/sbin" "$b/asterisk"
  [ -d "$APP" ] && rsync -a --exclude /venv --exclude /data --exclude /.env --exclude '/tts_cache_*' \
    --exclude /timing_logs --exclude __pycache__ "$APP/" "$b/app/"
  [ -f "$APP/.env" ] && cp -p "$APP/.env" "$b/env"
  for f in "${UNITS[@]}"; do
    [ -f "$SYSTEMD_DIR/$f" ] && cp -p "$SYSTEMD_DIR/$f" "$b/units/"
  done
  [ -d "$TOZALASH_DROPIN" ] && cp -rp "$TOZALASH_DROPIN" "$b/units/"
  for f in biolife-watchdog biolife-backup; do
    [ -f "$SBIN/$f" ] && cp -p "$SBIN/$f" "$b/sbin/"
  done
  for f in pjsip_biolife.conf extensions_biolife.conf; do
    [ -f "$ETC_AST/$f" ] && cp -p "$ETC_AST/$f" "$b/asterisk/"
  done
  echo "$b" > "$POINTER"
  chmod 600 "$POINTER"
  # oxirgi 10 ta zaxira saqlanadi
  find "$ZAXIRA_DIR" -maxdepth 1 -mindepth 1 -type d -name 'biolife_*' | sort | head -n -10 | xargs -r rm -rf
  say "  zaxira: $b"
}

# ─────────────────────────── legacy-host gate (--tekshir) ───────────────────────────

GATE_BAD=0
ok_()  { printf '  ✅ %s\n' "$*"; }
bad_() { printf '  ⛔ %s\n' "$*"; GATE_BAD=$((GATE_BAD + 1)); }
note_() { printf '  ⚠ %s\n' "$*"; }

# Boshqa kompaniyalar foydalanuvchilari: Sun, Adamari va Kumush papkalari egalari va servislari User=
other_users() {
  {
    for d in /opt/sunhightech /opt/adamari /opt/adamari_* /opt/kumushnur; do
      [ -e "$d" ] && stat -c '%U' "$d"
    done
    for s in sun-operator sun-dialer sun-wss adamari-aisha adamari-operator adamari-ozovoz kumush-operator; do
      systemctl show -p User --value "$s" 2>/dev/null || true
    done
  } 2>/dev/null | grep -vE '^(|root|biolife|UNKNOWN)$' | sort -u
}

# cannot_read FOYDALANUVCHI YO'L — o'qiy olmasligi kerak (test -r: muvaffaqiyatda ham mazmun ekranga chiqmaydi)
cannot_read() {
  local who="$1" path="$2"
  [ -e "$path" ] || { say "  · $path yo'q — o'tkazildi"; return 0; }
  if runuser -u "$who" -- test -r "$path" 2>/dev/null; then
    bad_ "$who $path ni O'QIY OLADI — izolyatsiya buzilgan"
  else
    ok_ "$who $path ni o'qiy olmaydi"
  fi
}

gate_checks() {
  step "Legacy-host gate: Biolife, Sun, Adamari va Kumush bir-birining fayl, yozuv va portlariga kira olmaydi"
  local g mode sh u p
  if ! id -u "$U" >/dev/null 2>&1; then
    bad_ "$U foydalanuvchisi yo'q (avval install.sh)"
    return 0
  fi
  say "  $(id "$U")"
  for g in $(id -nG "$U"); do
    case "$g" in
      "$U") ;;
      asterisk|sunop|sunspool|kumush|adamari*|sudo|adm|wheel|systemd-journal) bad_ "$U '$g' guruhida — chiqaring: gpasswd -d $U $g" ;;
      *) note_ "$U '$g' guruhida — kerakmi?" ;;
    esac
  done
  sh="$(getent passwd "$U" | cut -d: -f7)"
  case "$sh" in */nologin|*/false) ok_ "$U shell: $sh (kirib bo'lmaydi)" ;; *) bad_ "$U shell: $sh — nologin bo'lsin" ;; esac
  mode="$(stat -c '%U:%G %a' "$APP" 2>/dev/null || echo yo\'q)"
  [ "$mode" = "$U:$U 750" ] && ok_ "$APP: $mode" || bad_ "$APP: $mode (biolife:biolife 750 bo'lishi kerak)"
  mode="$(stat -c '%U:%G %a' "$APP/.env" 2>/dev/null || echo yo\'q)"
  [ "$mode" = "$U:$U 600" ] && ok_ "$APP/.env: $mode" || bad_ "$APP/.env: $mode (biolife:biolife 600 bo'lishi kerak)"
  if [ -f "$ETC_AST/pjsip_biolife.conf" ]; then
    mode="$(stat -c '%U:%G %a' "$ETC_AST/pjsip_biolife.conf")"
    case "$mode" in asterisk:*\ 400|root:*\ 400) ok_ "pjsip_biolife.conf: $mode (asterisk guruhi ham o'qiy olmaydi)" ;;
      *) bad_ "pjsip_biolife.conf: $mode (asterisk 0400 bo'lishi kerak: parol bor)" ;; esac
  fi
  if [ -d "$CALLS_DIR" ]; then
    mode="$(stat -c '%U:%G %a' "$CALLS_DIR")"
    [ "$mode" = "asterisk:$U 2770" ] && ok_ "$CALLS_DIR: $mode" || bad_ "$CALLS_DIR: $mode (asterisk:biolife 2770 bo'lishi kerak)"
  fi
  if [ -d "$YOZUV_DIR" ]; then
    mode="$(stat -c '%U:%G %a' "$YOZUV_DIR")"
    [ "$mode" = "asterisk:$U 2750" ] && ok_ "$YOZUV_DIR: $mode (yozuvlar)" || bad_ "$YOZUV_DIR: $mode (asterisk:biolife 2750 bo'lishi kerak)"
    if getfacl -cp "$YOZUV_DIR" 2>/dev/null | grep -qE '^default:other::---$'; then
      ok_ "$YOZUV_DIR: yangi yozuvlar boshqalarga yopiq (default ACL other::---)"
    else
      bad_ "$YOZUV_DIR: default ACL yo'q — yozuv fayllari Asterisk umask'i bilan hammaga o'qiladigan bo'lishi mumkin (install.sh)"
    fi
  fi
  # Biolife -> Sun/Adamari/Kumush
  for p in /opt/sunhightech/.env /opt/sunhightech/data/sun.db "$ETC_AST/pjsip_sun.conf" "$ETC_AST/pjsip.conf" \
           "$ETC_AST/pjsip_kumush.conf" /var/lib/asterisk/calls_sun /var/lib/asterisk/calls /var/lib/asterisk/calls_kumush \
           /opt/adamari/.env /opt/adamari /opt/kumushnur/.env /opt/kumushnur; do
    cannot_read "$U" "$p"
  done
  # Sun/Adamari/Kumush -> Biolife (yozuvlar ham: mijoz ovozi)
  for u in $(other_users); do
    for p in "$APP/.env" "$APP/data" "$ETC_AST/pjsip_biolife.conf" "$CALLS_DIR" "$YOZUV_DIR"; do
      cannot_read "$u" "$p"
    done
  done
  # Journal (bot logi: raqam, manzil va suhbat matni) — adm / systemd-journal guruhidagi istalgan foydalanuvchi o'qiy oladi
  for g in adm systemd-journal; do
    local members
    members=" $(getent group "$g" | cut -d: -f4 | tr ',' ' ') "
    for u in $(other_users); do
      case "$members" in *" $u "*) bad_ "$u '$g' guruhida — Biolife journal'ini (raqam, manzil, suhbat) o'qiy oladi: gpasswd -d $u $g" ;; esac
    done
  done
  # Chiquvchi qo'ng'iroq yo'llari (toll-fraud): Biolife trunk'ida endi aor va outbound_auth BOR — Asterisk CLI soketi
  # va call-file spool'iga kira oladigan har kim biolife-in orqali qo'ng'iroq qila oladi. Oxirgi to'siq — utel'da
  # xalqaro blok (SAVOLLAR T4)
  local ctl spool cg
  ctl="$(ls -d /var/run/asterisk/asterisk.ctl /run/asterisk/asterisk.ctl 2>/dev/null | head -n1 || true)"
  spool="$OUTGOING"
  for p in "$ctl" "$spool"; do
    [ -n "$p" ] && [ -e "$p" ] && say "  $(stat -c '%U:%G %a' "$p") $p"
  done
  [ -d "$spool" ] && getfacl -cp "$spool" 2>/dev/null | grep -E '^user:[^:]+:' | sed 's/^/    ACL /' || true
  cg="$( [ -n "$ctl" ] && [ -e "$ctl" ] && stat -c '%G' "$ctl" || true)"
  for u in $(other_users); do
    if [ -n "$cg" ] && [ "$cg" != root ] && id -nG "$u" 2>/dev/null | tr ' ' '\n' | grep -qx "$cg"; then
      bad_ "$u '$cg' guruhida — Asterisk CLI ($ctl) orqali biolife-in liniyasidan Dial()/Originate qila oladi"
    fi
    if [ -d "$spool" ] && runuser -u "$u" -- test -w "$spool" 2>/dev/null; then
      note_ "$u $spool ga yoza oladi (Sun dialeri dizayni) — call-file bilan biolife-in trunk'idan ham qo'ng'iroq qila oladi. utel'da xalqaro blok yozma tasdiqlanganmi (T4)?"
    fi
  done
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    if ufw status 2>/dev/null | grep -E '(^|[[:space:]])5060(/udp|/tcp)?[[:space:]].*ALLOW[[:space:]]+(IN[[:space:]]+)?Anywhere' >/dev/null; then
      note_ "ufw: 5060 HAMMAGA ochiq (Anywhere) — SIP faqat provayder IP'laridan ochiq bo'lsin (xost siyosati: egasi qaror qiladi)"
    else
      ok_ "ufw: 5060 hammaga ochiq emas"
    fi
  fi
  if systemctl show -p User --value adamari-aisha 2>/dev/null | grep -qx root; then
    note_ "Adamari servisi root sifatida ishlaydi — undan hech narsani yashirib bo'lmaydi (legacy-host gate 6-band)"
  fi
  # Portlar
  say "  ss -ltnp (bot va dashboard portlari):"
  ss -Hltnp 2>/dev/null | awk '$4 ~ /:(9092|9093|9094|9095|9096|8088|8095|8096)$/' | sed 's/^/    /' || true
  for p in "$(val BRIDGE_PORT 2>/dev/null || echo 9096)" "$(val DASHBOARD_PORT 2>/dev/null || echo 8096)"; do
    local o a
    o="$(port_owner "$p")"
    a="$(ss -Hltn "sport = :$p" 2>/dev/null | awk '{print $4}' | sort -u | tr '\n' ' ')"
    if [ -z "$o" ]; then note_ "port $p hozir ochiq emas (servis ishlamayaptimi?)"
    elif [ "$o" != "$U" ]; then bad_ "port $p egasi: $o (biolife bo'lishi kerak)"
    elif printf '%s\n' $a | grep -qvE '^(127\.0\.0\.1|\[::1\]):'; then bad_ "port $p tashqi manzilda: $a"
    else ok_ "port $p: biolife, $a"; fi
  done
  # Asterisk: to'qnashuvlar (port yo'naltirish, kontekst, ikki joyda registratsiya, umumiy softswitch IP)
  if [ -f "$ENVF" ] && [ -d "$ETC_AST" ]; then
    local out e
    local args=(--env "$ENVF" --etc "$ETC_AST" --app "$APP" --resolve)
    for e in "${OTHER_ENVS[@]}"; do [ -f "$e" ] && args+=(--boshqa-env "$e"); done
    if out="$(conf tekshir "${args[@]}" 2>&1)"; then
      ok_ "Asterisk/.env to'qnashuvlari yo'q"
    else
      bad_ "Asterisk/.env to'qnashuvlari:"
    fi
    printf '%s\n' "$out" | grep -E '⛔|⚠' | sed 's/^/  /' || true
  fi
  say ""
  say "  Bitta SIP akkaunt faqat BIR joyda ro'yxatdan o'tadi: anketada \"boshqa joyda ham: Ha\" (SAVOLLAR T3) — u yerdan"
  say "  o'chirilganini utel/kompaniya bilan tasdiqlang (bu skript faqat shu serverdagi sozlamalarni ko'ra oladi)."
  if [ "$GATE_BAD" = 0 ]; then say "  Natija: ✅ gate o'tdi"; else say "  Natija: ⛔ $GATE_BAD ta muammo"; fi
}

# ─────────────────────────── Asterisk reload (--reload) ───────────────────────────

asterisk_reload() {
  step "Asterisk core reload (Sun, Adamari va Kumush ham qayta o'qiladi — faol qo'ng'iroqlar uzilmaydi, lekin sokin payt tanlang)"
  command -v asterisk >/dev/null 2>&1 || die "asterisk yo'q"
  [ -f "$ETC_AST/pjsip_biolife.conf" ] || [ -f "$ETC_AST/extensions_biolife.conf" ] || die "Biolife fayllari yo'q — avval install.sh"
  local i n=""
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] serverda hozir faol kanallar: $(all_calls || true); 0 bo'lishi kutiladi, keyin: asterisk -rx \"core reload\""
    return 0
  fi
  for i in $(seq 1 120); do
    n="$(all_calls)"
    [ "${n:-x}" = 0 ] && break
    [ "$i" = 1 ] && say "  serverda faol kanallar: ${n:-?} (Sun/Adamari/Kumush/Biolife) — 0 bo'lishini kutyapman (10 daqiqagacha)"
    sleep 5
  done
  [ "${n:-x}" = 0 ] || die "10 daqiqada faol kanallar tugamadi (${n:-?}) — keyinroq, sokinroq paytda qayta urining"
  asterisk -rx "core reload"
  sleep 5
  say "  registratsiya:"
  ast "pjsip show registrations" | grep -E 'biolife-in' | sed 's/^/    /' || say "    (biolife-in registratsiyasi yo'q — IP-auth yoki SIP sozlanmagan)"
  say "  endpoint va kontakt (qualify):"
  ast "pjsip show endpoint biolife-in" | grep -E 'Endpoint:|Contact:|Identify:' | head -n 5 | sed 's/^/    /' || true
  ast "dialplan show biolife-kiruvchi" | grep -qE "biolife-kiruvchi" && say "  dialplan: biolife-kiruvchi yuklandi" \
    || warn "dialplan biolife-kiruvchi ko'rinmadi — asterisk -rx 'dialplan show biolife-kiruvchi'"
  dialer_live && say "  dialplan: biolife-chiquvchi yuklandi" || warn "dialplan biolife-chiquvchi ko'rinmadi"
  ast "module show like audiosocket" | grep -qi audiosocket || warn "AudioSocket moduli yo'q (Asterisk 18+ kerak)"
  [ -x "$SBIN/biolife-watchdog" ] && "$SBIN/biolife-watchdog" >/dev/null 2>&1 || true
  # Chiquvchi: dialplan endi yuklangan — DIALER_YOQIQ=1 bo'lsa dialer shu yerda yoqiladi (install.sh kutib turgan)
  if [ -f "$ENVF" ] && yes_ "$(val DIALER_YOQIQ)" && [ -f "$SYSTEMD_DIR/biolife-dialer.service" ]; then
    if dialer_live; then
      systemctl enable biolife-dialer >/dev/null 2>&1
      systemctl restart biolife-dialer
      say "  biolife-dialer: YOQIQ (DIALER_YOQIQ=1, biolife-chiquvchi yuklangan)"
    else
      warn "DIALER_YOQIQ=1, lekin biolife-chiquvchi yuklanmagan — dialer yoqilmadi"
    fi
  fi
  say "  Keyingi qadam: test raqamlaridan sinov qo'ng'iroqlari (ORNATISH.md, 7-bo'lim)"
}

# ─────────────────────────── orqaga (--orqaga) va ajratish (--ajratish) ───────────────────────────

rollback() {
  step "Orqaga: oxirgi o'rnatishdan oldingi holat"
  [ -f "$POINTER" ] || die "zaxira yo'q ($POINTER)"
  local b f name
  b="$(cat "$POINTER")"
  [ -d "$b/app" ] || die "zaxira topilmadi: $b"
  say "  zaxira: $b"
  run rsync -a --delete "${RSYNC_CHMOD[@]}" --exclude /venv --exclude /data --exclude /.env --exclude '/tts_cache_*' \
    --exclude /timing_logs --exclude __pycache__ "$b/app/" "$APP/"
  [ -f "$b/env" ] && run install -m 600 -o "$U" -g "$U" "$b/env" "$APP/.env"
  for f in "${UNITS[@]}"; do
    if [ -f "$b/units/$f" ]; then
      run install -o root -g root -m 644 "$b/units/$f" "$SYSTEMD_DIR/$f"
    elif [ -f "$SYSTEMD_DIR/$f" ]; then
      run systemctl disable --now "$f" >/dev/null 2>&1 || true
      run rm -f "$SYSTEMD_DIR/$f"
      say "  o'chirildi (zaxirada yo'q): $f"
    fi
  done
  run rm -rf "$TOZALASH_DROPIN"
  [ -d "$b/units/$(basename "$TOZALASH_DROPIN")" ] && run cp -rp "$b/units/$(basename "$TOZALASH_DROPIN")" "$SYSTEMD_DIR/"
  for name in biolife-watchdog biolife-backup; do
    [ -f "$b/sbin/$name" ] && run install -o root -g root -m 755 "$b/sbin/$name" "$SBIN/$name"
  done
  for name in pjsip_biolife.conf extensions_biolife.conf; do
    if [ -f "$b/asterisk/$name" ] && ! cmp -s "$b/asterisk/$name" "$ETC_AST/$name" 2>/dev/null; then
      if [ "$name" = pjsip_biolife.conf ]; then put_ast_file "$b/asterisk/$name" "$name" asterisk asterisk 400
      else put_ast_file "$b/asterisk/$name" "$name" root root 644; fi
    fi
  done
  run systemctl daemon-reload
  run chown -R "$U:$U" "$APP"
  run chmod 750 "$APP"
  run chmod -R o-rwx "$APP"
  idle_wait_biolife
  systemctl is-enabled --quiet biolife-operator 2>/dev/null && run systemctl restart biolife-operator
  systemctl is-enabled --quiet biolife-dashboard 2>/dev/null && run systemctl restart biolife-dashboard
  systemctl is-enabled --quiet biolife-dialer 2>/dev/null && run systemctl restart biolife-dialer
  say "  versiya: $(cat "$APP/VERSION" 2>/dev/null || echo "noma'lum")"
  [ "$ASTERISK_CHANGED" = 1 ] && say "  Asterisk fayllari qaytarildi — sokin paytda: sudo bash deploy/biolife/install.sh --reload"
  say "  ⚠ Ma'lumotlar (data/biolife.db: buyurtmalar, murojaatlar) va yozuvlar tiklanmadi — kerak bo'lsa: ORNATISH.md, 'Zaxiradan tiklash'"
}

detach() {
  step "Ajratish: Biolife Asterisk'dan uziladi, Biolife servislari to'xtaydi (Sun, Adamari va Kumush'ga tegilmaydi)"
  local f inc
  # avval chiquvchi: yangi call-file paydo bo'lmasin
  run systemctl disable --now biolife-dialer >/dev/null 2>&1 || true
  spool_revoke
  for f in pjsip extensions; do
    inc="${f}_biolife.conf"
    if grep -qE "^[[:space:]]*#include[[:space:]]+\"?${inc//./\\.}\"?" "$ETC_AST/$f.conf" 2>/dev/null; then
      run cp -p "$ETC_AST/$f.conf" "$ETC_AST/$f.conf.biolife-$(date +%Y%m%d_%H%M%S).bak"
      run sed -i -E "s|^([[:space:]]*#include[[:space:]]+\"?${inc//./\\.}\"?)|;\\1|" "$ETC_AST/$f.conf"
      say "  $f.conf: #include $inc izohga olindi"
      ASTERISK_CHANGED=1
    fi
  done
  idle_wait_biolife
  for f in biolife-health biolife-watchdog biolife-backup biolife-tozalash; do
    run systemctl disable --now "$f.timer" >/dev/null 2>&1 || true
  done
  run systemctl disable --now biolife-operator biolife-dashboard >/dev/null 2>&1 || true
  say "  Endi sokin paytda: sudo bash deploy/biolife/install.sh --reload  (yoki asterisk -rx 'core reload')."
  say "  Qayta ulash: sudo bash deploy/biolife/install.sh. Fayllar, ma'lumotlar va yozuvlar o'chirilmadi."
}

case "$MODE" in
  tekshir) gate_checks; if [ "$GATE_BAD" = 0 ]; then exit 0; else exit 1; fi ;;
  reload) asterisk_reload; exit 0 ;;
  orqaga) rollback; exit 0 ;;
  ajratish) detach; exit 0 ;;
esac

# ─────────────────────────── o'rnatish ───────────────────────────

[ "$DRY" = 1 ] && say "DRY-RUN: hech narsa o'zgartirilmaydi, faqat ko'rsatiladi."
step "1/10 .env va Telegram ogohlantirishlari"
[ -f "$ENVF" ] || die ".env yo'q: cp .env.example .env && chmod 600 .env && nano .env (ORNATISH.md)"
for f in "$SRC/sozlamalar.env" "$APP/sozlamalar.env"; do
  [ -e "$f" ] && die "$f bor — Biolife'da sozlamalar.env ishlatilmaydi (u .env dan ustun bo'lib, tekshiruvni chetlab o'tadi). Qiymatlarni .env ga ko'chirib, faylni o'chiring"
done
if [ "$DRY" = 1 ]; then
  [ "$(stat -c '%a' "$ENVF")" = 600 ] || warn ".env huquqi $(stat -c '%a' "$ENVF") — o'rnatishda 600 qilinadi"
else
  chmod 600 "$ENVF"
  sed -i 's/\r$//' "$ENVF" "$BDIR"/*.sh "$BDIR"/systemd/* "$BDIR"/asterisk/*.tmpl 2>/dev/null || true
fi
# POYDEVOR oltin qoida 3: ogohlantirish kanalisiz deploy — XATO (chetlab o'tish yo'q)
if ! has ALERT_TG_TOKEN || ! has ALERT_TG_CHAT; then
  cat >&2 <<'EOF'
  ⛔ .env da ALERT_TG_TOKEN va ALERT_TG_CHAT yo'q — o'rnatilmaydi (POYDEVOR oltin qoida 3: ogohlantirishsiz deploy yo'q).
     Bot, Asterisk, SIP yoki zaxira ishlamay qolsa sizga xabar keladigan Telegram kanali kerak:
       1) Telegram'da @BotFather -> /newbot -> tokenni ALERT_TG_TOKEN= ga yozing
       2) botga yozing (yoki guruhga qo'shing), keyin https://api.telegram.org/bot<TOKEN>/getUpdates dagi
          "chat":{"id":...} ni ALERT_TG_CHAT= ga yozing
EOF
  exit 1
fi
say "  ALERT_TG_TOKEN, ALERT_TG_CHAT: bor (qiymatlar ko'rsatilmaydi)"
if ! has GURUH_TG_TOKEN || ! has GURUH_TG_CHAT; then
  warn "GURUH_TG_TOKEN/GURUH_TG_CHAT bo'sh — buyurtma va murojaatlar kompaniya Telegram guruhiga BORMAYDI, faqat dashboard'da (SAVOLLAR L3)"
else
  say "  GURUH_TG_TOKEN, GURUH_TG_CHAT: bor (buyurtmalar guruhga)"
fi
case "$(val SIP_IN_USER)" in
  *"<"*|*">"*) warn "SIP_IN_USER hali namuna (<...>) — Asterisk bosqichi o'tkaziladi. Anketadagi SIP loginni .env ga yozing (SAVOLLAR T1-T3)" ;;
esac
# Bitta git manba (POYDEVOR oltin qoida 9): serverda qo'lda tahrir qilingan kod o'rnatilmaydi
GIT=(git -c safe.directory="$SRC" -C "$SRC")
if command -v git >/dev/null 2>&1 && "${GIT[@]}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  DIRTY="$("${GIT[@]}" status --porcelain --untracked-files=no 2>/dev/null || true)"
  if [ -n "$DIRTY" ]; then
    printf '%s\n' "$DIRTY" | head -n 10 | sed 's/^/     /'
    if [ "${BIOLIFE_MAJBUR:-0}" = 1 ]; then
      warn "$SRC da commit qilinmagan o'zgarishlar bor — BIOLIFE_MAJBUR=1, baribir davom etamiz"
    else
      die "$SRC da commit qilinmagan o'zgarishlar bor (serverda qo'lda tahrir yo'q). Commit qiling yoki: sudo BIOLIFE_MAJBUR=1 bash deploy/biolife/install.sh"
    fi
  fi
  say "  versiya: $("${GIT[@]}" describe --always --tags --dirty 2>/dev/null || echo "noma'lum")"
else
  warn "$SRC git repozitoriy emas — versiya noma'lum (git clone bilan ko'chirish tavsiya etiladi)"
fi
GATE_ARGS=()
for e in "${OTHER_ENVS[@]}"; do [ -f "$e" ] && GATE_ARGS+=(--boshqa-env "$e"); done
SIP=0
conf sip-tayyor --env "$ENVF" && SIP=1
if [ "$SIP" = 1 ] && [ -d "$ETC_AST" ]; then GATE_ARGS+=(--etc "$ETC_AST" --resolve); fi
conf tekshir --env "$ENVF" --app "$APP" "${GATE_ARGS[@]}" || die ".env / umumiy server tekshiruvi o'tmadi — yuqoridagi ⛔ qatorlarni tuzating"
BRIDGE_PORT="$(val BRIDGE_PORT)"
DASH_PORT="$(val DASHBOARD_PORT)"
DIALER=0
yes_ "$(val DIALER_YOQIQ)" && DIALER=1
ULASH=0
yes_ "$(val OPERATOR_ULASH)" && ULASH=1

step "2/10 Portlar (umumiy server: Adamari 9092/8088, Sun 9093/9094, Kumush 9095/8095)"
for p in 9092 9093 9094 9095 8088 8095; do
  o="$(port_owner "$p")"
  if [ -n "$o" ]; then say "  port $p: $o ishlatyapti"; else say "  port $p: bo'sh"; fi
done
check_port "$BRIDGE_PORT" "Biolife AudioSocket"
check_port "$DASH_PORT" "Biolife dashboard"

step "3/10 Paketlar"
PKGS=""
for p in python3-venv rsync acl; do
  dpkg -s "$p" >/dev/null 2>&1 || PKGS="$PKGS $p"
done
if has BIOLIFE_BACKUP_AGE_RECIPIENT && ! command -v age >/dev/null 2>&1; then PKGS="$PKGS age"; fi
if [ -n "$PKGS" ]; then
  export NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive
  run apt-get update -q
  # shellcheck disable=SC2086
  run apt-get install -y -q $PKGS
else
  say "  kerakli paketlar bor"
fi
if [ "$SIP" = 1 ]; then
  command -v asterisk >/dev/null 2>&1 || die "asterisk yo'q — bu Sun/Adamari serveri emasmi? (Biolife Asterisk o'rnatmaydi, mavjudini ishlatadi)"
  getent passwd asterisk >/dev/null || die "asterisk foydalanuvchisi yo'q"
fi
"$PY3" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' \
  || warn "tizim python3 $("$PY3" -V 2>&1) — Biolife Python 3.12 bilan sinalgan (Sun serveri bilan bir xil)"

step "4/10 Foydalanuvchi: $U (shell yo'q, Sun/Adamari/Kumush/asterisk guruhlarida emas)"
if id -u "$U" >/dev/null 2>&1; then
  say "  $U bor: $(id "$U")"
else
  run useradd --system --user-group --home-dir "$APP" --no-create-home --shell /usr/sbin/nologin "$U"
fi
for g in asterisk sunop sunspool kumush adamari adamarispool sudo adm systemd-journal; do
  if id -nG "$U" 2>/dev/null | tr ' ' '\n' | grep -qx "$g"; then run gpasswd -d "$U" "$g"; fi
done

step "5/10 Zaxira va kod: $SRC -> $APP"
[ -d "$APP" ] && make_backup
run install -d -m 750 "$APP"
if [ "$DRY" = 1 ]; then
  n="$(rsync -a --delete --dry-run --itemize-changes "${RSYNC_CHMOD[@]}" "${RSYNC_FILTER[@]}" "$SRC/" "$APP/" 2>/dev/null | grep -vc '^\.' || true)"
  say "  [dry-run] rsync: $n ta fayl o'zgaradi (deploy/sozla.sh, yangilash.sh, manba/ serverga bormaydi)"
else
  rsync -a --delete "${RSYNC_CHMOD[@]}" "${RSYNC_FILTER[@]}" "$SRC/" "$APP/"
  git -c safe.directory="$SRC" -C "$SRC" describe --always --tags --dirty > "$APP/VERSION" 2>/dev/null \
    || echo "noma'lum" > "$APP/VERSION"
  say "  versiya: $(cat "$APP/VERSION")"
fi
for d in data timing_logs tts_cache_voicelab tts_cache_live; do
  run install -d -m 750 "$APP/$d"
done

step "6/10 Python muhiti (biolife sifatida, venv) va tarmoqsiz sinovlar"
if [ "$DRY" = 1 ]; then
  say "  [dry-run] venv + pip install -r requirements.txt + python -m tests (biolife sifatida)"
else
  chown -R "$U:$U" "$APP"
  [ -x "$APP/venv/bin/python" ] || as_biolife /usr/bin/python3 -m venv "$APP/venv"
  as_biolife env HOME="$APP" PIP_NO_CACHE_DIR=1 "$APP/venv/bin/pip" install -q --upgrade pip
  as_biolife env HOME="$APP" PIP_NO_CACHE_DIR=1 "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt"
  # Tarmoqsiz sinovlar (POYDEVOR oltin qoida 9), biolife sifatida: o'tmasa — eski kod qaytariladi, servislar tegilmaydi
  if [ "${BIOLIFE_SINOVSIZ:-0}" = 1 ]; then
    warn "BIOLIFE_SINOVSIZ=1 — sinovlar o'tkazib yuborildi"
  else
    SINOV_LOG="$(mktemp /tmp/biolife_sinov.XXXXXX)"
    if as_biolife env HOME="$APP" PYTHONIOENCODING=utf-8 "$APP/venv/bin/python" -m tests > "$SINOV_LOG" 2>&1; then
      say "  sinovlar: $(grep -E "Jami:" "$SINOV_LOG" | tail -n1 | sed 's/^[[:space:]]*//')"
    else
      tail -n 25 "$SINOV_LOG" | sed 's/^/    /'
      if [ -f "$POINTER" ] && [ -d "$(cat "$POINTER")/app" ]; then
        rsync -a --delete "${RSYNC_CHMOD[@]}" --exclude /venv --exclude /data --exclude /.env --exclude '/tts_cache_*' \
          --exclude /timing_logs --exclude __pycache__ "$(cat "$POINTER")/app/" "$APP/"
        chown -R "$U:$U" "$APP"
        chmod 750 "$APP"
        chmod -R o-rwx "$APP"
        die "sinovlar o'tmadi — eski kod qaytarildi ($(cat "$POINTER")), servislar qayta ishga tushirilmadi. To'liq log: $SINOV_LOG"
      fi
      chmod 750 "$APP"
      chmod -R o-rwx "$APP"
      die "sinovlar o'tmadi (birinchi o'rnatish — servislar hali yoqilmagan). To'liq log: $SINOV_LOG"
    fi
  fi
fi

step "7/10 Asterisk (utel: kiruvchi + chiquvchi, yozuv$([ "$ULASH" = 1 ] && echo ", bosh operatorga ulash"))"
if [ "$SIP" = 0 ]; then
  say "  SIP_IN_SERVER/SIP_IN_USER bo'sh yoki namuna — o'tkazildi (anketadagi SIP login .env ga yozilgach qayta ishga tushiring)"
else
  IDENT="$(conf identify --env "$ENVF" --etc "$ETC_AST" --resolve)"
  AT="$(mktemp -d)"
  conf pjsip --env "$ENVF" --out "$AT/pjsip_biolife.conf" --identify "$IDENT" >/dev/null
  conf extensions --env "$ENVF" --out "$AT/extensions_biolife.conf" >/dev/null
  put_ast_file "$AT/pjsip_biolife.conf" pjsip_biolife.conf asterisk asterisk 400
  put_ast_file "$AT/extensions_biolife.conf" extensions_biolife.conf root root 644
  rm -rf "$AT"
  [ "$IDENT" = off ] && warn "identify o'chirildi: softswitch IP'si boshqa trunk bilan umumiy (kiruvchi faqat registratsiya orqali)"
  ensure_include "$ETC_AST/pjsip.conf" pjsip_biolife.conf
  ensure_include "$ETC_AST/extensions.conf" extensions_biolife.conf
  # Qo'ng'iroq ma'lumoti: Asterisk (egasi) yozadi, bot (biolife guruhi) o'qib o'chiradi; bot yozadigan <uuid>.next ni
  # Asterisk o'qiydi (default ACL u:asterisk:rw). Boshqa hech kim kira olmaydi (other::---)
  if [ -d "$CALLS_DIR" ]; then
    run chown asterisk:"$U" "$CALLS_DIR"
    run chmod 2770 "$CALLS_DIR"
  else
    run install -d -o asterisk -g "$U" -m 2770 "$CALLS_DIR"
  fi
  ensure_traverse "$CALLS_DIR"
  run setfacl -m "d:u::rw,d:g::rw,d:o::---,d:u:asterisk:rw,d:m::rw" "$CALLS_DIR"
  # Yozuvlar: Asterisk (MixMonitor) yozadi, dashboard (biolife) faqat o'qiydi, boshqalar ko'rmaydi. Default ACL:
  # Asterisk umask'idan qat'i nazar har yangi fayl 0640 asterisk:biolife. O'chirish — biolife-yozuv-tozalash (asterisk)
  # ota-papka (Asterisk paketida bor) yo'q bo'lsa — Asterisk'niki bo'lib yaratiladi (root:root 0750 bo'lib qolmasin)
  [ -d "$(dirname "$YOZUV_DIR")" ] || run install -d -o asterisk -g asterisk -m 750 "$(dirname "$YOZUV_DIR")"
  if [ -d "$YOZUV_DIR" ]; then
    run chown asterisk:"$U" "$YOZUV_DIR"
    run chmod 2750 "$YOZUV_DIR"
  else
    run install -d -o asterisk -g "$U" -m 2750 "$YOZUV_DIR"
  fi
  run setfacl -m "d:u::rw,d:g::r,d:o::---" "$YOZUV_DIR"
  if [ "$DRY" = 0 ]; then
    runuser -u "$U" -- test -w "$CALLS_DIR" -a -x "$CALLS_DIR" \
      || die "$U $CALLS_DIR ga yoza olmayapti (/var/lib/asterisk huquqlarini tekshiring: getfacl /var/lib/asterisk)"
    runuser -u asterisk -- test -w "$YOZUV_DIR" || die "asterisk $YOZUV_DIR ga yoza olmayapti (yozuv bo'lmaydi)"
  fi
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    for ip in $(conf sip-ips --env "$ENVF"); do
      run ufw allow from "$ip" to any port 5060 proto udp comment biolife-sip
      say "  ufw: SIP 5060/udp ruxsat — $ip"
    done
    ufw status 2>/dev/null | grep -q '10000:20000/udp' || run ufw allow 10000:20000/udp comment biolife-rtp
  else
    say "  ufw o'chiq — tegilmadi (tashqi firewall'da utel IP'laridan UDP 5060 va UDP 10000-20000 ochiq bo'lsin, T5)"
  fi
  if asterisk -rx "core show version" >/dev/null 2>&1; then
    ast "module show like audiosocket" | grep -qi audiosocket || warn "AudioSocket moduli topilmadi — Asterisk 18+ kerak"
    ast "module show like mixmonitor" | grep -qi mixmonitor || warn "app_mixmonitor moduli topilmadi — qo'ng'iroqlar YOZILMAYDI"
  else
    warn "Asterisk ishlamayapti (asterisk -rx javob bermadi)"
  fi
  # BIOLIFE_MAX_CALLS to'lganda (band) va ulashda javob bo'lmasa (operator_band) dialplan chaladigan iboralar
  [ -d "$SOUNDS_DIR" ] || run install -d -o root -g asterisk -m 755 "$SOUNDS_DIR"
  ls "$SOUNDS_DIR"/band.* >/dev/null 2>&1 \
    || warn "$SOUNDS_DIR/band.* yo'q — BIOLIFE_MAX_CALLS to'lganda mijoz iborasiz band signalini eshitadi (ORNATISH.md 8-bo'lim: ovoz_yasash.py)"
  if [ "$ULASH" = 1 ]; then
    ls "$SOUNDS_DIR"/operator_band.* >/dev/null 2>&1 \
      || warn "$SOUNDS_DIR/operator_band.* yo'q — bosh operator javob bermasa mijoz jimlikdan keyin uziladi (ORNATISH.md 8-bo'lim)"
  fi
fi

step "8/10 Chiquvchi qo'ng'iroqlar spool'i ($([ "$DIALER" = 1 ] && echo "DIALER_YOQIQ=1" || echo "o'chiq"))"
if [ "$DIALER" = 1 ]; then
  spool_setup
else
  spool_revoke
  say "  DIALER_YOQIQ=0 — biolife call-file spool'iga yoza olmaydi (ACL yo'q). Yoqish: ORNATISH.md 10-bo'lim"
fi

step "9/10 Servislar va timerlar"
for f in "${UNITS[@]}"; do
  run install -o root -g root -m 644 "$BDIR/systemd/$f" "$SYSTEMD_DIR/$f"
done
# Root ishlatadigan skriptlar — root:root nusxa, SRC dan (biolife yoza oladigan APP dan emas)
run install -o root -g root -m 755 "$BDIR/biolife-watchdog.sh" "$SBIN/biolife-watchdog"
run install -o root -g root -m 755 "$BDIR/backup.sh" "$SBIN/biolife-backup"
# Zaxira: papka (biolife-backup.service ReadWritePaths) va sozlama — SRC .env dan root fayliga (backup.sh biolife yoza
# oladigan $APP/.env ga ishonmaydi: biolife o'z age kalitini qo'yib, root zaxirasini o'ziga shifrlata olmasin)
run install -d -m 700 -o root -g root /var/backups/biolife /etc/biolife
if [ "$DRY" = 1 ]; then
  say "  [dry-run] /etc/biolife/backup.env (root 0600): BIOLIFE_BACKUP_AGE_RECIPIENT, KEEP_DAYS, SHIFRSIZ"
  say "  [dry-run] $TOZALASH_DROPIN/10-muddat.conf: yozuvlar $(val YOZUV_SAQLASH_KUN) kun saqlanadi"
else
  conf zaxira-env --env "$ENVF" --out /etc/biolife/backup.env
  install -d -m 755 -o root -g root "$TOZALASH_DROPIN"
  conf tozalash-env --env "$ENVF" --out "$TOZALASH_DROPIN/10-muddat.conf"
fi
# Alohida journal (LogNamespace=biolife): raqam, manzil va suhbat matni umumiy tizim journal'iga tushmaydi, 30 kun / 500 MB
run install -o root -g root -m 644 "$BDIR/journald@biolife.conf" /etc/systemd/journald@biolife.conf
SDV="$(systemctl --version 2>/dev/null | awk 'NR==1 {print $2}' || true)"
case "$SDV" in
  ''|*[!0-9]*) warn "systemd versiyasi aniqlanmadi — LogNamespace (>= 245) ishlamasa log umumiy journal'da" ;;
  *) [ "$SDV" -ge 245 ] || warn "systemd $SDV < 245: LogNamespace e'tiborsiz — Biolife logi umumiy journal'da (adm guruhini tekshiring)" ;;
esac
# biolife_health.py (biolife) faqat botni qayta ishga tushira oladi — boshqa hech narsa
SYSTEMCTL_BIN="$(command -v systemctl)"
if [ "$DRY" = 1 ]; then
  say "  [dry-run] /etc/sudoers.d/biolife-health: $U -> $SYSTEMCTL_BIN restart --no-block biolife-operator, kill --signal=SIGKILL biolife-operator"
else
  cat > /etc/sudoers.d/.biolife-health.tmp <<EOF
# BIOLIFE: biolife_health.py ($U) bot qotib qolsa uni qayta ishga tushiradi (faqat shu ikki buyruq)
$U ALL=(root) NOPASSWD: $SYSTEMCTL_BIN restart --no-block biolife-operator, $SYSTEMCTL_BIN kill --signal=SIGKILL biolife-operator
EOF
  if visudo -cf /etc/sudoers.d/.biolife-health.tmp >/dev/null 2>&1; then
    install -o root -g root -m 440 /etc/sudoers.d/.biolife-health.tmp /etc/sudoers.d/biolife-health
  else
    warn "sudoers fayli yaroqsiz — biolife_health restart qila olmaydi"
  fi
  rm -f /etc/sudoers.d/.biolife-health.tmp
fi
run systemctl daemon-reload
# OnCalendar qayta hisoblansin (POYDEVOR 7.5): enable + restart
for t in "${ALWAYS_TIMERS[@]}"; do
  run systemctl enable "$t.timer" >/dev/null 2>&1 || true
  run systemctl restart "$t.timer"
done

step "10/10 Bot, dashboard va dialer"
if [ "$DRY" = 1 ]; then
  say "  [dry-run] salom keshi (sun_operator.py --make-greeting), faol Biolife qo'ng'iroqlari tugashini kutish,"
  say "  [dry-run] systemctl restart biolife-operator; dashboard (DASHBOARD_USER + DASHBOARD_PAROL_HASH bo'lsa)"
  if [ "$DIALER" = 1 ]; then
    say "  [dry-run] biolife-dialer: enable + restart (biolife-chiquvchi Asterisk'da yuklangan bo'lsa, aks holda --reload dan keyin)"
  else
    say "  [dry-run] biolife-dialer: disable --now (DIALER_YOQIQ=0)"
  fi
else
  chown -R "$U:$U" "$APP"
  chmod 750 "$APP"
  chmod -R o-rwx "$APP"
  # .env birinchi baytidan yopiq (umask 077 bilan nusxa -> egasi -> atomar ko'chirish)
  ( umask 077 && cp "$ENVF" "$APP/.env.new" )
  chown "$U:$U" "$APP/.env.new"
  chmod 600 "$APP/.env.new"
  mv -f "$APP/.env.new" "$APP/.env"
  # Salom keshi ESKI bot hali xizmat qilayotganda yoziladi (restartdan keyin birinchi qo'ng'iroq kutmasin)
  as_biolife "$APP/venv/bin/python" sun_operator.py --make-greeting \
    || warn "salom keshga yozilmadi — bot salomni jonli aytadi (~0,5 s kechroq). VOICELAB_API_KEY ni tekshiring"
  # dialer avval to'xtaydi (yangi qo'ng'iroq boshlanmasin), keyin faol qo'ng'iroqlar kutiladi
  systemctl stop biolife-dialer >/dev/null 2>&1 || true
  idle_wait_biolife
  systemctl enable biolife-operator >/dev/null 2>&1
  systemctl restart biolife-operator
  if [ -f "$APP/dashboard_run.py" ] && has DASHBOARD_USER && has DASHBOARD_PAROL_HASH; then
    systemctl enable biolife-dashboard >/dev/null 2>&1
    systemctl restart biolife-dashboard
    say "  dashboard: YOQIQ (127.0.0.1:$DASH_PORT)"
  else
    systemctl disable --now biolife-dashboard >/dev/null 2>&1 || true
    warn "dashboard o'chiq: dashboard_run.py yo'q yoki DASHBOARD_USER/DASHBOARD_PAROL_HASH bo'sh"
  fi
  # Kompaniyalar boti (@Biolifeled_bot): token va kamida bitta ruxsat etilgan chat bo'lsa
  if [ -f "$APP/led_bot.py" ] && has LEDBOT_TOKEN && has LEDBOT_CHATS; then
    systemctl enable biolife-ledbot >/dev/null 2>&1
    systemctl restart biolife-ledbot
    say "  kompaniyalar boti: YOQIQ"
  else
    systemctl disable --now biolife-ledbot >/dev/null 2>&1 || true
    say "  kompaniyalar boti o'chiq (LEDBOT_TOKEN / LEDBOT_CHATS bo'sh)"
  fi
  PORT_UP=0
  for i in $(seq 1 30); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$BRIDGE_PORT") 2>/dev/null; then PORT_UP=1; break; fi
    sleep 2
  done
  if [ "$PORT_UP" = 1 ]; then
    check_port "$BRIDGE_PORT" "Biolife AudioSocket"
  else
    warn "bot porti $BRIDGE_PORT 60 s da ochilmadi — journalctl --namespace=biolife -u biolife-operator -n 50"
  fi
  # Chiquvchi: faqat DIALER_YOQIQ=1 VA Asterisk'da biolife-chiquvchi hozir yuklangan VA Asterisk fayllari shu
  # o'rnatishda o'zgarmagan bo'lsa (aks holda mijoz ko'targan qo'ng'iroq yuklanmagan kontekstga tushardi) — --reload yoqadi
  if [ "$DIALER" = 1 ]; then
    if [ "$ASTERISK_CHANGED" = 0 ] && dialer_live; then
      systemctl enable biolife-dialer >/dev/null 2>&1
      systemctl restart biolife-dialer
      say "  biolife-dialer: YOQIQ (DIALER_YOQIQ=1)"
    else
      systemctl disable --now biolife-dialer >/dev/null 2>&1 || true
      warn "biolife-dialer hali yoqilmadi: Asterisk fayllari o'zgardi yoki biolife-chiquvchi yuklanmagan — --reload dan keyin o'zi yoqiladi"
    fi
  else
    systemctl disable --now biolife-dialer >/dev/null 2>&1 || true
    say "  biolife-dialer: o'chiq (DIALER_YOQIQ=0; o'rnatilgan, yoqilmagan)"
  fi
  if has VOICELAB_API_KEY; then
    as_biolife "$APP/venv/bin/python" sun_operator.py --tekshir \
      || warn "VoiceLab tekshiruvi o'tmadi — yuqoridagi ⛔ qatorlarni ko'ring (kalit ruxsatlari, balans)"
  fi
  as_biolife "$APP/venv/bin/python" "$APP/deploy/biolife/biolife_health.py" --dry-run || true
  systemctl list-timers 'biolife-*' --no-pager || true
fi

SUMMARY="Tayyor."
[ "$WARNS" -gt 0 ] && SUMMARY="Tayyor (ogohlantirishlar: $WARNS — yuqoridagi ⚠ qatorlarni o'qing)."
[ "$DRY" = 1 ] && SUMMARY="Dry-run tugadi: hech narsa o'zgartirilmadi (ogohlantirishlar: $WARNS)."
cat <<EOF

$SUMMARY Keyingi qadamlar (ORNATISH.md):
  sudo -u $U $APP/venv/bin/python $APP/deploy/biolife/biolife_health.py --sinov "salom"   -> Telegram'ga sinov xabari
  sudo bash deploy/biolife/install.sh --tekshir                                            -> legacy-host gate
  journalctl --namespace=biolife -u biolife-operator -f                                   -> bot logi
EOF
if [ "$ASTERISK_CHANGED" = 1 ]; then
  cat <<'EOF'
  ⚠ Asterisk fayllari o'zgardi, lekin hali YUKLANMADI. Sokin paytda (faol qo'ng'iroq yo'q) EGASI o'zi:
      sudo bash deploy/biolife/install.sh --reload
    Eslatma: bitta SIP akkaunt faqat BIR joyda ro'yxatdan o'tadi — anketada "boshqa joyda ham: Ha" (SAVOLLAR T3).
EOF
fi
