#!/usr/bin/env bash
# KUMUSH NUR tungi zaxirasi (root, kumush-backup.timer, har kuni 03:30 Toshkent). O'rnatilgan joyi:
# /usr/local/sbin/kumush-backup (root:root 0755; deploy/kumush/install.sh qo'yadi). Sun'ning deploy/sun-backup.sh naqshi
# + PostgreSQL + age shifrlash.
#
#   1) data/kumush.db (qo'ng'iroqlar jurnali va murojaatlar) — sqlite backup API (servis to'xtatilmaydi, WAL bilan ham
#      izchil nusxa), quick_check. Tizim python3 bilan (kumush venv emas)
#   2) PostgreSQL kumush_nur (katalog, tarkib, sync_runs) — pg_dump -Fc, postgres sifatida (peer auth: parol kerak emas)
#   3) data/katalog.json (botning snapshoti), specs_*.json va, faqat shifrlangan bo'lsa, .env (sirlar)
#   -> bitta tar, age bilan shifrlanadi (KUMUSH_BACKUP_AGE_RECIPIENT, age1... OCHIQ kalit): kumush_YYYYmmdd_HHMM.tar.age.
#      Kalit yo'q bo'lsa — zaxira YOZILMAYDI va exit 1 (OnFailure alert): transkriptlar va raqamlar shifrsiz serverdan
#      chiqmasin. Ongli istisno: KUMUSH_BACKUP_SHIFRSIZ=1 (.env siz, ogohlantirish bilan; tavsiya etilmaydi).
#      Maxfiy (yopiq) kalit serverda SAQLANMAYDI — egasining kompyuterida (ORNATISH.md "Zaxira va tiklash").
#
# Xavfsizlik (root "confused deputy" emas): sozlamalar kumush yoza oladigan $APP/.env dan EMAS, root'ning
# /etc/kumushnur/backup.env (root:root 0600, install.sh SRC .env dan yozadi) faylidan; DATA_DIR qat'iy $APP/data;
# kumush fayllari (baza, JSON, .env) KUMUSH sifatida o'qiladi (runuser) — symlink bilan /etc/shadow, Sun/Adamari .env
# ini zaxiraga qo'shib bo'lmaydi (kumush ularni o'qiy olmaydi); root faqat o'zi yaratgan nusxani tekshiradi.
# Saqlash: KUMUSH_BACKUP_KEEP_DAYS (standart 14) kundan eskilari o'chiriladi. Joy: /var/backups/kumushnur (0700 root).
# Serverdan TASHQARIGA nusxa (server o'chsa zaxira ham yo'qolmasin): boshqa mashinadan har kuni
#   rsync -a root@<server>:/var/backups/kumushnur/ ~/kumush_zaxira/
set -euo pipefail

APP="${KUMUSH_APP:-/opt/kumushnur}"
ENVF="$APP/.env"                                   # faqat KUMUSH sifatida o'qiladi (runuser), root ochmaydi
BENV="${KUMUSH_BACKUP_ENV:-/etc/kumushnur/backup.env}"
DEST="${KUMUSH_BACKUP_DIR:-/var/backups/kumushnur}"
PY="${KUMUSH_BACKUP_PYTHON:-/usr/bin/python3}"
U="${KUMUSH_USER:-kumush}"
PGDB=kumush_nur

# root'ning backup.env faylidan bitta qiymat (grep — eval yo'q). Fayl root:root 0600 bo'lishi shart
envget() { { grep -E "^[[:space:]]*${1}[[:space:]]*=" "$BENV" 2>/dev/null || true; } | tail -n1 | cut -d= -f2- \
  | sed -e 's/[[:space:]]#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//'; }
if [ -e "$BENV" ]; then
  case "$(stat -c '%u %a' "$BENV" 2>/dev/null)" in
    "0 600"|"0 400") ;;
    *) echo "kumush-backup: $BENV root:root 0600 emas — ishonilmaydi (install.sh ni qayta ishga tushiring)" >&2; exit 1 ;;
  esac
fi

KEEP_DAYS="${KUMUSH_BACKUP_KEEP_DAYS:-$(envget KUMUSH_BACKUP_KEEP_DAYS)}"
KEEP_DAYS="${KEEP_DAYS:-14}"
case "$KEEP_DAYS" in ''|*[!0-9]*) KEEP_DAYS=14 ;; esac
RECIPIENT="$(envget KUMUSH_BACKUP_AGE_RECIPIENT)"
SHIFRSIZ="$(envget KUMUSH_BACKUP_SHIFRSIZ)"
DATA_DIR="$APP/data"                              # .env dagi DATA_DIR ga ishonilmaydi (kumush_conf boshqasini rad etadi)
DB="$DATA_DIR/kumush.db"

alert() {   # alert <kalit> <daraja> <interval_s> <matn> — kumush sifatida (root kumush venv'ini ishlatmasin)
  [ -x "$APP/venv/bin/python" ] && id -u "$U" >/dev/null 2>&1 || return 0
  ( cd "$APP" && timeout 25 runuser -u "$U" -- "$APP/venv/bin/python" -c '
import sys, threading
sys.path.insert(0, sys.argv[1])
from sunop import alert
alert.send(sys.argv[2], sys.argv[5], sys.argv[3], interval=float(sys.argv[4]))
for t in threading.enumerate():
    if t is not threading.main_thread():
        t.join(20)
' "$APP" "$1" "$2" "$3" "$4" ) >/dev/null 2>&1 || true
}

# Shifrsiz zaxira — faqat ongli istisno bilan (aks holda hech narsa yozilmaydi, OnFailure alert)
if [ -z "$RECIPIENT" ]; then
  case "$SHIFRSIZ" in
    1|true|yes|ha) ;;
    *) echo "kumush-backup: KUMUSH_BACKUP_AGE_RECIPIENT yo'q ($BENV) — shifrsiz zaxira yozilmaydi (age-keygen, ORNATISH.md §9)" >&2
       alert backup_kalitsiz crit 86400 "Tungi zaxira YOZILMADI: age kaliti (KUMUSH_BACKUP_AGE_RECIPIENT) yo'q — ORNATISH.md §9"
       exit 1 ;;
  esac
fi
id -u "$U" >/dev/null 2>&1 || { echo "kumush-backup: $U foydalanuvchisi yo'q" >&2; exit 1; }
kumush() { runuser -u "$U" -- "$@"; }

umask 077
install -d -m 700 -o root -g root "$DEST"
TMP="$(mktemp -d "$DEST/.tmp.XXXXXX")"
KTMP=""
trap 'rm -rf "$TMP"; [ -n "$KTMP" ] && runuser -u "$U" -- rm -f "$KTMP" 2>/dev/null || true' EXIT
STAMP="$(date +%Y%m%d_%H%M)"
PARTS=0

# 1) SQLite — KUMUSH sifatida (mode=ro, backup API, quick_check) kumush'ning o'z papkasidagi vaqtinchalik faylga, root
#    uni kumush orqali o'qiydi (cat). Root bazani o'zi ochmaydi: root egaligidagi -wal/-shm qolib, bot ochmay qolmaydi
if [ -f "$DB" ]; then
  KTMP="$DATA_DIR/.zaxira_$$.db"
  kumush "$PY" -I - "$DB" "$KTMP" <<'PY'
import os
import sqlite3
import sys

os.umask(0o077)
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
ok = dst.execute("PRAGMA quick_check").fetchone()[0]
dst.close()
src.close()
if ok != "ok":
    sys.exit(f"kumush-backup: kumush.db zaxira tekshiruvi o'tmadi: {ok}")
PY
  kumush cat "$KTMP" > "$TMP/kumush.db"          # root nusxani faqat saqlaydi (ochmaydi, tahlil qilmaydi)
  kumush rm -f "$KTMP"
  KTMP=""
  PARTS=$((PARTS + 1))
else
  echo "kumush-backup: $DB yo'q — SQLite o'tkazildi"
fi

# 2) PostgreSQL (baza bor bo'lsa; bo'lmasa — hali o'rnatilmagan)
if command -v pg_dump >/dev/null 2>&1 && id -u postgres >/dev/null 2>&1; then
  if [ "$(runuser -u postgres -- psql -XtAqc "SELECT 1 FROM pg_database WHERE datname = '$PGDB'" 2>/dev/null || true)" = 1 ]; then
    runuser -u postgres -- pg_dump -Fc "$PGDB" > "$TMP/$PGDB.pgdump"
    PARTS=$((PARTS + 1))
  else
    echo "kumush-backup: PostgreSQL'da $PGDB yo'q — o'tkazildi"
  fi
else
  echo "kumush-backup: PostgreSQL o'rnatilmagan — o'tkazildi"
fi

# 3) katalog snapshoti, tarkib navbati (PostgreSQL bo'lmagandagi zaxira fayli) — KUMUSH sifatida tar bilan (symlink
#    kuzatilmaydi, symlink bo'lib saqlanadi); root uni OCHMAYDI — ichki data_json.tar bo'lib zaxiraga kiradi.
#    Keyin shifrlangan bo'lsa .env (ham kumush sifatida)
FILES=()
for f in "$DATA_DIR"/katalog.json "$DATA_DIR"/specs_*.json; do
  { [ -e "$f" ] || [ -L "$f" ]; } && FILES+=("$(basename "$f")")
done
if [ "${#FILES[@]}" -gt 0 ]; then
  kumush tar -C "$DATA_DIR" -cf - --no-recursion -- "${FILES[@]}" > "$TMP/data_json.tar"
fi
if [ "$PARTS" = 0 ]; then
  echo "kumush-backup: zaxira qilinadigan narsa yo'q (kumush.db ham, $PGDB ham yo'q)"
  exit 0
fi

if [ -n "$RECIPIENT" ]; then
  case "$RECIPIENT" in age1*) ;; *) echo "kumush-backup: KUMUSH_BACKUP_AGE_RECIPIENT age1... bo'lishi kerak" >&2; exit 1 ;; esac
  command -v age >/dev/null 2>&1 || { echo "kumush-backup: age o'rnatilmagan (apt install age), shifrlab bo'lmadi" >&2; exit 1; }
  kumush test -f "$ENVF" && kumush cat "$ENVF" > "$TMP/env"
  OUT="$DEST/kumush_${STAMP}.tar.age"
  tar -C "$TMP" -cf - . | age -r "$RECIPIENT" -o "$OUT.tmp"
else
  OUT="$DEST/kumush_${STAMP}.tar"
  tar -C "$TMP" -cf "$OUT.tmp" .
  tar -tf "$OUT.tmp" >/dev/null
  echo "<4>kumush-backup: zaxira SHIFRLANMAGAN (KUMUSH_BACKUP_SHIFRSIZ=1) — .env zaxiraga kirmadi"
  alert backup_shifrsiz warn 604800 "Tungi zaxira shifrlanmagan (KUMUSH_BACKUP_SHIFRSIZ=1): transkript va raqamlar ochiq — age kaliti tavsiya etiladi (ORNATISH.md §9)"
fi
chmod 600 "$OUT.tmp"
mv -f "$OUT.tmp" "$OUT"

find "$DEST" -maxdepth 1 -type f -name 'kumush_*.tar*' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -maxdepth 1 -type f -name 'kumush_*.tmp' -delete
echo "kumush-backup: $OUT ($(du -h "$OUT" | cut -f1)); saqlanadi: $(find "$DEST" -maxdepth 1 -type f -name 'kumush_*.tar*' | wc -l) ta, $KEEP_DAYS kun"
