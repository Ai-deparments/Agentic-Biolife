"""
Dashboard ma'lumot qatlami: jurnal (calls), murojaatlar, katalog snapshot va katalog bazasi (sync_runs, tarkib
tasdiqlash navbati).

- Jurnal va murojaatlar o'qilishi — faqat o'qish rejimidagi SQLite ulanishi (uri mode=ro): sxema yozmaydi, bot
  jarayoniga yozish qulfini olmaydi. Yagona yozuv — murojaat holatini o'zgartirish.
- Hamma SQL parametrli (?): foydalanuvchi matni hech qachon so'rov matniga qo'shilmaydi.
- Ixtiyoriy modullar (sunop.murojaat — W1, sunop.katalog_snapshot — W2, oxsync.db — W3) bo'lmasa ham ishlaydi:
  o'rniga shartnoma (QURILISH_REJASI.md) bo'yicha o'z zaxirasi yoki "mavjud emas" (MavjudEmas).
- Hamma funksiya sinxron: FastAPI ularni thread pool'da chaqiradi (event loop bloklanmaydi).
"""

import csv
import dataclasses
import importlib
import inspect
import io
import json
import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("dashboard")

TASHKENT_TZ = timezone(timedelta(hours=5))

TURLAR = ("shikoyat", "qaytarish", "b2b", "savol", "rop", "hr")
HOLATLAR = ("yangi", "jarayonda", "hal_qilindi", "yopildi")
OCHIQ = ("yangi", "jarayonda")
# Ruxsat etilgan o'tishlar: oldinga (bosqich tashlab ham — masalan spam darhol yopiladi) va qayta ochish
OTISHLAR = {"yangi": ("jarayonda", "hal_qilindi", "yopildi"), "jarayonda": ("hal_qilindi", "yopildi"),
            "hal_qilindi": ("yopildi", "jarayonda"), "yopildi": ("jarayonda",)}
QONGIROQ_HOLATLARI = ("tugadi", "jim", "xato", "jarayonda")
TILLAR = ("uz", "ru", "en")
MAX_IZOH = 2000
KATALOG_ESKIRISH_DAQ = 120          # POYDEVOR 7-oltin qoida: last_ok 2 soatdan eski — "katalog eskirdi"


class MavjudEmas(Exception):
    """Ixtiyoriy modul, fayl yoki baza yo'q (yoki o'qilmadi): sahifa xato bermaydi, "mavjud emas" ko'rsatadi."""


# ── Yordamchilar ──
def hozir() -> datetime:
    return datetime.now(TASHKENT_TZ)


def iso(dt: datetime) -> str:
    return dt.astimezone(TASHKENT_TZ).isoformat(timespec="seconds")


def bugun() -> date:
    return hozir().date()


def raqamlar(matn: str | None) -> str:
    return re.sub(r"\D", "", matn or "")[:15]


def sana(matn: str | None) -> date | None:
    try:
        return date.fromisoformat((matn or "").strip()[:10]) if matn else None
    except ValueError:
        return None


def _tel_naqsh(d: str) -> str:
    """Oxirgi 9 raqam bo'yicha ('998901234567' va '901234567' — bitta mijoz, jurnal.last_lang kabi)."""
    return f"%{d[-9:]}" if len(d) >= 9 else f"%{d}%"


def _loads(matn, default):
    if isinstance(matn, (dict, list)):
        return matn
    try:
        return json.loads(matn) if matn else default
    except (TypeError, ValueError):
        return default


def _ro_ulanish(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=2)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def _ro(path: str | None):
    """Faqat o'qish. Fayl yo'q — None (bo'sh baza yaratilmaydi)."""
    if not path or not os.path.exists(path):
        yield None
        return
    try:
        con = _ro_ulanish(path)
    except sqlite3.Error as e:
        raise MavjudEmas(f"jurnal ochilmadi ({type(e).__name__})") from e
    try:
        yield con
    except sqlite3.Error as e:
        raise MavjudEmas(f"jurnal o'qilmadi ({type(e).__name__}: {str(e)[:80]})") from e
    finally:
        con.close()


def _jadval_bor(con: sqlite3.Connection, nom: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nom,)).fetchone() is not None


def _ustunlar(con: sqlite3.Connection, jadval: str) -> set[str]:
    # jadval nomi — koddagi doimiy (foydalanuvchidan emas)
    return {r[1] for r in con.execute(f"PRAGMA table_info({jadval})")}


def _tanla(bor: set[str], kerak: tuple[str, ...]) -> str:
    """Eski bazada ustun bo'lmasa '' qaytariladi (o'qish rejimida migratsiya qilinmaydi)."""
    return ", ".join(c if c in bor else f"'' AS {c}" for c in kerak)


# ── Jurnal: qo'ng'iroqlar ──
class Jurnal:
    USTUNLAR = ("id", "direction", "started_at", "ended_at", "duration_s", "phone", "persona", "status", "lang",
                "ended_by", "end_detail", "latency_p50_ms")

    def __init__(self, path: str):
        self.path = path

    @staticmethod
    def _shart(bor: set[str], *, dan: date | None = None, gacha: date | None = None, til: str = "",
               holat: str = "", tel: str = "", since_iso: str = "") -> tuple[str, list] | None:
        w, p = ["1=1"], []
        if dan:
            w.append("started_at >= ?")
            p.append(dan.isoformat())
        if gacha:
            w.append("started_at < ?")
            p.append((gacha + timedelta(days=1)).isoformat())
        if since_iso:
            w.append("started_at >= ?")
            p.append(since_iso)
        if til:
            if "lang" not in bor:
                return None
            w.append("lang = ?")
            p.append(til)
        if holat:
            w.append("status = ?")
            p.append(holat)
        if tel:
            w.append("phone LIKE ?")
            p.append(_tel_naqsh(tel))
        return " AND ".join(w), p

    def royxat(self, *, dan: date | None = None, gacha: date | None = None, til: str = "", holat: str = "",
               tel: str = "", limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "calls"):
                return [], 0
            bor = _ustunlar(con, "calls")
            sh = self._shart(bor, dan=dan, gacha=gacha, til=til, holat=holat, tel=tel)
            if sh is None:
                return [], 0
            where, p = sh
            jami = con.execute(f"SELECT COUNT(*) FROM calls WHERE {where}", p).fetchone()[0]
            turn = ("CASE WHEN json_valid(turns) THEN json_array_length(turns) ELSE 0 END" if "turns" in bor
                    else "0")
            rows = con.execute(f"SELECT {_tanla(bor, self.USTUNLAR)}, {turn} AS turn_soni FROM calls "
                               f"WHERE {where} ORDER BY started_at DESC LIMIT ? OFFSET ?",
                               (*p, int(limit), int(offset))).fetchall()
        return [dict(r) for r in rows], jami

    def ol(self, call_id: str) -> dict | None:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "calls"):
                return None
            r = con.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
        if r is None:
            return None
        d = dict(r)
        for k, default in (("turns", []), ("lead_data", {}), ("calc", {}), ("analysis", None), ("metrics", {})):
            if k in d:
                d[k] = _loads(d[k], default)
        turns = d.get("turns")
        d["turns"] = [t for t in turns if isinstance(t, dict)] if isinstance(turns, list) else []
        for k in ("metrics", "lead_data", "calc"):
            if not isinstance(d.get(k), dict):
                d[k] = {}
        if not isinstance(d.get("analysis"), dict):
            d["analysis"] = None
        return d

    def hisob(self, since_iso: str) -> dict:
        """Bosh sahifa: shu vaqtdan beri qo'ng'iroqlar soni holat va til bo'yicha."""
        bosh = {"jami": 0, "tugadi": 0, "jim": 0, "xato": 0, "jarayonda": 0, "ortacha_s": None, "tillar": {}}
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "calls"):
                return bosh
            for r in con.execute("SELECT status, COUNT(*) AS n, AVG(duration_s) AS o FROM calls "
                                 "WHERE started_at >= ? GROUP BY status", (since_iso,)):
                bosh["jami"] += r["n"]
                if r["status"] in bosh:
                    bosh[r["status"]] = r["n"]
                if r["status"] == "tugadi":
                    bosh["ortacha_s"] = r["o"]
            if "lang" in _ustunlar(con, "calls"):
                bosh["tillar"] = {(r["lang"] or "?"): r["n"] for r in con.execute(
                    "SELECT lang, COUNT(*) AS n FROM calls WHERE started_at >= ? GROUP BY lang ORDER BY n DESC",
                    (since_iso,))}
        return bosh

    def mijozlar(self, *, kun: int = 30, limit: int = 100) -> list[dict]:
        since = iso(hozir() - timedelta(days=kun))
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "calls"):
                return []
            rows = con.execute("SELECT phone, COUNT(*) AS n, MAX(started_at) AS oxirgi FROM calls "
                               "WHERE phone != '' AND started_at >= ? GROUP BY phone ORDER BY oxirgi DESC LIMIT ?",
                               (since, int(limit))).fetchall()
        return [dict(r) for r in rows]


# ── Murojaatlar (W1: sunop/murojaat.py; jadval sxemasi QURILISH_REJASI.md §3) ──
MAZMUN_NOMLARI = {
    "kompaniya": "Kompaniya", "stir": "STIR (INN)", "kontakt_ismi": "Kontakt ismi", "ism": "Ism",
    "mahsulotlar": "Mahsulotlar", "mahsulot": "Mahsulot", "mahsulot_id": "Mahsulot ID", "hajm": "Hajm",
    "izoh": "Izoh", "sabab": "Sabab", "tavsif": "Tavsif", "sotilgan_usul": "Sotilgan usul",
    "nuqson_bor": "Nuqson bormi", "ishlatilgan": "Ishlatilganmi", "chek_bor": "Chek bormi",
    "kun_otgan": "Necha kun o'tgan", "qoida": "Qoida", "tushuntirish": "Bot tushuntirishi", "xodim": "Xodim",
    "filial": "Filial", "qayerda": "Qayerda", "qachon": "Qachon", "nima_boldi": "Nima bo'ldi",
    "kutilgan": "Mijoz nima kutadi", "savol": "Savol", "javob": "Javob", "telegram": "Telegram",
    "telegram_yuborildi": "Menejerga yuborildi", "rop": "ROP'ga ulandi", "rop_id": "ROP murojaati",
    "qadoq_saqlangan": "Qadoq va yorliq saqlanganmi", "toifa": "Toifa", "asos": "Asos",
}


def mazmun_qatorlari(mazmun) -> list[tuple[str, str]]:
    """Murojaat mazmuni (JSON obyekt) → (nom, qiymat) qatorlari. Matn sahifada Jinja autoescape bilan chiqadi."""
    if not isinstance(mazmun, dict):
        return [("Matn", str(mazmun or ""))]
    out = []
    for k, v in mazmun.items():
        nom = MAZMUN_NOMLARI.get(str(k), str(k).replace("_", " ").capitalize())
        out.append((nom, qiymat_matni(v)))
    return out


def qiymat_matni(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "ha" if v else "yo'q"
    if isinstance(v, list):
        return ", ".join(qiymat_matni(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False, indent=1)
    return str(v)


def _qisqa(mazmun, n: int = 140) -> str:
    matn = "; ".join(f"{k}: {v}" for k, v in mazmun_qatorlari(mazmun) if v and v != "—")
    return matn if len(matn) <= n else matn[: n - 1] + "…"


def _csv_xavfsiz(v) -> str:
    """CSV formula in'ektsiyasi: mijoz gapidan kelgan "=..." Excel'da formula bo'lib ishlamasin."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


class Murojaatlar:
    USTUNLAR = ("id", "call_id", "created_at", "phone", "lang", "turi", "holat", "mazmun", "izoh")

    def __init__(self, path: str, *, w1: bool = True):
        self.path = path
        self.w1 = w1                    # False — W1 moduli bo'lsa ham o'z SQL'i (sinov va zaxira)

    @staticmethod
    def _qator(r) -> dict:
        d = dict(r)
        d["mazmun_xom"] = d.get("mazmun") or ""
        m = _loads(d.get("mazmun"), None)
        d["mazmun"] = m if isinstance(m, dict) else {"matn": d["mazmun_xom"]}
        d["qisqa"] = _qisqa(d["mazmun"])
        return d

    def royxat(self, *, turi: str = "", holat: str = "", tel: str = "", call_id: str = "",
               limit: int = 50, offset: int = 0) -> tuple[list[dict], int, bool]:
        """(qatorlar, jami, jadval_bor). holat: '' | 'ochiq' | HOLATLAR dan biri."""
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "murojaatlar"):
                return [], 0, False
            bor = _ustunlar(con, "murojaatlar")
            w, p = ["1=1"], []
            if turi:
                w.append("turi = ?")
                p.append(turi)
            if holat == "ochiq":
                w.append("holat IN (?, ?)")
                p.extend(OCHIQ)
            elif holat:
                w.append("holat = ?")
                p.append(holat)
            if tel:
                w.append("phone LIKE ?")
                p.append(_tel_naqsh(tel))
            if call_id:
                w.append("call_id = ?")
                p.append(call_id)
            where = " AND ".join(w)
            jami = con.execute(f"SELECT COUNT(*) FROM murojaatlar WHERE {where}", p).fetchone()[0]
            rows = con.execute(f"SELECT {_tanla(bor, self.USTUNLAR)} FROM murojaatlar WHERE {where} "
                               f"ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                               (*p, int(limit), int(offset))).fetchall()
        return [self._qator(r) for r in rows], jami, True

    def ol(self, mid: int) -> dict | None:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "murojaatlar"):
                return None
            r = con.execute(f"SELECT {_tanla(_ustunlar(con, 'murojaatlar'), self.USTUNLAR)} FROM murojaatlar "
                            f"WHERE id = ?", (int(mid),)).fetchone()
        return self._qator(r) if r else None

    def hisob(self, since_iso: str = "") -> dict[str, int]:
        """Turi bo'yicha soni (since_iso dan beri; bo'sh — hammasi)."""
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "murojaatlar"):
                return {}
            rows = con.execute("SELECT turi, COUNT(*) AS n FROM murojaatlar WHERE created_at >= ? GROUP BY turi",
                               (since_iso,)).fetchall()
        return {r["turi"]: r["n"] for r in rows}

    def ochiq_hisob(self) -> dict[str, int]:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "murojaatlar"):
                return {}
            rows = con.execute("SELECT turi, COUNT(*) AS n FROM murojaatlar WHERE holat IN (?, ?) GROUP BY turi",
                               OCHIQ).fetchall()
        return {r["turi"]: r["n"] for r in rows}

    def call_soni(self, call_ids: list[str]) -> dict[str, int]:
        ids = [c for c in call_ids if c][:500]
        if not ids:
            return {}
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "murojaatlar"):
                return {}
            savol = ",".join("?" * len(ids))
            rows = con.execute(f"SELECT call_id, COUNT(*) AS n FROM murojaatlar WHERE call_id IN ({savol}) "
                               f"GROUP BY call_id", ids).fetchall()
        return {r["call_id"]: r["n"] for r in rows}

    # ── yozuv: holat o'zgarishi ──
    def _w1_funksiya(self):
        """W1 ning sunop.murojaat.holat_ozgartir(id, holat, izoh) — shu bazaga yozishi aniq bo'lsa."""
        if not self.w1:
            return None
        try:
            m = importlib.import_module("sunop.murojaat")
        except ImportError:
            return None
        except Exception as e:  # noqa: BLE001 — W1 moduli import paytida yiqilsa ham dashboard ishlayversin
            log.warning("sunop.murojaat import qilinmadi: %s", type(e).__name__)
            return None
        fn = getattr(m, "holat_ozgartir", None)
        if not callable(fn):
            return None
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return None
        for nom in ("path", "db_path"):
            if nom in params:
                return lambda mid, holat, izoh: fn(mid, holat, izoh, **{nom: self.path})
        try:
            from sunop import config
            standart = getattr(m, "DB_PATH", None) or config.DB_PATH
        except Exception:  # noqa: BLE001
            return None
        if standart and os.path.abspath(standart) == os.path.abspath(self.path):
            return fn
        return None

    def holat_ozgartir(self, mid: int, yangi: str, izoh: str, kim: str) -> dict:
        """Holatni o'zgartiradi va izoh tarixiga qator qo'shadi ("[sana] kim: eski → yangi — izoh").
        ValueError — noto'g'ri holat/o'tish, LookupError — murojaat yo'q."""
        if yangi not in HOLATLAR:
            raise ValueError("noto'g'ri holat")
        izoh = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", (izoh or "")).strip()
        if len(izoh) > MAX_IZOH:
            raise ValueError(f"izoh {MAX_IZOH} belgidan uzun")
        if not self.path or not os.path.exists(self.path):
            raise LookupError("murojaat topilmadi")
        con = sqlite3.connect(self.path, timeout=5)
        try:
            con.execute("BEGIN IMMEDIATE")
            if not _jadval_bor(con, "murojaatlar"):
                raise LookupError("murojaat topilmadi")
            r = con.execute("SELECT holat, izoh FROM murojaatlar WHERE id = ?", (int(mid),)).fetchone()
            if r is None:
                raise LookupError("murojaat topilmadi")
            eski, eski_izoh = r[0], r[1] or ""
            if yangi == eski and not izoh:
                raise ValueError("o'zgarish yo'q: holat o'sha, izoh bo'sh")
            if yangi != eski and yangi not in OTISHLAR.get(eski, ()):
                raise ValueError(f"{eski} → {yangi} o'tishi mumkin emas")
            vaqt = hozir().strftime("%Y-%m-%d %H:%M")
            qator = f"[{vaqt}] {kim}: " + (f"{eski} → {yangi}" if yangi != eski else "izoh") + (
                f" — {izoh}" if izoh else "")
            toliq = f"{eski_izoh}\n{qator}" if eski_izoh else qator
            fn = self._w1_funksiya()
            if fn is None:
                con.execute("UPDATE murojaatlar SET holat = ?, izoh = ? WHERE id = ?", (yangi, toliq, int(mid)))
                con.commit()
            else:
                con.rollback()          # qulf bo'shatiladi: yozuvni W1 funksiyasi o'zi qiladi
        except sqlite3.Error as e:
            raise MavjudEmas(f"murojaat yozilmadi ({type(e).__name__})") from e
        finally:
            con.close()
        if fn is not None:
            try:
                if fn(int(mid), yangi, toliq) is False:          # W1: qator yangilanmadi
                    raise LookupError("murojaat topilmadi")
            except (ValueError, LookupError):
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("sunop.murojaat.holat_ozgartir xatosi: %s", type(e).__name__)
                raise MavjudEmas(f"murojaat yozilmadi ({type(e).__name__})") from None
        log.info("murojaat #%s holati: %s -> %s (%s)", int(mid), eski, yangi, kim)
        return self.ol(int(mid)) or {}

    def csv(self, *, turi: str = "", holat: str = "", ajratgich: str = ";") -> str:
        """Excel uchun: UTF-8 BOM, standart ';' (ruscha/o'zbekcha Windows'da Excel shuni kutadi)."""
        rows, _, _ = self.royxat(turi=turi, holat=holat, limit=100_000)
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.writer(buf, delimiter=ajratgich, lineterminator="\r\n")
        w.writerow(["id", "sana", "turi", "holat", "telefon", "til", "qongiroq_id", "mazmun", "mazmun_json", "izoh"])
        for r in rows:
            w.writerow([_csv_xavfsiz(x) for x in (
                r.get("id"), r.get("created_at"), r.get("turi"), r.get("holat"), r.get("phone"), r.get("lang"),
                r.get("call_id"), "; ".join(f"{k}: {v}" for k, v in mazmun_qatorlari(r["mazmun"])),
                json.dumps(r["mazmun"], ensure_ascii=False), r.get("izoh"))])
        return buf.getvalue()


# ── Katalog snapshot (W2: sunop/katalog_snapshot.load → CatalogIndex; bo'lmasa o'z zaxira qidiruvi) ──
_APOSTROF = str.maketrans({c: "" for c in "'`ʻʼ‘’′´"})
_KIRILL = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i",
           "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
           "у": "u", "ф": "f", "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "",
           "э": "e", "ю": "yu", "я": "ya", "ў": "o", "қ": "q", "ғ": "g", "ҳ": "h"}
_KIRILL_T = str.maketrans(_KIRILL)


def oddiy_normal(matn: str) -> str:
    """Zaxira qidiruv uchun sodda normallashtirish (asosiysi — W2 ning katalog.normalize)."""
    s = (matn or "").lower().translate(_APOSTROF).translate(_KIRILL_T)
    s = re.sub(r"(\d)([^\W\d_])", r"\1 \2", s)
    s = re.sub(r"([^\W\d_])(\d)", r"\1 \2", s)
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


@dataclasses.dataclass(frozen=True)
class _Hit:
    product: dict
    score: float
    matched: tuple = ()


class OddiyIndeks:
    """sunop.katalog (W2) bo'lmaganda: snapshot JSON ustida oddiy so'z qidiruvi (dashboard uchun yetarli)."""

    MAYDONLAR = ("name", "name_uz", "name_ru", "sku", "barcode", "brand", "manufacturer", "category", "color",
                 "size_text")

    def __init__(self, snap: dict):
        self.snap = snap if isinstance(snap, dict) else {}
        self.products = [p for p in (self.snap.get("products") or []) if isinstance(p, dict)]
        self._by_id = {str(p.get("id")): p for p in self.products}
        self._matn = []
        for p in self.products:
            qism = [str(p.get(k) or "") for k in self.MAYDONLAR] + [str(a) for a in (p.get("aliases") or [])]
            self._matn.append(" " + oddiy_normal(" ".join(qism)) + " ")

    @classmethod
    def from_snapshot(cls, snap: dict) -> "OddiyIndeks":
        return cls(snap)

    def search(self, query: str, *, lang: str = "uz", size=None, color=None, location: str | None = None,
               limit: int = 3) -> list[_Hit]:
        tokens = oddiy_normal(query).split()
        if not tokens:
            return []
        hits = []
        for p, matn in zip(self.products, self._matn):
            mos = tuple(t for t in tokens if t in matn)
            if not mos or len(mos) * 2 < len(tokens):
                continue
            score = len(mos) / len(tokens)
            if location and (p.get("stock") or {}).get(location):
                score += 0.01
            hits.append(_Hit(p, min(1.0, score), mos))
        hits.sort(key=lambda h: (-h.score, not h.product.get("active", True), len(str(h.product.get("name")))))
        return hits[: max(1, int(limit))]

    def get(self, product_id: str) -> dict | None:
        return self._by_id.get(str(product_id))

    def locations(self) -> list[dict]:
        return [x for x in (self.snap.get("locations") or []) if isinstance(x, dict)]

    def stats(self) -> dict:
        return {"products": len(self.products), "generated_at": self.snap.get("generated_at"),
                "source": self.snap.get("source")}


class Katalog:
    """Snapshot fayli o'zgarsa (mtime/hajm) qayta yuklanadi. W2 indeksi bo'lsa o'sha, bo'lmasa OddiyIndeks."""

    def __init__(self, path: str, *, w2: bool = True):
        self.path = path
        self.w2 = w2
        self._kalit = None
        self._indeks = None
        self._rejim = ""
        self._sabab = ""
        self._lock = threading.Lock()

    def _yukla(self):
        if self.w2:
            try:
                load = importlib.import_module("sunop.katalog_snapshot").load
            except (ImportError, AttributeError):
                load = None
            except Exception as e:  # noqa: BLE001
                log.warning("sunop.katalog_snapshot import qilinmadi: %s", type(e).__name__)
                load = None
            if load is not None:
                idx = load(self.path)
                if idx is None:
                    raise MavjudEmas("snapshot o'qilmadi (katalog_snapshot.load None qaytardi)")
                return idx, "CatalogIndex"
        try:
            with open(self.path, encoding="utf-8") as f:
                snap = json.load(f)
        except (OSError, ValueError) as e:
            raise MavjudEmas(f"snapshot o'qilmadi ({type(e).__name__})") from e
        if not isinstance(snap, dict) or not isinstance(snap.get("products"), list):
            raise MavjudEmas("snapshot formati noto'g'ri (products yo'q)")
        if self.w2:                     # katalog_snapshot yo'q, lekin qidiruv moduli bor — W2 indeksi JSON'dan
            try:
                cls = importlib.import_module("sunop.katalog").CatalogIndex
            except (ImportError, AttributeError):
                cls = None
            except Exception as e:  # noqa: BLE001
                log.warning("sunop.katalog import qilinmadi: %s", type(e).__name__)
                cls = None
            if cls is not None:
                return cls.from_snapshot(snap), "CatalogIndex"
        return OddiyIndeks(snap), "zaxira qidiruv (sunop.katalog yo'q)"

    def indeks(self):
        """CatalogIndex (yoki OddiyIndeks). MavjudEmas — fayl yo'q yoki o'qilmadi."""
        try:
            st = os.stat(self.path)
        except (OSError, TypeError):
            raise MavjudEmas("katalog snapshot fayli yo'q") from None
        kalit = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if kalit != self._kalit:
                self._kalit = kalit
                try:
                    self._indeks, self._rejim = self._yukla()
                    self._sabab = ""
                except MavjudEmas as e:
                    self._indeks, self._sabab = None, str(e)
                except Exception as e:  # noqa: BLE001 — buzuq snapshot dashboard'ni yiqitmasin
                    self._indeks, self._sabab = None, f"snapshot yuklanmadi ({type(e).__name__})"
            if self._indeks is None:
                raise MavjudEmas(self._sabab or "katalog mavjud emas")
            return self._indeks

    def holat(self) -> dict:
        """Bosh sahifa va mahsulotlar sahifasi uchun: mavjudmi, nechta mahsulot, qachon yaratilgan, eskirganmi."""
        try:
            idx = self.indeks()
        except MavjudEmas as e:
            return {"mavjud": False, "sabab": str(e)}
        try:
            st = idx.stats() or {}
        except Exception:  # noqa: BLE001
            st = {}
        soni = next((st[k] for k in ("products", "count", "mahsulotlar", "n", "total") if isinstance(st.get(k), int)),
                    None)
        gen = st.get("generated_at")
        yosh = None
        try:
            if gen:
                dt = datetime.fromisoformat(str(gen))
                dt = dt if dt.tzinfo else dt.replace(tzinfo=TASHKENT_TZ)
                yosh = (hozir() - dt).total_seconds() / 60
        except ValueError:
            pass
        if yosh is None:
            try:
                yosh = (hozir().timestamp() - os.path.getmtime(self.path)) / 60
            except OSError:
                pass
        return {"mavjud": True, "soni": soni, "generated_at": gen, "source": st.get("source"),
                "yosh_daq": yosh, "eskirgan": yosh is not None and yosh > KATALOG_ESKIRISH_DAQ, "rejim": self._rejim}

    def joylar(self) -> list[dict]:
        try:
            return [x for x in (self.indeks().locations() or []) if isinstance(x, dict)]
        except MavjudEmas:
            return []

    def qidir(self, q: str, *, filial: str = "", limit: int = 20) -> list[dict]:
        idx = self.indeks()
        q = (q or "").strip()[:200]
        if not q:
            return []
        out, korildi = [], set()
        p = idx.get(q) if hasattr(idx, "get") else None      # aniq ID (ox:12345) bo'yicha
        if isinstance(p, dict):
            out.append({"product": p, "score": 1.0, "matched": ("id",)})
            korildi.add(str(p.get("id")))
        for h in idx.search(q, lang="uz", location=filial or None, limit=limit):
            pr = getattr(h, "product", None)
            if not isinstance(pr, dict) or str(pr.get("id")) in korildi:
                continue
            korildi.add(str(pr.get("id")))
            out.append({"product": pr, "score": float(getattr(h, "score", 0) or 0),
                        "matched": tuple(getattr(h, "matched", ()) or ())})
        return out[:limit]

    def ol(self, product_id: str) -> dict | None:
        try:
            idx = self.indeks()
        except MavjudEmas:
            return None
        return idx.get(product_id) if hasattr(idx, "get") else None


# ── Katalog bazasi (W3: oxsync.db — sync_runs/sync_state) va tarkib navbati (W5: specs.store) ──
def _dict(row) -> dict:
    if isinstance(row, dict):
        return dict(row)
    if dataclasses.is_dataclass(row) and not isinstance(row, type):
        return dataclasses.asdict(row)
    if hasattr(row, "_asdict"):
        return dict(row._asdict())
    if hasattr(row, "keys"):
        try:
            return {k: row[k] for k in row.keys()}
        except (TypeError, KeyError):
            pass
    return {"qiymat": str(row)}


def _mos_kw(fn, kw: dict, *, birinchisiz: bool = False) -> dict:
    """Funksiya qabul qiladigan nomli argumentlargina (har xil modul API'si bilan bitta chaqiruv)."""
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return {}
    if birinchisiz and params:
        params = params[1:]
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return dict(kw)
    nomlar = {p.name for p in params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    return {k: v for k, v in kw.items() if k in nomlar}


def _xato_matni(e: Exception) -> str:
    """Modul xatosi foydalanuvchiga: domen xatosi (StoreError, SyncError) matni bilan, qolgani — faqat turi
    (baza xatosi matnida DSN/host bo'lishi mumkin)."""
    nom = type(e).__name__
    if nom.endswith(("StoreError", "SyncError")):
        return f"{nom}: {str(e)[:200]}"
    return nom


class KatalogBaza:
    """Ikki manba ustidan yupqa moslashtiruvchi:
    - sync_runs / sync_state — oxsync.db (W3): open_db() → runs(job, limit), state(job);
    - tarkib tasdiqlash navbati — specs.store (W5): open_store() → queue_list / approve / reject; bo'lmasa
      CatalogDB'dagi navbat metodlari (agar bo'lsa).
    Har chaqiruvda yangi ulanish ochiladi va yopiladi (SQLite ulanishi bitta oqimga bog'langan, FastAPI esa
    endpoint'larni thread pool'da chaqiradi). Modul, baza yoki metod yo'q — MavjudEmas."""

    SINXRON = ("runs", "sync_runs", "recent_sync_runs", "list_sync_runs")
    HOLAT = ("state", "sync_state")
    NAVBAT = ("queue_list", "review_queue", "spec_review_queue", "pending_reviews", "list_review_queue")
    QAROR = ("review_decide", "decide_review", "set_review_status")
    TASDIQ = ("approve", "approve_review", "review_approve", "approve_spec")
    RAD = ("reject", "reject_review", "review_reject", "reject_spec")

    def __init__(self, db=None, *, factory=None, store=None, store_factory=None, sabab: str = "",
                 navbat_sabab: str = ""):
        self._db, self._factory = db, factory
        self._store, self._store_factory = store, store_factory
        self.sabab = sabab or ("" if (db is not None or factory) else "katalog bazasi mavjud emas")
        self.navbat_sabab = navbat_sabab

    @classmethod
    def avto(cls, dsn: str = "") -> "KatalogBaza":
        """sync_ox bilan bir xil tanlov: DATABASE_URL bo'lsa Postgres, bo'lmasa data/katalog.db (SQLite zaxira)."""
        env = dict(os.environ)
        if dsn:
            env["DATABASE_URL"] = dsn
        factory, sabab = None, ""
        try:
            oxdb = importlib.import_module("oxsync.db")
        except ImportError:
            sabab = "oxsync.db moduli mavjud emas"
        except Exception as e:  # noqa: BLE001
            sabab = f"oxsync.db import qilinmadi ({type(e).__name__})"
        else:
            open_db = getattr(oxdb, "open_db", None)
            sqlite_yol = getattr(oxdb, "default_sqlite_path", None)
            if not (env.get("DATABASE_URL") or "").strip() and callable(sqlite_yol) and not os.path.exists(
                    sqlite_yol(env)):
                sabab = "katalog bazasi hali yo'q (DATABASE_URL sozlanmagan, sync_ox hali ishlamagan)"
            elif callable(open_db):
                def factory():
                    return open_db(None, env)
            else:
                sabab = "oxsync.db da open_db yo'q"
        store_factory, navbat_sabab = None, ""
        try:
            sstore = importlib.import_module("specs.store")
        except ImportError:
            navbat_sabab = "specs moduli mavjud emas"
        except Exception as e:  # noqa: BLE001
            navbat_sabab = f"specs.store import qilinmadi ({type(e).__name__})"
        else:
            open_store = getattr(sstore, "open_store", None)
            if callable(open_store):
                def store_factory():
                    return open_store()
            else:
                navbat_sabab = "specs.store da open_store yo'q"
        return cls(factory=factory, store_factory=store_factory, sabab=sabab, navbat_sabab=navbat_sabab)

    @property
    def mavjud(self) -> bool:
        return any(x is not None for x in (self._db, self._factory, self._store, self._store_factory))

    @contextmanager
    def _ulan(self, qaysi: str):
        obj, factory = (self._db, self._factory) if qaysi == "db" else (self._store, self._store_factory)
        if obj is not None:
            yield obj
            return
        if factory is None:
            yield None
            return
        try:
            obj = factory()
        except Exception as e:  # noqa: BLE001 — xato matnida DSN bo'lishi mumkin: faqat turi
            nom = "katalog bazasi" if qaysi == "db" else "tarkib ombori"
            log.warning("%s ochilmadi: %s", nom, type(e).__name__)
            raise MavjudEmas(f"{nom}ga ulanmadi ({_xato_matni(e)})") from None
        try:
            yield obj
        finally:
            yopish = getattr(obj, "close", None)
            if callable(yopish):
                try:
                    yopish()
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _metod(obj, nomlar: tuple[str, ...]):
        if obj is None:
            return None
        for nom in nomlar:
            fn = getattr(obj, nom, None)
            if callable(fn):
                return fn
        return None

    @staticmethod
    def _chaqir(fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except MavjudEmas:
            raise
        except NotImplementedError:
            raise MavjudEmas(f"{getattr(fn, '__name__', '?')} amalga oshirilmagan") from None
        except Exception as e:  # noqa: BLE001
            log.warning("katalog bazasi xatosi: %s (%s)", type(e).__name__, getattr(fn, "__name__", "?"))
            raise MavjudEmas(f"katalog bazasi xatosi ({_xato_matni(e)})") from None

    def _yoq(self) -> str:
        return self.sabab or "katalog bazasi mavjud emas"

    def sinxronlar(self, limit: int = 50) -> list[dict]:
        with self._ulan("db") as db:
            if db is None:
                raise MavjudEmas(self._yoq())
            fn = self._metod(db, self.SINXRON)
            if fn is None:
                raise MavjudEmas("katalog bazasida sync_runs o'qish metodi yo'q")
            rows = self._chaqir(fn, **_mos_kw(fn, {"limit": int(limit)}))
        return [_dict(r) for r in (rows or [])][:limit]

    def holat(self) -> dict | None:
        """sync_state: last_ok, last_attempt, last_error, data_as_of, active_count ... (W3 state()); yo'q — None."""
        with self._ulan("db") as db:
            if db is None:
                raise MavjudEmas(self._yoq())
            fn = self._metod(db, self.HOLAT)
            if fn is None:
                return None
            st = self._chaqir(fn, **_mos_kw(fn, {}))
        return _dict(st) if st else None

    def oxirgi_ok(self, sinxronlar: list[dict] | None = None):
        st = self.holat()
        if st is not None:
            return st.get("last_ok")
        rows = sinxronlar if sinxronlar is not None else self.sinxronlar()
        ok = [r.get("finished_at") or r.get("started_at") for r in rows if r.get("ok")]
        ok = [x for x in ok if x]
        return max(ok, key=str) if ok else None

    def _navbat_bilan(self, ish):
        """ish(manba, fn_royxat) — navbati bor manbada: avval tarkib ombori (W5), keyin katalog bazasi."""
        with self._ulan("store") as ombor:
            fn = self._metod(ombor, self.NAVBAT)
            if fn is not None:
                return ish(ombor, fn)
        with self._ulan("db") as db:
            fn = self._metod(db, self.NAVBAT)
            if fn is not None:
                return ish(db, fn)
            if db is None and ombor is None:
                raise MavjudEmas(self.navbat_sabab or self._yoq())
        raise MavjudEmas("tasdiqlash navbati metodi yo'q" + (f" ({self.navbat_sabab})" if self.navbat_sabab else ""))

    @staticmethod
    def _element(r) -> dict:
        d = _dict(r)
        d["_id"] = next((d[k] for k in ("id", "review_id", "queue_id") if d.get(k) is not None), None)
        pid = d.get("product_id") or d.get("ox_id") or ""
        d["_pid"] = str(pid) if pid else ""
        d["_url"] = d.get("url") or d.get("candidate_url") or ""
        ext = _loads(d.get("extracted"), d.get("extracted"))
        d["extracted"] = ext
        maydonlar = []
        if isinstance(ext, dict) and isinstance(ext.get("fields"), dict):          # W5 shakli
            for nom, fv in ext["fields"].items():
                if isinstance(fv, dict):
                    qism = [f"uz: {fv['value_uz']}" if fv.get("value_uz") else "",
                            f"ru: {fv['value_ru']}" if fv.get("value_ru") else "",
                            f"asl ({fv.get('lang') or '?'}): {fv['value']}" if fv.get("value") else ""]
                    maydonlar.append((str(fv.get("label") or nom), "\n".join(q for q in qism if q) or "—"))
                else:
                    maydonlar.append((str(nom), qiymat_matni(fv)))
        elif isinstance(ext, dict):
            maydonlar = [(str(k), qiymat_matni(v)) for k, v in ext.items()]
        elif ext not in (None, ""):
            maydonlar = [("Ma'lumot", qiymat_matni(ext))]
        d["_maydonlar"] = maydonlar
        return d

    def navbat(self, holat: str = "pending", limit: int = 200) -> list[dict]:
        def ish(_manba, fn):
            return self._chaqir(fn, **_mos_kw(fn, {"status": holat, "holat": holat, "limit": int(limit)}))
        return [self._element(r) for r in (self._navbat_bilan(ish) or [])][:limit]

    def qaror(self, item_id: str, tasdiq: bool, kim: str, izoh: str = "", mahsulot: str = "") -> None:
        """Tasdiqlash yoki rad etish. item_id — sahifadagi id (matn); haqiqiy id (int yoki str) navbatdan olinadi.
        mahsulot — bog'lanmagan nomzod uchun "ox:<id>" (W5 approve(product_ids=...)). LookupError — navbatda yo'q.
        Tasdiqlangan faktni snapshot'ga chiqarish — W3/W5 ishi (QURILISH_REJASI §1)."""
        holat = "approved" if tasdiq else "rejected"
        yoq = "nomzod navbatda yo'q (allaqachon ko'rib chiqilgan bo'lishi mumkin)"

        def ish(manba, fn_royxat):
            rows = self._chaqir(fn_royxat, **_mos_kw(fn_royxat, {"status": "pending", "holat": "pending",
                                                                  "limit": 1000}))
            el = next((e for e in map(self._element, rows or []) if str(e["_id"]) == str(item_id)), None)
            if el is None:
                raise LookupError(yoq)
            kw = {"by": kim, "reviewer": kim, "kim": kim, "user": kim, "izoh": izoh, "note": izoh}
            if tasdiq and mahsulot:
                kw["product_ids"] = [mahsulot]
            fn = self._metod(manba, self.QAROR)
            if fn is not None:
                kw.update(status=holat, holat=holat, approved=tasdiq, tasdiq=tasdiq)
            else:
                fn = self._metod(manba, self.TASDIQ if tasdiq else self.RAD)
            if fn is None:
                raise MavjudEmas("tasdiqlash/rad etish metodi yo'q")
            return self._chaqir(fn, el["_id"], **_mos_kw(fn, kw, birinchisiz=True))

        if self._navbat_bilan(ish) is False:            # W5 reject(): pending bo'lmasa False
            raise LookupError(yoq)
        log.info("tarkib nomzodi %s: %s (%s)", item_id, holat, kim)
