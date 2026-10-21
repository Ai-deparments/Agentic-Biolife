"""
Katalog snapshot'ini (data/katalog.json, QURILISH_REJASI.md §1) o'qish va kuzatish. Bot faqat shu faylni o'qiydi.

  load(path) -> CatalogIndex | None     hech qachon istisno ko'tarmaydi: fayl yo'q, JSON buzuq, versiya noma'lum —
                                        None va log; ixtiyoriy maydonlar bo'lmasa ham ishlaydi (buzuq mahsulot
                                        tashlab ketiladi, qolganlari indekslanadi)
  read_snapshot(path) -> dict | None    xom snapshot (tekshirilgan), dashboard/asboblar uchun
  KatalogStore                          current() — joriy indeks (har chaqiruvda shu yerdan oling, saqlab qo'ymang);
                                        await start_watch(path, interval=60) — birinchi yuklash, keyin fonda mtime
                                        kuzatiladi; o'zgarsa asyncio.to_thread da qayta quriladi va bir lahzada
                                        almashtiriladi. Xato bo'lsa (yoki mahsulotlar soni keskin kamaysa) eski
                                        indeks qoladi va alert (sunop.alert) yuboriladi; tiklansa "ok".

Qo'ng'iroq yo'lida bloklovchi I/O yo'q: stat, o'qish va qurish — hammasi to'g'ridan-to'g'ri asyncio.to_thread da.
Katta fayl (50 000 mahsulot) "products" ro'yxati bo'yicha bo'lib dekodlanadi: GIL har mahsulotdan keyin bo'shaydi,
event loop (ovoz oqimi) to'xtab qolmaydi.
"""

import asyncio
import gc
import json
import os
import re
import sys
import time

from .katalog import CatalogIndex

SNAPSHOT_VERSION = 1
_WS = re.compile(r"[ \t\n\r]*")


def _log(msg: str) -> None:
    print(f"  [{time.strftime('%H:%M:%S')}] [KATALOG] {msg}", flush=True)


def _json_oqi(text: str):
    """JSON obyekt; "products" massivi elementma-element raw_decode bilan (natija json.loads bilan bir xil)."""
    dec = json.JSONDecoder()
    i = _WS.match(text, 0).end()
    if text[i:i + 1] != "{":
        return json.loads(text)
    out: dict = {}
    i = _WS.match(text, i + 1).end()
    if text[i:i + 1] == "}":
        i += 1
    else:
        while True:
            if text[i:i + 1] != '"':
                raise ValueError(f"kalit kutilgan (pozitsiya {i})")
            key, i = dec.raw_decode(text, i)
            i = _WS.match(text, i).end()
            if text[i:i + 1] != ":":
                raise ValueError(f"':' kutilgan (pozitsiya {i})")
            i = _WS.match(text, i + 1).end()
            if key == "products" and text[i:i + 1] == "[":
                arr = []
                i = _WS.match(text, i + 1).end()
                if text[i:i + 1] == "]":
                    i += 1
                else:
                    while True:
                        val, i = dec.raw_decode(text, i)
                        arr.append(val)
                        i = _WS.match(text, i).end()
                        c = text[i:i + 1]
                        if c == ",":
                            i = _WS.match(text, i + 1).end()
                            continue
                        if c == "]":
                            i += 1
                            break
                        raise ValueError(f"',' yoki ']' kutilgan (pozitsiya {i})")
                out[key] = arr
            else:
                val, i = dec.raw_decode(text, i)
                out[key] = val
            i = _WS.match(text, i).end()
            c = text[i:i + 1]
            if c == ",":
                i = _WS.match(text, i + 1).end()
                continue
            if c == "}":
                i += 1
                break
            raise ValueError(f"',' yoki '}}' kutilgan (pozitsiya {i})")
    if text[i:].strip():
        raise ValueError("JSON dan keyin ortiqcha matn")
    return out


def validate(snap) -> str | None:
    """Xato matni yoki None. Faqat majburiy tuzilma: obyekt, version == 1, products — ro'yxat."""
    if not isinstance(snap, dict):
        return "snapshot JSON obyekt emas"
    v = snap.get("version")
    if isinstance(v, bool) or v != SNAPSHOT_VERSION:
        return f"noma'lum versiya: {v!r} (kutilgan {SNAPSHOT_VERSION})"
    if not isinstance(snap.get("products"), list):
        return "products ro'yxat emas"
    locs = snap.get("locations")
    if locs is not None and not isinstance(locs, list):
        return "locations ro'yxat emas"
    return None


def read_snapshot(path: str) -> dict | None:
    """Faylni o'qib tekshiradi. Xato — None va log (istisno yo'q). Bloklovchi: to_thread dan chaqiring."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        _log(f"snapshot fayli yo'q: {path}")
        return None
    except (OSError, TypeError, ValueError) as e:
        _log(f"snapshot o'qilmadi: {type(e).__name__}: {str(e)[:120]}")
        return None
    try:
        snap = _json_oqi(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError) as e:
        _log(f"snapshot JSON buzuq: {type(e).__name__}: {str(e)[:120]}")
        return None
    err = validate(snap)
    if err:
        _log(f"snapshot rad etildi: {err}")
        return None
    return snap


def load(path: str) -> CatalogIndex | None:
    """Snapshot -> CatalogIndex. Hech qachon istisno ko'tarmaydi; xato — None va log."""
    try:
        snap = read_snapshot(path)
        if snap is None:
            return None
        idx = CatalogIndex.from_snapshot(snap)
        st = idx.stats()
        if st["skipped"] or st["duplicates"]:
            _log(f"{st['skipped']} ta buzuq va {st['duplicates']} ta takror mahsulot tashlab ketildi")
        if not st["products"]:
            _log("snapshot'da mahsulot yo'q")
        return idx
    except Exception as e:  # noqa: BLE001 — buzuq fayl botni yiqitmasin
        _log(f"indeks qurilmadi: {type(e).__name__}: {str(e)[:160]}")
        return None


def _load_bg(path: str) -> CatalogIndex | None:
    """Fon oqimida yuklash. Qurish vaqtida faqat to'liq (gen2) GC o'tishlari kechiktiriladi: 50 000 mahsulotda
    ular 6 marta, har biri GIL'ni 15-160 ms ushlab event loop'ni (ovozni) to'xtatardi. Yosh avlod (gen0/gen1)
    o'tishlari qoladi — mayda va vaqt bo'yicha tarqalgan (gc.disable() bo'lsa hammasi qurishdan keyin bitta
    130+ ms li o'tishga yig'ilardi). Eski chegara qaytariladi."""
    old = gc.get_threshold()
    gc.set_threshold(old[0], old[1], max(old[2], 100_000))
    try:
        return load(path)
    finally:
        gc.set_threshold(*old)


def _signature(path: str):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except (OSError, TypeError, ValueError):
        return None


def _default_alert(kind: str, text: str, level: str, data: dict) -> None:
    try:
        from . import alert
    except Exception:  # noqa: BLE001 — alert moduli yo'q yoki sozlanmagan: faqat log
        return
    try:
        alert.event(kind, data, level=level, text=text)
    except Exception:  # noqa: BLE001
        pass


# Qisqargan snapshot ketma-ket ikki marta shu farq ichida kelsa — qabul (sync tasdiqlagan)
SHRINK_TASDIQ_TOLERANCE = 0.1


class KatalogStore:
    """Joriy katalog indeksi + fonda fayl kuzatuvchi. current() — o'qish oqimga xavfsiz (atomar almashtirish)."""

    def __init__(self, index: CatalogIndex | None = None, *, min_ratio: float = 0.5, alert=None):
        """min_ratio — yangi snapshot'dagi faol mahsulotlar eskisining shu ulushidan kam bo'lsa almashtirilmaydi
        (sync_ox ning 60 % li kamayish himoyasiga qo'shimcha; 0 — o'chiq). alert(kind, text, level, data) —
        sinovda o'rniga qo'yish uchun; standart — sunop.alert.event."""
        self._index = index
        self._path: str | None = None
        self._sig = None
        self._bad_sig = None
        self._missing_logged = False
        self._xato = False
        self._task: asyncio.Task | None = None
        self.min_ratio = float(min_ratio or 0)
        self._alert = alert or _default_alert
        self._shrunk: int | None = None          # rad etilgan qisqargan snapshot hajmi (tasdiq kutilmoqda)
        self.loaded_at: float | None = None
        self.swaps = 0

    def current(self) -> CatalogIndex | None:
        return self._index

    def _notify(self, kind: str, text: str, level: str, **data) -> None:
        try:
            self._alert(kind, text, level, data)
        except Exception as e:  # noqa: BLE001
            _log(f"alert yuborilmadi: {type(e).__name__}")

    def _accept(self, idx: CatalogIndex | None, sig, path: str) -> bool:
        if idx is None:
            self._bad_sig = sig
            self._xato = True
            keep = "eski indeks qoldi" if self._index is not None else "katalog hali yo'q"
            self._notify("katalog_yangilanmadi", f"Katalog snapshot'i o'qilmadi ({os.path.basename(path)}), {keep}",
                         "warn" if self._index is not None else "crit", path=path)
            return False
        old = self._index
        if old is not None and self.min_ratio > 0 and len(old) and len(idx) < self.min_ratio * len(old):
            prev = self._shrunk
            if prev is not None and abs(len(idx) - prev) <= SHRINK_TASDIQ_TOLERANCE * max(1, prev):
                # ketma-ket ikkinchi (yangi) snapshot ham shu hajmda — sync qisqarishni tasdiqlagan (--force):
                # qabul qilinadi, aks holda qolgan mahsulotlar narxi va qoldig'i restartgacha yangilanmasdi
                self._notify("katalog_qisqardi_qabul", f"Katalog qisqarishi tasdiqlandi: {len(idx)} ta faol mahsulot "
                             f"(oldin {len(old)}) — yangi indeks qo'yildi", "warn", yangi=len(idx), eski=len(old))
            else:
                self._shrunk = len(idx)
                self._bad_sig = sig
                self._xato = True
                self._notify("katalog_qisqardi", f"Yangi katalogda {len(idx)} ta faol mahsulot (oldin {len(old)}): "
                             f"almashtirilmadi, eski indeks qoldi. Keyingi snapshot ham shu hajmda bo'lsa qabul "
                             f"qilinadi (yoki botni qayta ishga tushiring)", "warn", yangi=len(idx), eski=len(old))
                return False
        self._shrunk = None
        self._index = idx
        self._sig, self._bad_sig = sig, None
        self.loaded_at = time.time()
        self.swaps += 1
        st = idx.stats()
        _log(f"yangilandi: {st['active']} ta faol mahsulot ({st['products']} jami), {st['build_ms']} ms, "
             f"{st.get('source')}, {st.get('generated_at')}")
        if self._xato:
            self._xato = False
            self._notify("katalog_tiklandi", f"Katalog yana yangilanmoqda: {st['active']} ta mahsulot", "ok")
        return True

    def load_now(self, path: str) -> bool:
        """Sinxron birinchi yuklash (skript va dashboard uchun; qo'ng'iroq yo'lida emas). True — almashtirildi."""
        self._path = path
        sig = _signature(path)
        if sig is None:
            _log(f"snapshot fayli yo'q: {path}")
            return False
        return self._accept(load(path), sig, path)

    async def check_now(self) -> bool:
        """Bir marta tekshirish: fayl o'zgargan bo'lsa fonda qayta quradi. True — yangi indeks qo'yildi."""
        path = self._path
        if not path:
            return False
        sig = await asyncio.to_thread(_signature, path)
        if sig is None:
            if not self._missing_logged:
                self._missing_logged = True
                _log(f"snapshot fayli yo'q: {path}")
                if self._index is None:
                    self._notify("katalog_yoq", f"Katalog snapshot fayli yo'q: {path}", "crit", path=path)
            return False
        self._missing_logged = False
        if sig == self._sig or sig == self._bad_sig:
            return False
        idx = await asyncio.to_thread(_load_bg, path)
        old = self._index
        ok = self._accept(idx, sig, path)
        drop = old if ok else idx              # almashtirilgan eski yoki rad etilgan yangi indeks
        del idx, old
        # uni hech kim ushlamagan bo'lsa (getrefcount: shu o'zgaruvchi + argument) — fonda bo'laklab bo'shatiladi
        # (bir martada 50 000 mahsulot ~50 ms GIL); kimdir ushlagan bo'lsa (davom etayotgan qidiruv) — o'zi bo'shaydi
        if drop is not None and sys.getrefcount(drop) <= 2:
            try:
                await asyncio.to_thread(drop._release_chunked)
            except Exception as e:  # noqa: BLE001
                _log(f"eski indeks bo'shatilmadi: {type(e).__name__}")
        del drop
        return ok

    async def _loop(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self.check_now()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — kuzatuvchi hech qachon o'lmasin
                _log(f"kuzatuvda xato: {type(e).__name__}: {str(e)[:120]}")

    async def start_watch(self, path: str, interval: float = 60) -> asyncio.Task:
        """Birinchi yuklash (kutiladi), keyin har interval soniyada mtime tekshiriladi. Fon vazifasini qaytaradi."""
        await self.stop()
        self._path = path
        try:
            await self.check_now()
        except Exception as e:  # noqa: BLE001
            _log(f"birinchi yuklashda xato: {type(e).__name__}: {str(e)[:120]}")
        self._task = asyncio.create_task(self._loop(max(0.01, float(interval))), name="katalog_watch")
        return self._task

    async def stop(self) -> None:
        t, self._task = self._task, None
        if t is not None and not t.done():
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
