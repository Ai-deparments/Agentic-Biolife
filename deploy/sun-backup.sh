#!/usr/bin/env bash
# SUN-HIGHTECH: data/sun.db tungi zaxirasi (sun-backup.timer, har kuni 03:00 Toshkent). Root.
# O'rnatilgan joyi: /usr/local/sbin/sun-backup (root:root 0755; deploy/sozla.sh qo'yadi).
#
# sqlite backup API (servis to'xtatilmaydi, WAL bilan ham izchil nusxa), tizim python3 bilan (sunop venv emas).
# Natija: /var/backups/sunhightech/sun_YYYYmmdd_HHMM.db (0600), 14 kundan eskilari o'chiriladi.
#
# Serverdan TASHQARIGA nusxa (server o'chsa zaxira ham yo'qolmasin) — masalan boshqa mashinadan har kuni:
#   rsync -a --delete root@<server>:/var/backups/sunhightech/ ~/sun_zaxira/
# yoki shifrlab (age/gpg) bulutga:
#   tar -C /var/backups -c sunhightech | age -r <ochiq_kalit> > sun_$(date +%F).tar.age
# Tiklashni bir marta sinab ko'ring:  sqlite3 sun_....db "PRAGMA integrity_check; SELECT COUNT(*) FROM calls;"
set -euo pipefail

APP="${SUN_APP:-/opt/sunhightech}"
DB="${SUN_DB:-$APP/data/sun.db}"
DEST="${SUN_BACKUP_DIR:-/var/backups/sunhightech}"
KEEP_DAYS="${SUN_BACKUP_KEEP_DAYS:-14}"
PY="${SUN_BACKUP_PYTHON:-/usr/bin/python3}"

umask 077
install -d -m 700 "$DEST"
if [ ! -f "$DB" ]; then
  echo "sun-backup: $DB yo'q — zaxira qilinmadi"
  exit 0
fi
OUT="$DEST/sun_$(date +%Y%m%d_%H%M).db"
"$PY" - "$DB" "$OUT.tmp" <<'PY'
import sqlite3
import sys

src = sqlite3.connect(sys.argv[1], timeout=30)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
ok = dst.execute("PRAGMA quick_check").fetchone()[0]
dst.close()
src.close()
if ok != "ok":
    sys.exit(f"sun-backup: zaxira tekshiruvi o'tmadi: {ok}")
PY
chmod 600 "$OUT.tmp"
mv -f "$OUT.tmp" "$OUT"
find "$DEST" -maxdepth 1 -type f -name 'sun_*.db' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -maxdepth 1 -type f -name 'sun_*.db.tmp' -delete
echo "sun-backup: $OUT ($(du -h "$OUT" | cut -f1)); saqlanadi: $(find "$DEST" -maxdepth 1 -name 'sun_*.db' | wc -l) ta"
