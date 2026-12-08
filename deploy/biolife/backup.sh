#!/usr/bin/env bash
# BIOLIFE tungi zaxirasi (root, biolife-backup.timer, har kuni 03:45 Toshkent). O'rnatilgan joyi:
# /usr/local/sbin/biolife-backup (root:root 0755; deploy/biolife/install.sh qo'yadi). Kumush'ning backup.sh naqshi
# (PostgreSQL'siz: Biolife'da yo'q).
#
#   1) data/biolife.db (qo'ng'iroqlar jurnali, buyurtmalar, murojaatlar, lidlar navbati) — sqlite backup API (servis
#      to'xtatilmaydi, WAL bilan ham izchil nusxa), quick_check. Tizim python3 bilan (biolife venv emas)
#   2) data/chiquvchi.csv (qo'lda yuklangan lidlar, bo'lsa) va, faqat shifrlangan bo'lsa, .env (sirlar)
#   -> bitta tar, age bilan shifrlanadi (BIOLIFE_BACKUP_AGE_RECIPIENT, age1... OCHIQ kalit): biolife_YYYYmmdd_HHMM.tar.age.
#      Kalit yo'q bo'lsa — zaxira YOZILMAYDI va exit 1 (OnFailure alert): raqamlar, manzillar va transkriptlar shifrsiz
#      serverdan chiqmasin. Ongli istisno: BIOLIFE_BACKUP_SHIFRSIZ=1 (.env siz, ogohlantirish bilan; tavsiya etilmaydi).
#      Maxfiy (yopiq) kalit serverda SAQLANMAYDI — egasining kompyuterida (ORNATISH.md "Zaxira va tiklash").
#   Qo'ng'iroq YOZUVLARI (/var/spool/asterisk/monitor/biolife) zaxiraga KIRMAYDI: ular YOZUV_SAQLASH_KUN dan keyin
#   o'chiriladi, zaxirada esa yana BIOLIFE_BACKUP_KEEP_DAYS yashab qolardi (shaxsiy ma'lumot muddati buzilardi).
#
# Xavfsizlik (root "confused deputy" emas): sozlamalar biolife yoza oladigan $APP/.env dan EMAS, root'ning
# /etc/biolife/backup.env (root:root 0600, install.sh SRC .env dan yozadi) faylidan; DATA_DIR qat'iy $APP/data;
# biolife fayllari (baza, CSV, .env) BIOLIFE sifatida o'qiladi (runuser) — symlink bilan /etc/shadow yoki Sun/Adamari/
# Kumush .env ini zaxiraga qo'shib bo'lmaydi (biolife ularni o'qiy olmaydi); root faqat o'zi yaratgan nusxani saqlaydi.
# Saqlash: BIOLIFE_BACKUP_KEEP_DAYS (standart 14) kundan eskilari o'chiriladi. Joy: /var/backups/biolife (0700 root).
# Serverdan TASHQARIGA nusxa (server o'chsa zaxira ham yo'qolmasin): boshqa mashinadan har kuni
#   rsync -a root@<server>:/var/backups/biolife/ ~/biolife_zaxira/
set -euo pipefail

APP="${BIOLIFE_APP:-/opt/biolife}"
ENVF="$APP/.env"                                   # faqat BIOLIFE sifatida o'qiladi (runuser), root ochmaydi
BENV="${BIOLIFE_BACKUP_ENV:-/etc/biolife/backup.env}"
DEST="${BIOLIFE_BACKUP_DIR:-/var/backups/biolife}"
PY="${BIOLIFE_BACKUP_PYTHON:-/usr/bin/python3}"
U="${BIOLIFE_USER:-biolife}"

# root'ning backup.env faylidan bitta qiymat (grep — eval yo'q). Fayl root:root 0600 bo'lishi shart
envget() { { grep -E "^[[:space:]]*${1}[[:space:]]*=" "$BENV" 2>/dev/null || true; } | tail -n1 | cut -d= -f2- \
  | sed -e 's/[[:space:]]#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//'; }
if [ -e "$BENV" ]; then
  case "$(stat -c '%u %a' "$BENV" 2>/dev/null)" in
    "0 600"|"0 400") ;;
    *) echo "biolife-backup: $BENV root:root 0600 emas — ishonilmaydi (install.sh ni qayta ishga tushiring)" >&2; exit 1 ;;
  esac
fi

KEEP_DAYS="${BIOLIFE_BACKUP_KEEP_DAYS:-$(envget BIOLIFE_BACKUP_KEEP_DAYS)}"
KEEP_DAYS="${KEEP_DAYS:-14}"
case "$KEEP_DAYS" in ''|*[!0-9]*) KEEP_DAYS=14 ;; esac
RECIPIENT="$(envget BIOLIFE_BACKUP_AGE_RECIPIENT)"
SHIFRSIZ="$(envget BIOLIFE_BACKUP_SHIFRSIZ)"
DATA_DIR="$APP/data"                              # .env dagi DATA_DIR ga ishonilmaydi (biolife_conf boshqasini rad etadi)
DB="$DATA_DIR/biolife.db"

alert() {   # alert <kalit> <daraja> <interval_s> <matn> — biolife sifatida (root biolife venv'ini ishlatmasin)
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
    *) echo "biolife-backup: BIOLIFE_BACKUP_AGE_RECIPIENT yo'q ($BENV) — shifrsiz zaxira yozilmaydi (age-keygen, ORNATISH.md 12-bo'lim)" >&2
       alert backup_kalitsiz crit 86400 "Tungi zaxira YOZILMADI: age kaliti (BIOLIFE_BACKUP_AGE_RECIPIENT) yo'q — ORNATISH.md 12-bo'lim"
       exit 1 ;;
  esac
fi
id -u "$U" >/dev/null 2>&1 || { echo "biolife-backup: $U foydalanuvchisi yo'q" >&2; exit 1; }
biolife() { runuser -u "$U" -- "$@"; }

umask 077
install -d -m 700 -o root -g root "$DEST"
TMP="$(mktemp -d "$DEST/.tmp.XXXXXX")"
BTMP=""
trap 'rm -rf "$TMP"; [ -n "$BTMP" ] && runuser -u "$U" -- rm -f "$BTMP" 2>/dev/null || true' EXIT
STAMP="$(date +%Y%m%d_%H%M)"
PARTS=0

# 1) SQLite — BIOLIFE sifatida (mode=ro, backup API, quick_check) biolife'ning o'z papkasidagi vaqtinchalik faylga, root
#    uni biolife orqali o'qiydi (cat). Root bazani o'zi ochmaydi: root egaligidagi -wal/-shm qolib, bot ochmay qolmaydi
if [ -f "$DB" ]; then
  BTMP="$DATA_DIR/.zaxira_$$.db"
  biolife "$PY" -I - "$DB" "$BTMP" <<'PY'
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
    sys.exit(f"biolife-backup: biolife.db zaxira tekshiruvi o'tmadi: {ok}")
PY
  biolife cat "$BTMP" > "$TMP/biolife.db"          # root nusxani faqat saqlaydi (ochmaydi, tahlil qilmaydi)
  biolife rm -f "$BTMP"
  BTMP=""
  PARTS=$((PARTS + 1))
else
  echo "biolife-backup: $DB yo'q — SQLite o'tkazildi"
fi

# 2) qo'lda yuklangan lidlar (data/chiquvchi.csv) — BIOLIFE sifatida tar bilan (symlink kuzatilmaydi, symlink bo'lib
#    saqlanadi); root uni OCHMAYDI — ichki data_fayllar.tar bo'lib zaxiraga kiradi. Keyin shifrlangan bo'lsa .env
FILES=()
for f in "$DATA_DIR"/chiquvchi.csv; do
  { [ -e "$f" ] || [ -L "$f" ]; } && FILES+=("$(basename "$f")")
done
if [ "${#FILES[@]}" -gt 0 ]; then
  biolife tar -C "$DATA_DIR" -cf - --no-recursion -- "${FILES[@]}" > "$TMP/data_fayllar.tar"
fi
if [ "$PARTS" = 0 ]; then
  echo "biolife-backup: zaxira qilinadigan narsa yo'q (biolife.db yo'q)"
  exit 0
fi

if [ -n "$RECIPIENT" ]; then
  case "$RECIPIENT" in age1*) ;; *) echo "biolife-backup: BIOLIFE_BACKUP_AGE_RECIPIENT age1... bo'lishi kerak" >&2; exit 1 ;; esac
  command -v age >/dev/null 2>&1 || { echo "biolife-backup: age o'rnatilmagan (apt install age), shifrlab bo'lmadi" >&2; exit 1; }
  biolife test -f "$ENVF" && biolife cat "$ENVF" > "$TMP/env"
  OUT="$DEST/biolife_${STAMP}.tar.age"
  tar -C "$TMP" -cf - . | age -r "$RECIPIENT" -o "$OUT.tmp"
else
  OUT="$DEST/biolife_${STAMP}.tar"
  tar -C "$TMP" -cf "$OUT.tmp" .
  tar -tf "$OUT.tmp" >/dev/null
  echo "<4>biolife-backup: zaxira SHIFRLANMAGAN (BIOLIFE_BACKUP_SHIFRSIZ=1) — .env zaxiraga kirmadi"
  alert backup_shifrsiz warn 604800 "Tungi zaxira shifrlanmagan (BIOLIFE_BACKUP_SHIFRSIZ=1): raqam, manzil va transkriptlar ochiq — age kaliti tavsiya etiladi (ORNATISH.md 12-bo'lim)"
fi
chmod 600 "$OUT.tmp"
mv -f "$OUT.tmp" "$OUT"

find "$DEST" -maxdepth 1 -type f -name 'biolife_*.tar*' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -maxdepth 1 -type f -name 'biolife_*.tmp' -delete
echo "biolife-backup: $OUT ($(du -h "$OUT" | cut -f1)); saqlanadi: $(find "$DEST" -maxdepth 1 -type f -name 'biolife_*.tar*' | wc -l) ta, $KEEP_DAYS kun"
