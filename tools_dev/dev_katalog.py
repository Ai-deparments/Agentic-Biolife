"""
Lokal ishlab chiqish uchun katalog (dasturchi uchun; botga kirmaydi, tarmoqqa chiqmaydi): sintetik mahsulotlar
(tests/katalog_fixture.py, standart 5000 ta) HAQIQIY yo'l bilan yoziladi — oxsync (W3) katalog bazasi (SQLite) ->
snapshot (QURILISH_REJASI.md §1, oxsync.snapshot: tekshiruv + atomar yozish) -> data/katalog.json. Bot (sun_chat.py,
sun_operator.py), dashboard va specs_run.py shu fayl va bazani ishlatadi — xuddi sync_ox ishlagandan keyingidek.

  python tools_dev/dev_katalog.py                       <DATA_DIR>/katalog.db va data/katalog.json
  python tools_dev/dev_katalog.py --n 50000 --majbur     bor snapshot'ni almashtirish
  python tools_dev/dev_katalog.py --db _sinov/k.db --snapshot _sinov/katalog.json

Xavfsizlik: .env o'qilmaydi va Postgres'ga (DATABASE_URL) hech qachon yozilmaydi — faqat SQLite fayl. Bazada sintetik
bo'lmagan (OX'dan kelgan) mahsulot bo'lsa to'xtaydi: haqiqiy katalog bilan aralashmasin. Bor snapshot faqat --majbur
bilan almashtiriladi. Faol bo'lmagan sintetik mahsulotlar snapshot'ga kirmaydi (sync_ox qoidasi).
"""

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from oxsync import JOB  # noqa: E402
from oxsync.db import SqliteCatalogDB, default_sqlite_path  # noqa: E402
from oxsync.locations import DEFAULT_LOCATIONS  # noqa: E402
from oxsync.models import Product  # noqa: E402
from oxsync.snapshot import build_snapshot, write_snapshot  # noqa: E402
from sunop import katalog_snapshot as ks  # noqa: E402
from tests import katalog_fixture as kf  # noqa: E402

SOURCE = "fixture"


def _default_snapshot() -> str:
    p = (os.getenv("KATALOG_SNAPSHOT") or "").strip()
    if p:
        return p if os.path.isabs(p) else os.path.join(ROOT, p)
    d = (os.getenv("DATA_DIR") or "").strip() or os.path.join(ROOT, "data")
    return os.path.join(d if os.path.isabs(d) else os.path.join(ROOT, d), "katalog.json")


def products_of(snap: dict) -> tuple[list[Product], list[tuple[str, str]]]:
    """Sintetik snapshot mahsulotlari -> oxsync Product (sync_ox yozadigan shakl) va sinonimlar (ox_id, alias)."""
    out, aliases = [], []
    for p in snap["products"]:
        pid = str(p["id"])
        oid = pid[3:] if pid.startswith("ox:") else pid
        stock = {str(k): v for k, v in (p.get("stock") or {}).items() if v is not None}
        out.append(Product(
            ox_id=oid, name=p.get("name") or p.get("name_ru") or p.get("name_uz") or oid, sku=p.get("sku"),
            barcode=p.get("barcode"), name_uz=p.get("name_uz"), name_ru=p.get("name_ru"),
            category=p.get("category"), brand=p.get("brand"), manufacturer=p.get("manufacturer"),
            color=p.get("color"), size_text=p.get("size_text"), unit=p.get("unit"),
            sold_by=p.get("sold_by") or "unknown", price=p.get("price"), price_wholesale=p.get("price_wholesale"),
            currency=p.get("currency") or "UZS", active=p.get("active", True) is not False, stock=stock).finish())
        aliases += [(oid, str(a).strip()[:200]) for a in (p.get("aliases") or []) if str(a).strip()]
    return out, aliases


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sintetik katalog -> oxsync bazasi -> data/katalog.json (lokal)")
    ap.add_argument("--n", type=int, default=5000, help="mahsulotlar soni (standart 5000)")
    ap.add_argument("--seed", type=int, default=20261016)
    ap.add_argument("--db", help="SQLite fayli (standart <DATA_DIR>/katalog.db); Postgres yo'q")
    ap.add_argument("--snapshot", help="snapshot yo'li (standart KATALOG_SNAPSHOT yoki data/katalog.json)")
    ap.add_argument("--majbur", action="store_true", help="bor snapshot faylini almashtirish")
    a = ap.parse_args(argv)
    db_path = os.path.abspath(a.db or default_sqlite_path({"DATA_DIR": os.getenv("DATA_DIR", "")}))
    snap_path = os.path.abspath(a.snapshot or _default_snapshot())
    if os.path.exists(snap_path) and not a.majbur:
        print(f"  ⛔ {snap_path} bor — almashtirish uchun --majbur")
        return 1
    t0 = time.monotonic()
    snap = kf.generate(a.n, a.seed)
    prods, aliases = products_of(snap)
    db = SqliteCatalogDB(db_path)
    try:
        db.init_schema()
        with db._tx(write=False) as cur:
            cur.execute("SELECT COUNT(*) FROM products WHERE COALESCE(source, '') <> ?", (SOURCE,))
            foreign = int(cur.fetchone()[0])
        if foreign:
            print(f"  ⛔ {db_path} da {foreign} ta sintetik bo'lmagan mahsulot bor (OX sinxroni) — boshqa --db bering")
            return 1
        db.ensure_locations(DEFAULT_LOCATIONS)
        run_id = db.start_run(JOB, SOURCE)
        res = db.apply(prods, full=True, source=SOURCE, force=True)
        with db._tx() as cur:                     # sinonimlar (dashboard/CSV kiritishi hali yo'q — QURILISH §1 aliases)
            cur.executemany("INSERT INTO product_aliases (ox_id, alias, source) VALUES (?, ?, 'manual') "
                            "ON CONFLICT (ox_id, alias) DO NOTHING", aliases)
        out = build_snapshot(db, source=SOURCE)
        size = write_snapshot(snap_path, out)
        db.finish_run(run_id, JOB, ok=True, source=SOURCE, rows_in=res.rows_in, rows_changed=res.changed,
                      rows_deactivated=res.deactivated, active_count=len(out["products"]))
    finally:
        db.close()
    idx = ks.load(snap_path)                      # bot o'qiy oladimi (W2 yuklovchisi)
    if idx is None:
        print("  ⛔ snapshot yozildi, lekin katalog_snapshot.load o'qiy olmadi")
        return 1
    st = idx.stats()
    print(f"  ✅ {len(out['products'])} faol mahsulot ({a.n} sintetik; yangi {res.inserted}, o'zgargan {res.updated}, "
          f"faol emas {res.deactivated}), {size // 1024} KB -> {snap_path}")
    print(f"     baza: {db_path} | indeks {st['build_ms']} ms, lug'at {st['tokens']} | {time.monotonic() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
