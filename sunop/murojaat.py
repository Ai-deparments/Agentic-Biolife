"""
Murojaatlar (shikoyat, qaytarish, B2B, savol, HR, ROP) — SQLite, jurnal bilan bitta bazada (config.DB_PATH, WAL).
Dashboard (W4) o'qiydi va holatini o'zgartiradi. QURILISH_REJASI.md §3 shartnomasi:

  saqla(turi, mazmun, *, call_id, phone, lang) -> int   — sinxron; qo'ng'iroq yo'lida asyncio.to_thread bilan
  royxat(...) -> list[dict]; olish(id); holat_ozgartir(id, holat, izoh) -> bool; yangila(id, mazmun) -> bool
  async b2b_telegram(mazmun, phone, ...) -> bool        — menejerga Telegram (raqam to'liq), qayta urinish + alert;
                                                         qo'ng'iroqni kuttirmaydi (fonda — fonda_yubor)

Jadval idempotent yaratiladi (CREATE ... IF NOT EXISTS). Token hech qachon logga va xato matniga tushmaydi.
"""

import asyncio
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import alert, config

TURLAR = ("shikoyat", "qaytarish", "b2b", "savol", "hr", "rop")
HOLATLAR = ("yangi", "jarayonda", "hal_qilindi", "yopildi")
TASHKENT_TZ = timezone(timedelta(hours=5))
SCHEMA = """
CREATE TABLE IF NOT EXISTS murojaatlar (
  id INTEGER PRIMARY KEY,
  call_id TEXT, created_at TEXT NOT NULL, phone TEXT, lang TEXT,
  turi TEXT NOT NULL CHECK (turi IN ('shikoyat','qaytarish','b2b','savol','hr','rop')),
  holat TEXT NOT NULL DEFAULT 'yangi' CHECK (holat IN ('yangi','jarayonda','hal_qilindi','yopildi')),
  mazmun TEXT NOT NULL,          -- JSON
  izoh TEXT                      -- dashboard'dagi xodim izohi
);
CREATE INDEX IF NOT EXISTS murojaat_vaqt ON murojaatlar(created_at);
CREATE INDEX IF NOT EXISTS murojaat_turi ON murojaatlar(turi, holat);
CREATE INDEX IF NOT EXISTS murojaat_call ON murojaatlar(call_id);
"""
_ready: set[str] = set()
_BG: set = set()                                  # fonda yuborilayotgan Telegram xabarlari (kuzatiladi)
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


# ── Telegram (perechisleniye / korporativ so'rov — menejerga) ──
def _clip(v, n: int = 300) -> str:
    return " ".join(str(v or "").split())[:n]


def b2b_matn(mazmun: dict, phone: str, murojaat_id: int | None = None) -> str:
    """Menejer uchun xabar (raqam to'liq — u qayta qo'ng'iroq qiladi)."""
    m = mazmun or {}
    lines = [f"🏗 Yangi korporativ so'rov{f' #{murojaat_id}' if murojaat_id else ''} (perechisleniye)",
             f"Telefon: {_clip(phone, 40) or 'noma`lum'}"]
    for key, label in (("kompaniya", "Kompaniya"), ("kontakt_ismi", "Kontakt"), ("mahsulotlar", "Mollar"),
                       ("hajm", "Hajm"), ("izoh", "Izoh")):
        if m.get(key):
            lines.append(f"{label}: {_clip(m[key], 600 if key == 'mahsulotlar' else 300)}")
    lines.append(f"Vaqt: {now_iso()} (AI operator)")
    return "\n".join(lines)[:3900]


_LOCAL_URL = re.compile(r"^http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/?$", re.I)


def _safe(err: str, token: str) -> str:
    return err.replace(token, "***") if token else err


async def b2b_telegram(mazmun: dict, phone: str, *, murojaat_id: int | None = None, token: str | None = None,
                       chat: str | None = None, api_url: str | None = None, timeout: float | None = None,
                       urinish: int | None = None, pauza: float = 1.0, log=print) -> bool:
    """Menejer chat(lar)iga xabar. Xatoda pauza*2^n bilan qayta urinadi; oxirida alert (crit). Token/chat yo'q —
    log + alert, False (murojaat bazada qoladi — dashboard'da ko'rinadi). Hech qachon istisno ko'tarmaydi."""
    token = config.B2B_TG_TOKEN if token is None else token
    chat = config.B2B_TG_CHAT if chat is None else chat
    api_url = (config.TG_API_URL if api_url is None else api_url).rstrip("/")
    timeout = config.B2B_TG_TIMEOUT_SECS if timeout is None else timeout
    urinish = config.B2B_TG_URINISH if urinish is None else max(1, urinish)
    chats = [c.strip() for c in (chat or "").split(",") if c.strip()]
    tag = f" #{murojaat_id}" if murojaat_id else ""
    if not token or not chats:
        log(f"  ⚠ [B2B] B2B_TG_TOKEN / B2B_TG_CHAT yo'q — so'rov{tag} faqat dashboard'da")
        await asyncio.to_thread(alert.event, "b2b_tg_sozlanmagan", {"murojaat": murojaat_id}, "warn", "",
                                "B2B so'rov menejerga yuborilmadi: B2B_TG_TOKEN / B2B_TG_CHAT sozlanmagan — "
                                "dashboard'ni tekshiring")
        return False
    if not api_url.lower().startswith("https://") and not _LOCAL_URL.match(api_url):
        # token URL ichida ketadi — shifrsiz (http) manzilga yuborilmaydi (faqat lokal sinov serveri istisno)
        log(f"  ⛔ [B2B] TG_API_URL https:// emas — so'rov{tag} yuborilmadi (faqat dashboard'da)")
        await asyncio.to_thread(alert.event, "b2b_tg_xato", {"murojaat": murojaat_id, "xato": "TG_API_URL https emas"},
                                "crit", "", "B2B so'rov menejerga yuborilmadi: TG_API_URL https:// bo'lishi shart", 0)
        return False
    text = b2b_matn(mazmun, phone, murojaat_id)
    try:
        import httpx
    except ImportError:                                      # venv'da bor; bo'lmasa — xato emas, alert
        httpx = None
    last = ""
    pending = list(chats)
    for attempt in range(urinish):
        if httpx is None:
            last = "httpx o'rnatilmagan"
            break
        failed = []
        try:
            async with httpx.AsyncClient(timeout=timeout) as cli:
                for c in pending:
                    try:
                        r = await cli.post(f"{api_url}/bot{token}/sendMessage",
                                           json={"chat_id": c, "text": text, "disable_web_page_preview": True})
                        ok = r.status_code == 200 and bool((r.json() or {}).get("ok", True))
                        if not ok:
                            last = f"HTTP {r.status_code}"
                            failed.append(c)
                            if r.status_code in (400, 401, 403, 404):    # noto'g'ri token/chat — qayta urinish foydasiz
                                pending = []
                    except Exception as e:  # noqa: BLE001 — tarmoq xatosi: shu chat keyingi urinishda
                        last = _safe(f"{type(e).__name__}: {e}", token)[:120]       # avval yashirish, keyin kesish
                        failed.append(c)
        except Exception as e:  # noqa: BLE001
            last = _safe(f"{type(e).__name__}: {e}", token)[:120]       # avval yashirish, keyin kesish
            failed = pending
        if not failed:
            log(f"  📨 [B2B] so'rov{tag} menejerga yuborildi ({len(chats)} chat)")
            return True
        if not pending:
            break
        pending = failed
        if attempt + 1 < urinish:
            await asyncio.sleep(pauza * 2 ** attempt)
    log(f"  ⛔ [B2B] so'rov{tag} menejerga yuborilmadi: {last}")
    await asyncio.to_thread(alert.event, "b2b_tg_xato", {"murojaat": murojaat_id, "xato": last[:160]}, "crit", "",
                            f"B2B so'rov{tag} menejerga Telegram'da yuborilmadi ({last[:80]}) — dashboard'dan "
                            "qo'ng'iroq qiling", 0)
    return False


def fonda_yubor(mazmun: dict, phone: str, murojaat_id: int | None = None, path: str | None = None, **kw):
    """Telegram'ni fonda yuboradi (qo'ng'iroq kutmaydi); natija murojaat mazmuniga yoziladi (dashboard: menejerga
    yuborilgan vaqt). Qaytaradi: asyncio.Task (sinovlar kutishi uchun)."""
    async def run():
        ok = await b2b_telegram(mazmun, phone, murojaat_id=murojaat_id, **kw)
        if murojaat_id:
            note = {"telegram_yuborildi": now_iso()} if ok else {"telegram_xato": now_iso()}
            try:
                await asyncio.to_thread(yangila, murojaat_id, note, path)
            except Exception as e:  # noqa: BLE001
                print(f"  [B2B] murojaat #{murojaat_id} yangilanmadi: {e!r}", flush=True)
        return ok
    task = asyncio.get_running_loop().create_task(run())
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())       # kuzatilmagan xato logi yo'q
    return task


async def drain(timeout: float = 20) -> None:
    """Jarayon to'xtashida: fondagi xabarlar tugashini kutish."""
    if _BG:
        await asyncio.wait(set(_BG), timeout=timeout)


def saqla_fonda(turi: str, mazmun: dict, *, call_id: str = "", phone: str = "", lang: str = "") -> None:
    """Sinxron joydan (dvigatelning qutqaruv/va'da ilgaklari) — bazaga alohida oqimda yozadi, event loop kutmaydi."""
    def work():
        t0 = time.perf_counter()
        try:
            mid = saqla(turi, mazmun, call_id=call_id, phone=phone, lang=lang)
            print(f"  📝 [MUROJAAT] #{mid} {turi} ({(time.perf_counter() - t0) * 1000:.0f} ms, fonda)", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"  [MUROJAAT] {turi} yozilmadi: {e!r}", flush=True)
            alert.event("murojaat_yozilmadi", {"turi": turi, "xato": str(e)[:120]}, "crit", call_id,
                        f"Murojaat ({turi}) bazaga yozilmadi: {str(e)[:100]}")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        work()
        return
    fut = loop.run_in_executor(None, work)
    _BG.add(fut)
    fut.add_done_callback(_BG.discard)
