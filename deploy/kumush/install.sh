#!/usr/bin/env bash
# KUMUSH NUR AI operatori: UMUMIY serverga (Sun-Hightech va Adamari ishlab turgan xostga) ajratilgan o'rnatish/yangilash.
# Idempotent: qayta ishga tushirish xavfsiz (yangilash ham shu buyruq). Sun'ning deploy/sozla.sh va yangilash.sh naqshlari,
# lekin xost darajasidagi narsalarga TEGMAYDI (swap, sysctl, needrestart, ufw siyosati, SSH, modules.conf, SIP transport,
# rtp.conf — ular Sun'niki). Sun/Adamari fayllaridan faqat asosiy pjsip.conf va extensions.conf ga bittadan "#include"
# qatori qo'shiladi (zaxira bilan). Asterisk'ni qayta yuklashni ("core reload") EGASI sokin paytda o'zi qiladi: --reload.
#
#   cd ~/kumush_nur && cp .env.example .env && chmod 600 .env && nano .env
#   sudo bash deploy/kumush/install.sh --dry-run    # nima qilinishini ko'rsatadi, hech narsa o'zgarmaydi
#   sudo bash deploy/kumush/install.sh              # o'rnatish yoki yangilash
#   sudo bash deploy/kumush/install.sh --reload     # Asterisk "core reload" (faol qo'ng'iroq yo'q paytda)
#   sudo bash deploy/kumush/install.sh --tekshir    # legacy-host gate tekshiruvlari (faqat o'qiydi)
#   sudo bash deploy/kumush/install.sh --orqaga     # oxirgi o'rnatishdan oldingi kod/unit/Asterisk fayllariga qaytish
#   sudo bash deploy/kumush/install.sh --ajratish   # Kumush'ni Asterisk'dan uzish (#include izohga) va servislarni to'xtatish
#
# Sir chiqarmaydi: .env, SIP paroli, tokenlar ekranga ham, logga ham yozilmaydi (faqat "bor/yo'q").
# DIQQAT: shu repodagi deploy/sozla.sh va yangilash.sh — Sun'niki (/opt/sunhightech ga yozadi). Kumush uchun FAQAT shu fayl.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
KDIR="$SRC/deploy/kumush"
APP=/opt/kumushnur
U=kumush
ENVF="$SRC/.env"
ETC_AST="${KUMUSH_ETC_ASTERISK:-/etc/asterisk}"
SYSTEMD_DIR=/etc/systemd/system
SBIN=/usr/local/sbin
ZAXIRA_DIR=/root/zaxira
POINTER=/root/.kumush_oxirgi_zaxira
PY3=/usr/bin/python3
CALLS_DIR=/var/lib/asterisk/calls_kumush
OTHER_ENVS=(/opt/sunhightech/.env /opt/adamari/.env)
UNITS=(kumush-operator.service kumush-dashboard.service kumush-sync.service kumush-specs.service
       kumush-health.service kumush-watchdog.service kumush-backup.service kumush-tozalash.service
       kumush-alert@.service kumush-sync.timer kumush-specs.timer kumush-health.timer kumush-watchdog.timer
       kumush-backup.timer kumush-tozalash.timer)
ALWAYS_TIMERS=(kumush-health kumush-watchdog kumush-backup kumush-tozalash)
# kodni ko'chirish: data/venv/.env/keshlar saqlanadi; Sun'ning deploy skriptlari va mijoz hujjatlari serverga bormaydi.
# .env.example (sirsiz namuna) ko'chiriladi: serverdagi sinovlar (test_kumush_deploy, test_sozlash) uni tekshiradi
# --chmod: SRC dagi 755/644 huquqlar ko'chmasin — kod va hujjatlar birinchi baytidan "boshqalar"ga yopiq (sinov paytida
# ham, sinov o'tmasa ham); bajariladigan bitlar saqlanadi
RSYNC_CHMOD=(--chmod=Dg-w,o-rwx,Fg-w,o-rwx)
RSYNC_FILTER=(--include /.env.example --exclude /.git --exclude /venv --exclude /data --exclude /.env --exclude '/.env.*'
              --exclude __pycache__
              --exclude '/tts_cache_*' --exclude /timing_logs --exclude /sinov_natijalari --exclude /_work
              --exclude /_sinov --exclude /manba --exclude '/*.bat' --exclude /yangilash.sh --exclude /VERSION
              --include /deploy/ --include '/deploy/kumush/***' --exclude '/deploy/*')

MODE=install
DRY=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --reload) MODE=reload ;;
    --tekshir) MODE=tekshir ;;
    --orqaga) MODE=orqaga ;;
    --ajratish) MODE=ajratish ;;
    -h|--yordam|--help) sed -n '2,19p' "$0"; exit 0 ;;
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
conf() { "$PY3" -I "$KDIR/kumush_conf.py" "$@"; }
val()  { conf qiymat --env "$ENVF" "$1"; }
has()  { conf bormi --env "$ENVF" "$1"; }
yes_() { case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in 1|true|yes|ha) return 0 ;; *) return 1 ;; esac; }
ast()  { timeout 10 asterisk -rx "$1" 2>/dev/null || true; }
as_kumush() { (cd "$APP" && runuser -u "$U" -- "$@"); }

[ "$(id -u)" = 0 ] || die "root kerak: sudo bash deploy/kumush/install.sh${*:+ $*}"
[ -x "$PY3" ] || die "$PY3 yo'q (apt install python3)"
umask 027
exec 9>/run/kumush-install.lock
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

# check_port PORT NOM — bo'sh yoki kumush'niki (faqat 127.0.0.1 da) bo'lishi shart
check_port() {
  local owner addrs
  owner="$(port_owner "$1")"
  if [ -z "$owner" ]; then
    say "  port $1 ($2): bo'sh"
  elif [ "$owner" = "$U" ]; then
    addrs="$(ss -Hltn "sport = :$1" 2>/dev/null | awk '{print $4}' | sort -u | tr '\n' ' ')"
    if printf '%s\n' $addrs | grep -qvE '^(127\.0\.0\.1|\[::1\]):'; then
      die "port $1 ($2) kumush'da, lekin tashqi manzilda ochiq: $addrs — faqat 127.0.0.1 bo'lishi kerak"
    fi
    say "  port $1 ($2): kumush ishlatyapti, $addrs (qayta o'rnatish)"
  else
    die "port $1 ($2) band: '$owner' foydalanuvchisi ishlatyapti. Umumiy server: Adamari 9092, Sun 9093 — Kumush'ga boshqa port (.env)"
  fi
}

kumush_calls() { ast "core show channels concise" | grep -c '^PJSIP/kumush-in-' || true; }
all_calls()    { ast "core show channels count" | awk '/active channel/ {print $1; exit}'; }

# Faol Kumush qo'ng'iroqlari tugashini kutadi (har 5 s, 10 daqiqagacha). Sun/Adamari qo'ng'iroqlariga ta'sir yo'q
idle_wait_kumush() {
  local i n=0
  command -v asterisk >/dev/null 2>&1 || return 0
  systemctl is-active --quiet kumush-operator 2>/dev/null || return 0
  for i in $(seq 1 120); do
    n="$(kumush_calls)"
    n="${n:-0}"
    [ "$n" -eq 0 ] 2>/dev/null && return 0
    [ "$i" = 1 ] && say "  faol Kumush qo'ng'iroqlari: $n — tugashini kutyapman (10 daqiqagacha)"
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
  bak="$main.kumush-$(date +%Y%m%d_%H%M%S).bak"
  run cp -p "$main" "$bak"
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] $(basename "$main") oxiriga qo'shiladi: #include $inc"
  else
    printf '\n; KUMUSH NUR AI operator (deploy/kumush/install.sh) — o'\''chirish: install.sh --ajratish\n#include %s\n' "$inc" >> "$main"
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
    if [ "$name" = extensions_kumush.conf ] && [ -f "$dst" ]; then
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

make_backup() {
  local ts b f
  ts="$(date +%Y%m%d_%H%M%S)"
  b="$ZAXIRA_DIR/kumush_$ts"
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] zaxira: $b (kod, .env, unitlar, root skriptlari, Asterisk kumush fayllari)"
    return 0
  fi
  install -d -m 700 "$ZAXIRA_DIR" "$b" "$b/app" "$b/units" "$b/sbin" "$b/asterisk"
  [ -d "$APP" ] && rsync -a --exclude /venv --exclude /data --exclude /.env --exclude '/tts_cache_*' \
    --exclude /timing_logs --exclude __pycache__ "$APP/" "$b/app/"
  [ -f "$APP/.env" ] && cp -p "$APP/.env" "$b/env"
  for f in "${UNITS[@]}"; do
    [ -f "$SYSTEMD_DIR/$f" ] && cp -p "$SYSTEMD_DIR/$f" "$b/units/"
  done
  [ -d "$SYSTEMD_DIR/kumush-sync.service.d" ] && cp -rp "$SYSTEMD_DIR/kumush-sync.service.d" "$b/units/"
  for f in kumush-watchdog kumush-backup; do
    [ -f "$SBIN/$f" ] && cp -p "$SBIN/$f" "$b/sbin/"
  done
  for f in pjsip_kumush.conf extensions_kumush.conf; do
    [ -f "$ETC_AST/$f" ] && cp -p "$ETC_AST/$f" "$b/asterisk/"
  done
  echo "$b" > "$POINTER"
  chmod 600 "$POINTER"
  # oxirgi 10 ta zaxira saqlanadi
  find "$ZAXIRA_DIR" -maxdepth 1 -mindepth 1 -type d -name 'kumush_*' | sort | head -n -10 | xargs -r rm -rf
  say "  zaxira: $b"
}

# ─────────────────────────── legacy-host gate (--tekshir) ───────────────────────────

GATE_BAD=0
ok_()  { printf '  ✅ %s\n' "$*"; }
bad_() { printf '  ⛔ %s\n' "$*"; GATE_BAD=$((GATE_BAD + 1)); }
note_() { printf '  ⚠ %s\n' "$*"; }

# Boshqa kompaniyalar foydalanuvchilari: Sun va Adamari papkalari egalari va servislari User=
other_users() {
  {
    for d in /opt/sunhightech /opt/adamari /opt/adamari_*; do
      [ -e "$d" ] && stat -c '%U' "$d"
    done
    for s in sun-operator sun-dialer sun-wss adamari-aisha adamari-operator adamari-ozovoz; do
      systemctl show -p User --value "$s" 2>/dev/null || true
    done
  } 2>/dev/null | grep -vE '^(|root|kumush|UNKNOWN)$' | sort -u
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
  step "Legacy-host gate: Kumush, Sun va Adamari bir-birining fayl va portlariga kira olmaydi"
  local g mode sh u
  if ! id -u "$U" >/dev/null 2>&1; then
    bad_ "$U foydalanuvchisi yo'q (avval install.sh)"
    return 0
  fi
  say "  $(id "$U")"
  for g in $(id -nG "$U"); do
    case "$g" in
      "$U") ;;
      asterisk|sunop|sunspool|adamari*|sudo|adm|wheel) bad_ "$U '$g' guruhida — chiqaring: gpasswd -d $U $g" ;;
      *) note_ "$U '$g' guruhida — kerakmi?" ;;
    esac
  done
  sh="$(getent passwd "$U" | cut -d: -f7)"
  case "$sh" in */nologin|*/false) ok_ "$U shell: $sh (kirib bo'lmaydi)" ;; *) bad_ "$U shell: $sh — nologin bo'lsin" ;; esac
  mode="$(stat -c '%U:%G %a' "$APP" 2>/dev/null || echo yo\'q)"
  [ "$mode" = "$U:$U 750" ] && ok_ "$APP: $mode" || bad_ "$APP: $mode (kumush:kumush 750 bo'lishi kerak)"
  mode="$(stat -c '%U:%G %a' "$APP/.env" 2>/dev/null || echo yo\'q)"
  [ "$mode" = "$U:$U 600" ] && ok_ "$APP/.env: $mode" || bad_ "$APP/.env: $mode (kumush:kumush 600 bo'lishi kerak)"
  if [ -f "$ETC_AST/pjsip_kumush.conf" ]; then
    mode="$(stat -c '%U:%G %a' "$ETC_AST/pjsip_kumush.conf")"
    case "$mode" in asterisk:*\ 400|root:*\ 400) ok_ "pjsip_kumush.conf: $mode (asterisk guruhi ham o'qiy olmaydi)" ;;
      *) bad_ "pjsip_kumush.conf: $mode (asterisk 0400 bo'lishi kerak: parol bor)" ;; esac
  fi
  if [ -d "$CALLS_DIR" ]; then
    mode="$(stat -c '%U:%G %a' "$CALLS_DIR")"
    [ "$mode" = "asterisk:$U 2770" ] && ok_ "$CALLS_DIR: $mode" || bad_ "$CALLS_DIR: $mode (asterisk:kumush 2770 bo'lishi kerak)"
  fi
  # Kumush -> Sun/Adamari
  for p in /opt/sunhightech/.env /opt/sunhightech/data/sun.db "$ETC_AST/pjsip_sun.conf" "$ETC_AST/pjsip.conf" \
           /var/lib/asterisk/calls_sun /var/lib/asterisk/calls /opt/adamari/.env /opt/adamari; do
    cannot_read "$U" "$p"
  done
  # Sun/Adamari -> Kumush
  for u in $(other_users); do
    for p in "$APP/.env" "$APP/data" "$ETC_AST/pjsip_kumush.conf" "$CALLS_DIR"; do
      cannot_read "$u" "$p"
    done
  done
  # Journal (bot logi: raqam va suhbat matni) — adm / systemd-journal guruhidagi istalgan foydalanuvchi o'qiy oladi
  for g in adm systemd-journal; do
    local members
    members=" $(getent group "$g" | cut -d: -f4 | tr ',' ' ') "
    for u in $(other_users); do
      case "$members" in *" $u "*) bad_ "$u '$g' guruhida — Kumush journal'ini (raqam, suhbat) o'qiy oladi: gpasswd -d $u $g" ;; esac
    done
  done
  # Chiquvchi qo'ng'iroq yo'llari: Asterisk CLI soketi va call-file spool — boshqa foydalanuvchi Kumush liniyasidan
  # qo'ng'iroq qila olmasin (trunk'da aor yo'q, lekin Uztelecom'da ham chiquvchi bloklangan bo'lishi shart)
  local ctl spool cg
  ctl="$(ls -d /var/run/asterisk/asterisk.ctl /run/asterisk/asterisk.ctl 2>/dev/null | head -n1 || true)"
  spool=/var/spool/asterisk/outgoing
  for p in "$ctl" "$spool"; do
    [ -n "$p" ] && [ -e "$p" ] && say "  $(stat -c '%U:%G %a' "$p") $p"
  done
  cg="$( [ -n "$ctl" ] && [ -e "$ctl" ] && stat -c '%G' "$ctl" || true)"
  for u in $(other_users); do
    if [ -n "$cg" ] && [ "$cg" != root ] && id -nG "$u" 2>/dev/null | tr ' ' '\n' | grep -qx "$cg"; then
      bad_ "$u '$cg' guruhida — Asterisk CLI ($ctl) orqali Kumush liniyasidan Dial()/Originate qila oladi"
    fi
    if [ -d "$spool" ] && runuser -u "$u" -- test -w "$spool" 2>/dev/null; then
      bad_ "$u $spool ga yoza oladi — call-file bilan har qanday trunk'dan qo'ng'iroq qilishi mumkin"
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
  ss -Hltnp 2>/dev/null | awk '$4 ~ /:(9092|9093|9094|9095|8088|8095|5432)$/' | sed 's/^/    /' || true
  for p in "$(val BRIDGE_PORT 2>/dev/null || echo 9095)" "$(val DASHBOARD_PORT 2>/dev/null || echo 8095)"; do
    local o a
    o="$(port_owner "$p")"
    a="$(ss -Hltn "sport = :$p" 2>/dev/null | awk '{print $4}' | sort -u | tr '\n' ' ')"
    if [ -z "$o" ]; then note_ "port $p hozir ochiq emas (servis ishlamayaptimi?)"
    elif [ "$o" != "$U" ]; then bad_ "port $p egasi: $o (kumush bo'lishi kerak)"
    elif printf '%s\n' $a | grep -qvE '^(127\.0\.0\.1|\[::1\]):'; then bad_ "port $p tashqi manzilda: $a"
    else ok_ "port $p: kumush, $a"; fi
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
  # PostgreSQL
  if id -u postgres >/dev/null 2>&1 && command -v psql >/dev/null 2>&1; then
    local su la
    su="$(runuser -u postgres -- psql -XtAqc "SELECT rolsuper FROM pg_roles WHERE rolname = 'kumush_app'" 2>/dev/null || true)"
    case "$su" in f) ok_ "PostgreSQL: kumush_app superuser emas" ;; t) bad_ "PostgreSQL: kumush_app SUPERUSER" ;; *) note_ "PostgreSQL: kumush_app yo'q" ;; esac
    la="$(runuser -u postgres -- psql -XtAqc "SHOW listen_addresses" 2>/dev/null || true)"
    case "$la" in localhost|127.0.0.1|"127.0.0.1,::1"|"localhost,127.0.0.1"|"") ok_ "PostgreSQL listen_addresses: ${la:-socket}" ;;
      *) note_ "PostgreSQL listen_addresses='$la' — tashqi tarmoqqa ochiq bo'lishi mumkin (pg_hba.conf ni tekshiring)" ;; esac
  fi
  say ""
  say "  Bitta SIP akkaunt faqat BIR joyda ro'yxatdan o'tadi: ofis IP-telefoni, softfon yoki eski ATS'dan o'chirilganini"
  say "  Uztelecom/kompaniya bilan tasdiqlang (bu skript faqat shu serverdagi sozlamalarni ko'ra oladi)."
  if [ "$GATE_BAD" = 0 ]; then say "  Natija: ✅ gate o'tdi"; else say "  Natija: ⛔ $GATE_BAD ta muammo"; fi
}

# ─────────────────────────── Asterisk reload (--reload) ───────────────────────────

asterisk_reload() {
  step "Asterisk core reload (Sun va Adamari ham qayta o'qiladi — faol qo'ng'iroqlar uzilmaydi, lekin sokin payt tanlang)"
  command -v asterisk >/dev/null 2>&1 || die "asterisk yo'q"
  [ -f "$ETC_AST/pjsip_kumush.conf" ] || [ -f "$ETC_AST/extensions_kumush.conf" ] || die "Kumush fayllari yo'q — avval install.sh"
  local i n=""
  if [ "$DRY" = 1 ]; then
    say "  [dry-run] serverda hozir faol kanallar: $(all_calls || true); 0 bo'lishi kutiladi, keyin: asterisk -rx \"core reload\""
    return 0
  fi
  for i in $(seq 1 120); do
    n="$(all_calls)"
    [ "${n:-x}" = 0 ] && break
    [ "$i" = 1 ] && say "  serverda faol kanallar: ${n:-?} (Sun/Adamari/Kumush) — 0 bo'lishini kutyapman (10 daqiqagacha)"
    sleep 5
  done
  [ "${n:-x}" = 0 ] || die "10 daqiqada faol kanallar tugamadi (${n:-?}) — keyinroq, sokinroq paytda qayta urining"
  asterisk -rx "core reload"
  sleep 5
  say "  registratsiya:"
  ast "pjsip show registrations" | grep -E 'kumush-in' | sed 's/^/    /' || say "    (kumush-in registratsiyasi yo'q — IP-auth yoki SIP sozlanmagan)"
  say "  endpoint:"
  ast "pjsip show endpoint kumush-in" | grep -E 'Endpoint:|Contact:|Identify:' | head -n 5 | sed 's/^/    /' || true
  ast "dialplan show kumush-kiruvchi" | grep -qE "kumush-kiruvchi" && say "  dialplan: kumush-kiruvchi yuklandi" \
    || warn "dialplan kumush-kiruvchi ko'rinmadi — asterisk -rx 'dialplan show kumush-kiruvchi'"
  ast "module show like audiosocket" | grep -qi audiosocket || warn "AudioSocket moduli yo'q (Asterisk 18+ kerak)"
  [ -x "$SBIN/kumush-watchdog" ] && "$SBIN/kumush-watchdog" >/dev/null 2>&1 || true
  say "  Keyingi qadam: o'z telefoningizdan sinov qo'ng'irog'i (ORNATISH.md, 6-bo'lim)"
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
  run rm -rf "$SYSTEMD_DIR/kumush-sync.service.d"
  [ -d "$b/units/kumush-sync.service.d" ] && run cp -rp "$b/units/kumush-sync.service.d" "$SYSTEMD_DIR/"
  for name in kumush-watchdog kumush-backup; do
    [ -f "$b/sbin/$name" ] && run install -o root -g root -m 755 "$b/sbin/$name" "$SBIN/$name"
  done
  for name in pjsip_kumush.conf extensions_kumush.conf; do
    if [ -f "$b/asterisk/$name" ] && ! cmp -s "$b/asterisk/$name" "$ETC_AST/$name" 2>/dev/null; then
      if [ "$name" = pjsip_kumush.conf ]; then put_ast_file "$b/asterisk/$name" "$name" asterisk asterisk 400
      else put_ast_file "$b/asterisk/$name" "$name" root root 644; fi
    fi
  done
  run systemctl daemon-reload
  run chown -R "$U:$U" "$APP"
  run chmod 750 "$APP"
  run chmod -R o-rwx "$APP"
  idle_wait_kumush
  systemctl is-enabled --quiet kumush-operator 2>/dev/null && run systemctl restart kumush-operator
  systemctl is-enabled --quiet kumush-dashboard 2>/dev/null && run systemctl restart kumush-dashboard
  say "  versiya: $(cat "$APP/VERSION" 2>/dev/null || echo "noma'lum")"
  [ "$ASTERISK_CHANGED" = 1 ] && say "  Asterisk fayllari qaytarildi — sokin paytda: sudo bash deploy/kumush/install.sh --reload"
  say "  ⚠ Ma'lumotlar (data/kumush.db, PostgreSQL) tiklanmadi — kerak bo'lsa: ORNATISH.md, 'Zaxiradan tiklash'"
}

detach() {
  step "Ajratish: Kumush Asterisk'dan uziladi, Kumush servislari to'xtaydi (Sun va Adamari'ga tegilmaydi)"
  local f inc
  for f in pjsip extensions; do
    inc="${f}_kumush.conf"
    if grep -qE "^[[:space:]]*#include[[:space:]]+\"?${inc//./\\.}\"?" "$ETC_AST/$f.conf" 2>/dev/null; then
      run cp -p "$ETC_AST/$f.conf" "$ETC_AST/$f.conf.kumush-$(date +%Y%m%d_%H%M%S).bak"
      run sed -i -E "s|^([[:space:]]*#include[[:space:]]+\"?${inc//./\\.}\"?)|;\\1|" "$ETC_AST/$f.conf"
      say "  $f.conf: #include $inc izohga olindi"
      ASTERISK_CHANGED=1
    fi
  done
  idle_wait_kumush
  for f in kumush-health kumush-watchdog kumush-sync kumush-specs kumush-backup kumush-tozalash; do
    run systemctl disable --now "$f.timer" >/dev/null 2>&1 || true
  done
  run systemctl disable --now kumush-operator kumush-dashboard >/dev/null 2>&1 || true
  say "  Endi sokin paytda: sudo bash deploy/kumush/install.sh --reload  (yoki asterisk -rx 'core reload')."
  say "  Qayta ulash: sudo bash deploy/kumush/install.sh. Fayllar va ma'lumotlar o'chirilmadi."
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
  [ -e "$f" ] && die "$f bor — Kumush'da sozlamalar.env ishlatilmaydi (u .env dan ustun bo'lib, tekshiruvni chetlab o'tadi). Qiymatlarni .env ga ko'chirib, faylni o'chiring"
done
if [ "$DRY" = 1 ]; then
  [ "$(stat -c '%a' "$ENVF")" = 600 ] || warn ".env huquqi $(stat -c '%a' "$ENVF") — o'rnatishda 600 qilinadi"
else
  chmod 600 "$ENVF"
  sed -i 's/\r$//' "$ENVF" "$KDIR"/*.sh "$KDIR"/systemd/* "$KDIR"/asterisk/*.tmpl "$KDIR"/*.sql 2>/dev/null || true
fi
# POYDEVOR oltin qoida 3: ogohlantirish kanalisiz deploy — XATO (chetlab o'tish yo'q)
if ! has ALERT_TG_TOKEN || ! has ALERT_TG_CHAT; then
  cat >&2 <<'EOF'
  ⛔ .env da ALERT_TG_TOKEN va ALERT_TG_CHAT yo'q — o'rnatilmaydi (POYDEVOR oltin qoida 3: ogohlantirishsiz deploy yo'q).
     Bot, Asterisk, SIP yoki OX sinxroni ishlamay qolsa sizga xabar keladigan Telegram kanali kerak:
       1) Telegram'da @BotFather -> /newbot -> tokenni ALERT_TG_TOKEN= ga yozing
       2) botga yozing (yoki guruhga qo'shing), keyin https://api.telegram.org/bot<TOKEN>/getUpdates dagi
          "chat":{"id":...} ni ALERT_TG_CHAT= ga yozing
EOF
  exit 1
fi
say "  ALERT_TG_TOKEN, ALERT_TG_CHAT: bor (qiymatlar ko'rsatilmaydi)"
# Bitta git manba (POYDEVOR oltin qoida 9): serverda qo'lda tahrir qilingan kod o'rnatilmaydi
GIT=(git -c safe.directory="$SRC" -C "$SRC")
if command -v git >/dev/null 2>&1 && "${GIT[@]}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  DIRTY="$("${GIT[@]}" status --porcelain --untracked-files=no 2>/dev/null || true)"
  if [ -n "$DIRTY" ]; then
    printf '%s\n' "$DIRTY" | head -n 10 | sed 's/^/     /'
    if [ "${KUMUSH_MAJBUR:-0}" = 1 ]; then
      warn "$SRC da commit qilinmagan o'zgarishlar bor — KUMUSH_MAJBUR=1, baribir davom etamiz"
    else
      die "$SRC da commit qilinmagan o'zgarishlar bor (serverda qo'lda tahrir yo'q). Commit qiling yoki: sudo KUMUSH_MAJBUR=1 bash deploy/kumush/install.sh"
    fi
  fi
  say "  versiya: $("${GIT[@]}" describe --always --tags --dirty 2>/dev/null || echo "noma'lum")"
else
  warn "$SRC git repozitoriy emas — versiya noma'lum (git clone bilan ko'chirish tavsiya etiladi)"
fi
GATE_ARGS=()
for e in "${OTHER_ENVS[@]}"; do [ -f "$e" ] && GATE_ARGS+=(--boshqa-env "$e"); done
SIP=0
if has SIP_IN_SERVER && has SIP_IN_USER; then SIP=1; fi
if [ "$SIP" = 1 ] && [ -d "$ETC_AST" ]; then GATE_ARGS+=(--etc "$ETC_AST" --resolve); fi
conf tekshir --env "$ENVF" --app "$APP" "${GATE_ARGS[@]}" || die ".env / umumiy server tekshiruvi o'tmadi — yuqoridagi ⛔ qatorlarni tuzating"
BRIDGE_PORT="$(val BRIDGE_PORT)"
DASH_PORT="$(val DASHBOARD_PORT)"
step "2/10 Portlar (umumiy server: Adamari 9092, Sun 9093, Sun WSS 9094)"
for p in 9092 9093; do
  o="$(port_owner "$p")"
  if [ -n "$o" ]; then say "  port $p: $o ishlatyapti"; else say "  port $p: bo'sh"; fi
done
check_port "$BRIDGE_PORT" "Kumush AudioSocket"
check_port "$DASH_PORT" "Kumush dashboard"

step "3/10 Paketlar"
PKGS=""
for p in python3-venv rsync postgresql postgresql-contrib; do
  dpkg -s "$p" >/dev/null 2>&1 || PKGS="$PKGS $p"
done
if has KUMUSH_BACKUP_AGE_RECIPIENT && ! command -v age >/dev/null 2>&1; then PKGS="$PKGS age"; fi
if [ -n "$PKGS" ]; then
  export NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive
  run apt-get update -q
  # shellcheck disable=SC2086
  run apt-get install -y -q $PKGS
else
  say "  kerakli paketlar bor"
fi
if [ "$SIP" = 1 ]; then
  command -v asterisk >/dev/null 2>&1 || die "asterisk yo'q — bu Sun serveri emasmi? (Kumush Asterisk o'rnatmaydi, Sun'nikini ishlatadi)"
  getent passwd asterisk >/dev/null || die "asterisk foydalanuvchisi yo'q"
fi
"$PY3" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' \
  || warn "tizim python3 $("$PY3" -V 2>&1) — Kumush Python 3.12 bilan sinalgan (Sun serveri bilan bir xil)"

step "4/10 Foydalanuvchi: $U (shell yo'q, Sun/Adamari/asterisk guruhlarida emas)"
if id -u "$U" >/dev/null 2>&1; then
  say "  $U bor: $(id "$U")"
else
  run useradd --system --user-group --home-dir "$APP" --no-create-home --shell /usr/sbin/nologin "$U"
fi
for g in asterisk sunop sunspool adamari adamarispool sudo adm; do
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
# OX Excel eksportlari papkasi (sunop.config standarti: data/ox_excel) — token kelguncha egasi shu yerga yuklaydi
EXCEL_DIR="$(val OX_EXCEL_DIR)"
run install -d -m 750 "${EXCEL_DIR:-$APP/data/ox_excel}"

step "6/10 Python muhiti (kumush sifatida, venv)"
if [ "$DRY" = 1 ]; then
  say "  [dry-run] venv + pip install -r requirements.txt (kumush sifatida)"
else
  chown -R "$U:$U" "$APP"
  [ -x "$APP/venv/bin/python" ] || as_kumush /usr/bin/python3 -m venv "$APP/venv"
  as_kumush env HOME="$APP" PIP_NO_CACHE_DIR=1 "$APP/venv/bin/pip" install -q --upgrade pip
  as_kumush env HOME="$APP" PIP_NO_CACHE_DIR=1 "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt"
  # Tarmoqsiz sinovlar (POYDEVOR oltin qoida 9), kumush sifatida: o'tmasa — eski kod qaytariladi, servislar tegilmaydi
  if [ "${KUMUSH_SINOVSIZ:-0}" = 1 ]; then
    warn "KUMUSH_SINOVSIZ=1 — sinovlar o'tkazib yuborildi"
  else
    SINOV_LOG="$(mktemp /tmp/kumush_sinov.XXXXXX)"
    if as_kumush env HOME="$APP" PYTHONIOENCODING=utf-8 "$APP/venv/bin/python" -m tests > "$SINOV_LOG" 2>&1; then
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

step "7/10 PostgreSQL: kumush_app (superuser emas), kumush_nur, pg_trgm, sxema"
[ -f "$SRC/sql/001_katalog.sql" ] || die "sql/001_katalog.sql yo'q (katalog sxemasi) — kodni yangilang"
if [ "$DRY" = 1 ]; then
  conf db-tayyorla --env "$ENVF" --dry-run
  say "  [dry-run] runuser -u postgres -- psql < postgres_setup.sql (parol stdin orqali)"
else
  systemctl is-active --quiet postgresql || systemctl enable --now postgresql
  PRE="$(mktemp)"
  PGT="$(mktemp -d)"
  trap 'rm -rf "$PRE" "$PGT"' EXIT
  conf db-tayyorla --env "$ENVF" --prelude "$PRE"
  install -d -m 755 "$PGT/deploy/kumush" "$PGT/sql"
  install -m 644 "$KDIR/postgres_setup.sql" "$PGT/deploy/kumush/"
  install -m 644 "$SRC"/sql/*.sql "$PGT/sql/"
  chmod 755 "$PGT"
  # parol faqat stdin'da (prelude: \set kumush_parol '...'); psql chiqishida parol bo'lsa ****** qilinadi
  if ! { cat "$PRE"; printf '\\i %s\n' "$PGT/deploy/kumush/postgres_setup.sql"; } \
      | (cd / && runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -d postgres 2>&1) | conf mask --prelude "$PRE"; then
    die "PostgreSQL sozlamasi o'tmadi (yuqoridagi xato). Hech narsa yarim qolmaydi: sxema bitta tranzaksiyada"
  fi
  rm -rf "$PRE" "$PGT"
  trap - EXIT
  LA="$(runuser -u postgres -- psql -XtAqc "SHOW listen_addresses" 2>/dev/null || true)"
  case "$LA" in localhost|127.0.0.1|"127.0.0.1,::1"|"localhost,127.0.0.1"|"") say "  listen_addresses: ${LA:-socket} (faqat lokal)" ;;
    *) warn "PostgreSQL listen_addresses='$LA' — tashqi tarmoqqa ochiq bo'lishi mumkin (Kumush faqat 127.0.0.1 ishlatadi; pg_hba.conf ni tekshiring)" ;; esac
fi

step "8/10 Asterisk (Uztelecom, faqat kiruvchi)"
if [ "$SIP" = 0 ]; then
  say "  SIP_IN_SERVER/SIP_IN_USER bo'sh — o'tkazildi (Uztelecom SIP varaqasi kelgach .env ni to'ldirib, qayta ishga tushiring)"
else
  IDENT="$(conf identify --env "$ENVF" --etc "$ETC_AST" --resolve)"
  AT="$(mktemp -d)"
  conf pjsip --env "$ENVF" --out "$AT/pjsip_kumush.conf" --identify "$IDENT" >/dev/null
  conf extensions --env "$ENVF" --out "$AT/extensions_kumush.conf" >/dev/null
  put_ast_file "$AT/pjsip_kumush.conf" pjsip_kumush.conf asterisk asterisk 400
  put_ast_file "$AT/extensions_kumush.conf" extensions_kumush.conf root root 644
  rm -rf "$AT"
  [ "$IDENT" = off ] && warn "identify o'chirildi: softswitch IP'si boshqa trunk bilan umumiy (kiruvchi faqat registratsiya orqali)"
  ensure_include "$ETC_AST/pjsip.conf" pjsip_kumush.conf
  ensure_include "$ETC_AST/extensions.conf" extensions_kumush.conf
  # Qo'ng'iroq ma'lumoti: Asterisk (egasi) yozadi, bot (kumush guruhi) o'qib o'chiradi; boshqa hech kim kira olmaydi
  if [ -d "$CALLS_DIR" ]; then
    run chown asterisk:"$U" "$CALLS_DIR"
    run chmod 2770 "$CALLS_DIR"
  else
    run install -d -o asterisk -g "$U" -m 2770 "$CALLS_DIR"
  fi
  if [ "$DRY" = 0 ]; then
    runuser -u "$U" -- test -w "$CALLS_DIR" -a -x "$CALLS_DIR" \
      || die "$U $CALLS_DIR ga yoza olmayapti (/var/lib/asterisk huquqlarini tekshiring)"
  fi
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    for ip in $(conf sip-ips --env "$ENVF"); do
      run ufw allow from "$ip" to any port 5060 proto udp comment kumush-sip
      say "  ufw: SIP 5060/udp ruxsat — $ip"
    done
    ufw status 2>/dev/null | grep -q '10000:20000/udp' || run ufw allow 10000:20000/udp comment kumush-rtp
  else
    say "  ufw o'chiq — tegilmadi (tashqi firewall'da Uztelecom IP'laridan UDP 5060 va UDP 10000-20000 ochiq bo'lsin)"
  fi
  if asterisk -rx "core show version" >/dev/null 2>&1; then
    ast "module show like audiosocket" | grep -qi audiosocket || warn "AudioSocket moduli topilmadi — Asterisk 18+ kerak"
  else
    warn "Asterisk ishlamayapti (asterisk -rx javob bermadi)"
  fi
  # KUMUSH_MAX_CALLS to'lganda dialplan (band extension) shu iborani chaladi: "hozir barcha operatorlar band"
  ls /var/lib/asterisk/sounds/kumush/band.* >/dev/null 2>&1 \
    || warn "/var/lib/asterisk/sounds/kumush/band.* yo'q — KUMUSH_MAX_CALLS to'lganda mijoz iborasiz band signalini eshitadi"
fi

step "9/10 Servislar va timerlar"
for f in "${UNITS[@]}"; do
  run install -o root -g root -m 644 "$KDIR/systemd/$f" "$SYSTEMD_DIR/$f"
done
# Root ishlatadigan skriptlar — root:root nusxa, SRC dan (kumush yoza oladigan APP dan emas)
run install -o root -g root -m 755 "$KDIR/kumush-watchdog.sh" "$SBIN/kumush-watchdog"
run install -o root -g root -m 755 "$KDIR/backup.sh" "$SBIN/kumush-backup"
# Zaxira: papka (kumush-backup.service ReadWritePaths) va sozlama — SRC .env dan root fayliga (backup.sh kumush yoza
# oladigan $APP/.env ga ishonmaydi: kumush o'z age kalitini qo'yib, root zaxirasini o'ziga shifrlata olmasin)
run install -d -m 700 -o root -g root /var/backups/kumushnur /etc/kumushnur
if [ "$DRY" = 1 ]; then
  say "  [dry-run] /etc/kumushnur/backup.env (root 0600): KUMUSH_BACKUP_AGE_RECIPIENT, KEEP_DAYS, SHIFRSIZ"
else
  conf zaxira-env --env "$ENVF" --out /etc/kumushnur/backup.env
fi
# Alohida journal (LogNamespace=kumush): raqam va suhbat matni umumiy tizim journal'iga tushmaydi, 30 kun / 500 MB
run install -o root -g root -m 644 "$KDIR/journald@kumush.conf" /etc/systemd/journald@kumush.conf
SDV="$(systemctl --version 2>/dev/null | awk 'NR==1 {print $2}' || true)"
case "$SDV" in
  ''|*[!0-9]*) warn "systemd versiyasi aniqlanmadi — LogNamespace (>= 245) ishlamasa log umumiy journal'da" ;;
  *) [ "$SDV" -ge 245 ] || warn "systemd $SDV < 245: LogNamespace e'tiborsiz — Kumush logi umumiy journal'da (adm guruhini tekshiring)" ;;
esac
# kumush_health.py (kumush) faqat botni qayta ishga tushira oladi — boshqa hech narsa
SYSTEMCTL_BIN="$(command -v systemctl)"
if [ "$DRY" = 1 ]; then
  say "  [dry-run] /etc/sudoers.d/kumush-health: $U -> $SYSTEMCTL_BIN restart --no-block kumush-operator, kill --signal=SIGKILL kumush-operator"
else
  cat > /etc/sudoers.d/.kumush-health.tmp <<EOF
# KUMUSH NUR: kumush_health.py ($U) bot qotib qolsa uni qayta ishga tushiradi (faqat shu ikki buyruq)
$U ALL=(root) NOPASSWD: $SYSTEMCTL_BIN restart --no-block kumush-operator, $SYSTEMCTL_BIN kill --signal=SIGKILL kumush-operator
EOF
  if visudo -cf /etc/sudoers.d/.kumush-health.tmp >/dev/null 2>&1; then
    install -o root -g root -m 440 /etc/sudoers.d/.kumush-health.tmp /etc/sudoers.d/kumush-health
  else
    warn "sudoers fayli yaroqsiz — kumush_health restart qila olmaydi"
  fi
  rm -f /etc/sudoers.d/.kumush-health.tmp
fi
# OX manbasi: token kelguncha Excel (drop-in) — asosiy unit o'zgarmaydi
SYNC_SRC="$(val KUMUSH_SYNC_SOURCE | tr '[:upper:]' '[:lower:]')"
if [ "$SYNC_SRC" = excel ]; then
  run install -d -m 755 "$SYSTEMD_DIR/kumush-sync.service.d"
  if [ "$DRY" = 0 ]; then
    printf '[Service]\nExecStart=\nExecStart=%s/venv/bin/python sync_ox.py --source excel\n' "$APP" \
      > "$SYSTEMD_DIR/kumush-sync.service.d/10-manba.conf"
  fi
  say "  kumush-sync: --source excel (${EXCEL_DIR:-$APP/data/ox_excel} dagi eng yangi fayl)"
else
  run rm -rf "$SYSTEMD_DIR/kumush-sync.service.d"
fi
run systemctl daemon-reload
# OnCalendar qayta hisoblansin (POYDEVOR 7.5): enable + restart
for t in "${ALWAYS_TIMERS[@]}"; do
  run systemctl enable "$t.timer" >/dev/null 2>&1 || true
  run systemctl restart "$t.timer"
done
SYNC_OK=0
if [ -f "$APP/sync_ox.py" ] || [ -f "$SRC/sync_ox.py" ]; then
  if [ "$SYNC_SRC" = api ] && has OX_BASE_URL && has OX_API_TOKEN; then SYNC_OK=1; fi
  [ "$SYNC_SRC" = excel ] && SYNC_OK=1
fi
if [ "$SYNC_OK" = 1 ]; then
  run systemctl enable kumush-sync.timer >/dev/null 2>&1 || true
  run systemctl restart kumush-sync.timer
  say "  kumush-sync.timer: YOQIQ (har 30 daqiqa, --source $SYNC_SRC)"
else
  run systemctl disable --now kumush-sync.timer >/dev/null 2>&1 || true
  warn "kumush-sync.timer o'chiq: OX_BASE_URL+OX_API_TOKEN yo'q (token kelguncha: KUMUSH_SYNC_SOURCE=excel) yoki sync_ox.py yo'q"
fi
if yes_ "$(val KUMUSH_SPECS_YOQIQ)" && [ -f "$SRC/specs_run.py" ]; then
  run systemctl enable kumush-specs.timer >/dev/null 2>&1 || true
  run systemctl restart kumush-specs.timer
  say "  kumush-specs.timer: YOQIQ (har kuni 03:00 Toshkent)"
else
  run systemctl disable --now kumush-specs.timer >/dev/null 2>&1 || true
  say "  kumush-specs.timer: o'chiq (.env: KUMUSH_SPECS_YOQIQ=1 — manbalar tasdiqlangach)"
fi

step "10/10 Bot va dashboard"
if [ "$DRY" = 1 ]; then
  say "  [dry-run] salom keshi (sun_operator.py --make-greeting), faol Kumush qo'ng'iroqlari tugashini kutish,"
  say "  [dry-run] systemctl restart kumush-operator; dashboard (DASHBOARD_USER + DASHBOARD_PAROL_HASH bo'lsa)"
else
  chown -R "$U:$U" "$APP"
  chmod 750 "$APP"
  chmod -R o-rwx "$APP"
  # .env birinchi baytidan yopiq (umask 077 bilan nusxa -> egasi -> atomar ko'chirish)
  ( umask 077 && cp "$ENVF" "$APP/.env.new" )
  chown "$U:$U" "$APP/.env.new"
  chmod 600 "$APP/.env.new"
  mv -f "$APP/.env.new" "$APP/.env"
  # PostgreSQL: kumush_app 127.0.0.1 orqali ulana oladimi (parol va xato matni chiqmaydi — faqat turi)
  as_kumush "$APP/venv/bin/python" - <<'PY' || warn "PostgreSQL'ga kumush_app ulanmadi — pg_hba.conf (host ... 127.0.0.1/32 scram-sha-256) va DATABASE_URL ni tekshiring"
import sys
from dotenv import dotenv_values
try:
    import psycopg
except ImportError:
    print("  psycopg yo'q — PostgreSQL ulanishi tekshirilmadi")
    sys.exit(0)
url = dotenv_values(".env").get("DATABASE_URL") or ""
try:
    with psycopg.connect(url, connect_timeout=5) as c:
        c.execute("SELECT 1")
    print("  PostgreSQL: kumush_app ulanishi OK (127.0.0.1)")
except Exception as e:  # noqa: BLE001 — matnda ulanish satri bo'lishi mumkin: faqat turi
    print(f"  ⛔ PostgreSQL ulanmadi: {type(e).__name__}")
    sys.exit(1)
PY
  # Salom keshi ESKI bot hali xizmat qilayotganda yoziladi (restartdan keyin birinchi qo'ng'iroq kutmasin)
  as_kumush "$APP/venv/bin/python" sun_operator.py --make-greeting \
    || warn "salom keshga yozilmadi — bot salomni jonli aytadi (~0,5 s kechroq). VOICELAB_API_KEY ni tekshiring"
  idle_wait_kumush
  systemctl enable kumush-operator >/dev/null 2>&1
  systemctl restart kumush-operator
  if [ -f "$APP/dashboard_run.py" ] && has DASHBOARD_USER && has DASHBOARD_PAROL_HASH; then
    systemctl enable kumush-dashboard >/dev/null 2>&1
    systemctl restart kumush-dashboard
    say "  dashboard: YOQIQ (127.0.0.1:$DASH_PORT)"
  else
    systemctl disable --now kumush-dashboard >/dev/null 2>&1 || true
    warn "dashboard o'chiq: dashboard_run.py yo'q yoki DASHBOARD_USER/DASHBOARD_PAROL_HASH bo'sh"
  fi
  PORT_UP=0
  for i in $(seq 1 30); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$BRIDGE_PORT") 2>/dev/null; then PORT_UP=1; break; fi
    sleep 2
  done
  if [ "$PORT_UP" = 1 ]; then
    check_port "$BRIDGE_PORT" "Kumush AudioSocket"
  else
    warn "bot porti $BRIDGE_PORT 60 s da ochilmadi — journalctl --namespace=kumush -u kumush-operator -n 50"
  fi
  if has VOICELAB_API_KEY; then
    as_kumush "$APP/venv/bin/python" sun_operator.py --tekshir \
      || warn "VoiceLab tekshiruvi o'tmadi — yuqoridagi ⛔ qatorlarni ko'ring (kalit ruxsatlari, balans)"
  fi
  as_kumush "$APP/venv/bin/python" "$APP/deploy/kumush/kumush_health.py" --dry-run || true
  systemctl list-timers 'kumush-*' --no-pager || true
fi

SUMMARY="Tayyor."
[ "$WARNS" -gt 0 ] && SUMMARY="Tayyor (ogohlantirishlar: $WARNS — yuqoridagi ⚠ qatorlarni o'qing)."
[ "$DRY" = 1 ] && SUMMARY="Dry-run tugadi: hech narsa o'zgartirilmadi (ogohlantirishlar: $WARNS)."
cat <<EOF

$SUMMARY Keyingi qadamlar (ORNATISH.md):
  sudo -u $U $APP/venv/bin/python $APP/deploy/kumush/kumush_health.py --sinov "salom"   -> Telegram'ga sinov xabari
  sudo bash deploy/kumush/install.sh --tekshir                                          -> legacy-host gate
  journalctl --namespace=kumush -u kumush-operator -f                                  -> bot logi
EOF
if [ "$ASTERISK_CHANGED" = 1 ]; then
  cat <<'EOF'
  ⚠ Asterisk fayllari o'zgardi, lekin hali YUKLANMADI. Sokin paytda (faol qo'ng'iroq yo'q) EGASI o'zi:
      sudo bash deploy/kumush/install.sh --reload
    Eslatma: bitta SIP akkaunt faqat BIR joyda ro'yxatdan o'tadi — ofis telefoni/softfondan o'chirilganini tasdiqlang.
EOF
fi
