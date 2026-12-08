"""
Buyurtmalar (BIOLIFE) — SQLite, jurnal va murojaatlar bilan bitta bazada (config.DB_PATH, WAL).
Bot `buyurtma_saqla` tool'i orqali yozadi, dashboard (W2) o'qiydi va holatini o'zgartiradi. QURILISH_REJASI.md §2:

  saqla(data, *, call_id, phone, yonalish) -> int    — sinxron; qo'ng'iroq yo'lida asyncio.to_thread bilan
  yangila(id, data) -> bool; olish(id); royxat(...); sanoq(); holat_ozgartir(id, holat, izoh) -> bool
  oxirgi(phone) -> dict | None                        — shu raqamning oxirgi (bekor qilinmagan) buyurtmasi
  belgila_telegram(id, ok)                            — guruhga yuborilgani (dashboard ko'rsatadi)

Jadval idempotent yaratiladi. Telefon raqamlari faqat raqam ko'rinishida saqlanadi; journal'ga (print) yozilmaydi.
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import config

HOLATLAR = ("yangi", "tasdiqlandi", "yetkazildi", "bekor")
TASHKENT_TZ = timezone(timedelta(hours=5))
SCHEMA = """
CREATE TABLE IF NOT EXISTS buyurtmalar (
  id INTEGER PRIMARY KEY,
  call_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  yonalish TEXT NOT NULL DEFAULT 'in',
  phone TEXT,
  telefon TEXT NOT NULL,
  ism TEXT, manzil TEXT NOT NULL, moljal TEXT, qavat TEXT,
  mahsulotlar TEXT NOT NULL,
  bonus TEXT NOT NULL DEFAULT '[]',
  jami INTEGER NOT NULL,
  tolov TEXT, vaqt TEXT, kompaniya TEXT, izoh TEXT,
  ish_vaqtida INTEGER NOT NULL DEFAULT 1,
  holat TEXT NOT NULL DEFAULT 'yangi' CHECK (holat IN ('yangi','tasdiqlandi','yetkazildi','bekor')),
  xodim_izoh TEXT,
  telegram TEXT
);
CREATE INDEX IF NOT EXISTS buyurtma_vaqt ON buyurtmalar(created_at);
CREATE INDEX IF NOT EXISTS buyurtma_holat ON buyurtmalar(holat);
CREATE INDEX IF NOT EXISTS buyurtma_telefon ON buyurtmalar(telefon);
CREATE INDEX IF NOT EXISTS buyurtma_call ON buyurtmalar(call_id);
"""
# Bot yozishi mumkin bo'lgan matn ustunlari (dashboard holat/izohni alohida o'zgartiradi)
MATN = ("ism", "manzil", "moljal", "qavat", "tolov", "vaqt", "kompaniya", "izoh")
MAX_MATN = 600
_ready: set[str] = set()


def now_iso() -> str:
    return datetime.now(TASHKENT_TZ).isoformat(timespec="seconds")


def digits(v) -> str:
    return "".join(ch for ch in str(v or "") if ch.isdigit())


@contextmanager
def connect(path: str | None = None, timeout: float = 10):
    path = path or config.DB_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = sqlite3.connect(path, timeout=timeout)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        if path not in _ready:
            con.executescript(SCHEMA)
            _ready.add(path)
        yield con
        con.commit()
    finally:
        con.close()


def _clip(v, n: int = MAX_MATN) -> str:
    return " ".join(str(v or "").split())[:n]


def _items(v) -> str:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            v = []
    return json.dumps(v if isinstance(v, list) else [], ensure_ascii=False)


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("mahsulotlar", "bonus"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except ValueError:
            d[k] = []
    d["ish_vaqtida"] = bool(d.get("ish_vaqtida"))
    return d


def _columns(data: dict) -> dict:
    """Bot ma'lumotidan jadval ustunlari (bo'sh/noma'lum kalitlar tashlanadi)."""
    out = {}
    for k in MATN:
        if k in data and data[k] not in (None, ""):
            out[k] = _clip(data[k])
    if "telefon" in data and digits(data["telefon"]):
        out["telefon"] = digits(data["telefon"])[-12:]
    if "mahsulotlar" in data:
        out["mahsulotlar"] = _items(data["mahsulotlar"])
    if "bonus" in data:
        out["bonus"] = _items(data["bonus"])
    if "jami" in data:
        out["jami"] = max(0, int(data.get("jami") or 0))
    if "ish_vaqtida" in data:
        out["ish_vaqtida"] = 1 if data["ish_vaqtida"] else 0
    return out


def saqla(data: dict, *, call_id: str = "", phone: str = "", yonalish: str = "in", path: str | None = None) -> int:
    """Yangi buyurtma (holat 'yangi'). Majburiy: telefon, manzil, mahsulotlar — bo'lmasa ValueError."""
    cols = _columns(data or {})
    if not cols.get("telefon") or len(cols["telefon"]) < 9:
        raise ValueError("buyurtmada telefon raqami yo'q")
    if not cols.get("manzil"):
        raise ValueError("buyurtmada manzil yo'q")
    if not json.loads(cols.get("mahsulotlar") or "[]"):
        raise ValueError("buyurtmada mahsulot yo'q")
    ts = now_iso()
    cols.setdefault("bonus", "[]")
    cols.setdefault("jami", 0)
    cols.update({"call_id": call_id or "", "created_at": ts, "updated_at": ts, "phone": digits(phone),
                 "yonalish": "out" if yonalish == "out" else "in"})
    names = ", ".join(cols)
    marks = ", ".join("?" for _ in cols)
    with connect(path) as con:
        cur = con.execute(f"INSERT INTO buyurtmalar ({names}) VALUES ({marks})", tuple(cols.values()))
        return int(cur.lastrowid)


def yangila(buyurtma_id: int, data: dict, path: str | None = None) -> bool:
    """Bir qo'ng'iroqdagi o'sha buyurtma o'zgardi (miqdor, manzil ...): faqat berilgan ustunlar."""
    cols = _columns(data or {})
    if not cols:
        return olish(buyurtma_id, path) is not None
    cols["updated_at"] = now_iso()
    sets = ", ".join(f"{k}=?" for k in cols)
    with connect(path) as con:
        cur = con.execute(f"UPDATE buyurtmalar SET {sets} WHERE id=?", (*cols.values(), int(buyurtma_id)))
        return cur.rowcount > 0


def olish(buyurtma_id: int, path: str | None = None) -> dict | None:
    with connect(path) as con:
        r = con.execute("SELECT * FROM buyurtmalar WHERE id=?", (int(buyurtma_id),)).fetchone()
        return _row(r) if r else None


def royxat(*, holat: str | None = None, phone: str | None = None, call_id: str | None = None,
           dan: str | None = None, gacha: str | None = None, limit: int = 100, offset: int = 0,
           path: str | None = None) -> list[dict]:
    """Dashboard ro'yxati, yangilari birinchi. phone — oxirgi 9 raqam (buyurtma raqami yoki qo'ng'iroq raqami)."""
    where, args = [], []
    if holat:
        where.append("holat=?")
        args.append(holat)
    if call_id:
        where.append("call_id=?")
        args.append(call_id)
    if phone:
        d9 = digits(phone)[-9:]
        where.append("(telefon LIKE ? OR phone LIKE ?)")
        args += [f"%{d9}", f"%{d9}"]
    if dan:
        where.append("created_at>=?")
        args.append(dan)
    if gacha:
        where.append("created_at<?")
        args.append(gacha)
    sql = "SELECT * FROM buyurtmalar" + (" WHERE " + " AND ".join(where) if where else "") + \
        " ORDER BY id DESC LIMIT ? OFFSET ?"
    with connect(path) as con:
        return [_row(r) for r in con.execute(sql, (*args, max(1, min(int(limit), 1000)), max(0, int(offset))))]


def sanoq(path: str | None = None) -> dict:
    """{holat: soni} — dashboard sarlavhasi uchun."""
    with connect(path) as con:
        return {r["holat"]: r["n"] for r in con.execute("SELECT holat, COUNT(*) AS n FROM buyurtmalar GROUP BY holat")}


def holat_ozgartir(buyurtma_id: int, holat: str, izoh: str | None = None, path: str | None = None) -> bool:
    if holat not in HOLATLAR:
        raise ValueError(f"noma'lum holat: {holat!r}")
    with connect(path) as con:
        if izoh is None:
            cur = con.execute("UPDATE buyurtmalar SET holat=?, updated_at=? WHERE id=?",
                              (holat, now_iso(), int(buyurtma_id)))
        else:
            cur = con.execute("UPDATE buyurtmalar SET holat=?, xodim_izoh=?, updated_at=? WHERE id=?",
                              (holat, _clip(izoh, 2000), now_iso(), int(buyurtma_id)))
        return cur.rowcount > 0


def oxirgi(phone: str, path: str | None = None) -> dict | None:
    """Shu raqamning bekor qilinmagan oxirgi buyurtmasi (manzilni qayta so'ramaslik uchun). Raqam 9 xonadan kam — None."""
    d9 = digits(phone)[-9:]
    if len(d9) < 9:
        return None
    with connect(path) as con:
        r = con.execute("SELECT * FROM buyurtmalar WHERE holat!='bekor' AND (telefon LIKE ? OR phone LIKE ?) "
                        "ORDER BY id DESC LIMIT 1", (f"%{d9}", f"%{d9}")).fetchone()
        return _row(r) if r else None


def belgila_telegram(buyurtma_id: int, ok: bool, path: str | None = None) -> None:
    with connect(path) as con:
        con.execute("UPDATE buyurtmalar SET telegram=? WHERE id=?",
                    (f"{'yuborildi' if ok else 'xato'} {now_iso()}", int(buyurtma_id)))
