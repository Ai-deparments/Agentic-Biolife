"""
Murojaatlar (shikoyat, savol, qayta qo'ng'iroq, qaytarish, bosh operator) — SQLite, jurnal va buyurtmalar bilan bitta
bazada (config.DB_PATH, WAL). Dashboard o'qiydi va holatini o'zgartiradi; Telegram guruh xabari — guruh.py
(tools.py yuboradi). QURILISH_REJASI.md §3 shartnomasi:

  saqla(turi, mazmun, *, call_id, phone, lang) -> int   — sinxron; qo'ng'iroq yo'lida asyncio.to_thread bilan
  royxat(...) -> list[dict]; olish(id); holat_ozgartir(id, holat, izoh) -> bool; yangila(id, mazmun) -> bool
  saqla_fonda(...)                                       — dvigatelning sinxron ilgaklaridan (qutqaruv, va'da)

Jadval idempotent yaratiladi (CREATE ... IF NOT EXISTS).
"""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import alert, config

TURLAR = ("shikoyat", "savol", "qayta_qongiroq", "qaytarish", "operator")
HOLATLAR = ("yangi", "jarayonda", "hal_qilindi", "yopildi")
TASHKENT_TZ = timezone(timedelta(hours=5))
SCHEMA = """
CREATE TABLE IF NOT EXISTS murojaatlar (
  id INTEGER PRIMARY KEY,
  call_id TEXT, created_at TEXT NOT NULL, phone TEXT, lang TEXT,
  turi TEXT NOT NULL CHECK (turi IN ('shikoyat','savol','qayta_qongiroq','qaytarish','operator')),
  holat TEXT NOT NULL DEFAULT 'yangi' CHECK (holat IN ('yangi','jarayonda','hal_qilindi','yopildi')),
  mazmun TEXT NOT NULL,          -- JSON
  izoh TEXT                      -- dashboard'dagi xodim izohi
);
CREATE INDEX IF NOT EXISTS murojaat_vaqt ON murojaatlar(created_at);
CREATE INDEX IF NOT EXISTS murojaat_turi ON murojaatlar(turi, holat);
CREATE INDEX IF NOT EXISTS murojaat_call ON murojaatlar(call_id);
"""
_ready: set[str] = set()
_BG: set = set()                                  # fonda yozilayotgan murojaatlar (to'xtashda kutiladi)
MAX_MAZMUN_BYTES = 16_000


def now_iso() -> str:
    return datetime.now(TASHKENT_TZ).isoformat(timespec="seconds")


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


def _json(mazmun) -> str:
    if not isinstance(mazmun, dict):
        mazmun = {"matn": str(mazmun or "")}
    text = json.dumps(mazmun, ensure_ascii=False, default=str)
    if len(text.encode()) > MAX_MAZMUN_BYTES:                # buzuq/juda uzun argument bazani to'ldirmasin
        text = json.dumps({"matn": text[:MAX_MAZMUN_BYTES // 4], "qisqartirildi": True}, ensure_ascii=False)
    return text


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    try:
        d["mazmun"] = json.loads(d.get("mazmun") or "{}")
    except ValueError:
        d["mazmun"] = {"matn": d.get("mazmun")}
    return d


def saqla(turi: str, mazmun: dict, *, call_id: str = "", phone: str = "", lang: str = "",
          path: str | None = None) -> int:
    """Yangi murojaat (holat 'yangi'). Noto'g'ri turi — ValueError (jadval CHECK ham ushlaydi)."""
    if turi not in TURLAR:
        raise ValueError(f"noma'lum murojaat turi: {turi!r}")
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())    # faqat raqamlar (jurnal.calls.phone kabi)
    with connect(path) as con:
        cur = con.execute("INSERT INTO murojaatlar (call_id, created_at, phone, lang, turi, mazmun) VALUES "
                          "(?, ?, ?, ?, ?, ?)", (call_id or "", now_iso(), digits, lang or "", turi, _json(mazmun)))
        return int(cur.lastrowid)


def yangila(murojaat_id: int, mazmun: dict, path: str | None = None) -> bool:
    """Mazmunga maydon qo'shadi/yangilaydi (bitta qo'ng'iroqdagi o'sha murojaat: masalan Telegram yuborildi)."""
    with connect(path) as con:
        row = con.execute("SELECT mazmun FROM murojaatlar WHERE id=?", (int(murojaat_id),)).fetchone()
        if row is None:
            return False
        try:
            cur = json.loads(row["mazmun"] or "{}")
        except ValueError:
            cur = {}
        cur = cur if isinstance(cur, dict) else {"matn": cur}
        cur.update(mazmun if isinstance(mazmun, dict) else {"matn": str(mazmun)})
        con.execute("UPDATE murojaatlar SET mazmun=? WHERE id=?", (_json(cur), int(murojaat_id)))
        return True


def olish(murojaat_id: int, path: str | None = None) -> dict | None:
    with connect(path) as con:
        r = con.execute("SELECT * FROM murojaatlar WHERE id=?", (int(murojaat_id),)).fetchone()
        return _row(r) if r else None


def royxat(*, turi: str | None = None, holat: str | None = None, phone: str | None = None,
           call_id: str | None = None, dan: str | None = None, gacha: str | None = None, limit: int = 100,
           offset: int = 0, path: str | None = None) -> list[dict]:
    """Dashboard ro'yxati, yangilari birinchi. dan/gacha — created_at (ISO) oralig'i; phone — oxirgi 9 raqam."""
    where, args = [], []
    if turi:
        where.append("turi=?")
        args.append(turi)
    if holat:
        where.append("holat=?")
        args.append(holat)
    if call_id:
        where.append("call_id=?")
        args.append(call_id)
    if phone:
        digits = "".join(ch for ch in phone if ch.isdigit())[-9:]
        where.append("phone LIKE ?")
        args.append(f"%{digits}")
    if dan:
        where.append("created_at>=?")
        args.append(dan)
    if gacha:
        where.append("created_at<?")
        args.append(gacha)
    sql = "SELECT * FROM murojaatlar" + (" WHERE " + " AND ".join(where) if where else "") + \
        " ORDER BY id DESC LIMIT ? OFFSET ?"
    with connect(path) as con:
        return [_row(r) for r in con.execute(sql, (*args, max(1, min(int(limit), 1000)), max(0, int(offset))))]


def sanoq(path: str | None = None) -> dict:
    """{turi: {holat: soni}} — dashboard sarlavhasi uchun."""
    out: dict = {}
    with connect(path) as con:
        for r in con.execute("SELECT turi, holat, COUNT(*) AS n FROM murojaatlar GROUP BY turi, holat"):
            out.setdefault(r["turi"], {})[r["holat"]] = r["n"]
    return out


def holat_ozgartir(murojaat_id: int, holat: str, izoh: str | None = None, path: str | None = None) -> bool:
    if holat not in HOLATLAR:
        raise ValueError(f"noma'lum holat: {holat!r}")
    with connect(path) as con:
        if izoh is None:
            cur = con.execute("UPDATE murojaatlar SET holat=? WHERE id=?", (holat, int(murojaat_id)))
        else:
            cur = con.execute("UPDATE murojaatlar SET holat=?, izoh=? WHERE id=?", (holat, izoh, int(murojaat_id)))
        return cur.rowcount > 0


async def drain(timeout: float = 20) -> None:
    """Jarayon to'xtashida: fonda yozilayotgan murojaatlar tugashini kutish."""
    if _BG:
        await asyncio.wait(set(_BG), timeout=timeout)


def saqla_fonda(turi: str, mazmun: dict, *, call_id: str = "", phone: str = "", lang: str = "",
                on_saved=None) -> None:
    """Sinxron joydan (dvigatelning qutqaruv/va'da ilgaklari) — bazaga alohida oqimda yozadi, event loop kutmaydi.
    on_saved(murojaat_id) — yozilgandan keyin shu oqimda (BIOLIFE: guruh xabarini rejalashtirish uchun)."""
    def work():
        t0 = time.perf_counter()
        try:
            mid = saqla(turi, mazmun, call_id=call_id, phone=phone, lang=lang)
            print(f"  📝 [MUROJAAT] #{mid} {turi} ({(time.perf_counter() - t0) * 1000:.0f} ms, fonda)", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"  [MUROJAAT] {turi} yozilmadi: {e!r}", flush=True)
            alert.event("murojaat_yozilmadi", {"turi": turi, "xato": str(e)[:120]}, "crit", call_id,
                        f"Murojaat ({turi}) bazaga yozilmadi: {str(e)[:100]}")
            mid = None
        if on_saved is not None:
            try:
                on_saved(mid)
            except Exception as e:  # noqa: BLE001
                print(f"  [MUROJAAT] {turi}: yozuvdan keyingi ish bajarilmadi: {e!r}", flush=True)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        work()
        return
    fut = loop.run_in_executor(None, work)
    _BG.add(fut)
    fut.add_done_callback(_BG.discard)
