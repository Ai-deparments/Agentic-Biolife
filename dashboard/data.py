"""
Biolife dashboard ma'lumot qatlami: jurnal (calls), buyurtmalar, murojaatlar, chiquvchi navbat (dial_jobs), yozuv fayli.

- Hamma o'qish — faqat o'qish rejimidagi SQLite ulanishi (uri mode=ro): sxema yozmaydi, bot jarayoniga yozish
  qulfini olmaydi. Yozuvlar (buyurtma/murojaat holati, lid qo'shish) sunop.buyurtma / murojaat / jurnal orqali.
- Hamma SQL parametrli (?): foydalanuvchi matni hech qachon so'rov matniga qo'shilmaydi.
- Baza yoki jadval hali yo'q bo'lsa sahifa yiqilmaydi: bo'sh natija yoki "mavjud emas" (MavjudEmas).
- Hamma funksiya sinxron: FastAPI ularni thread pool'da chaqiradi (event loop bloklanmaydi).
"""

import csv
import importlib
import inspect
import io
import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("dashboard")

TASHKENT_TZ = timezone(timedelta(hours=5))

from sunop.buyurtma import HOLATLAR as BUYURTMA_HOLATLARI  # noqa: E402
from sunop.murojaat import TURLAR  # noqa: E402,F401  — bot bilan bir xil ro'yxat (murojaat.TURLAR)

HOLATLAR = ("yangi", "jarayonda", "hal_qilindi", "yopildi")
OCHIQ = ("yangi", "jarayonda")
# Ruxsat etilgan o'tishlar: oldinga (bosqich tashlab ham — masalan spam darhol yopiladi) va qayta ochish
OTISHLAR = {"yangi": ("jarayonda", "hal_qilindi", "yopildi"), "jarayonda": ("hal_qilindi", "yopildi"),
            "hal_qilindi": ("yopildi", "jarayonda"), "yopildi": ("jarayonda",)}
QONGIROQ_HOLATLARI = ("tugadi", "jim", "xato", "jarayonda")
TILLAR = ("uz", "ru", "en")
MAX_IZOH = 2000
LID_HOLATLARI = ("navbatda", "qayta", "terilmoqda", "gaplashildi", "javobsiz", "xato")
YOZUV_ID_RE = re.compile(r"[0-9a-fA-F-]{1,64}")


class MavjudEmas(Exception):
    """Baza yoki jadval yo'q (yoki o'qilmadi): sahifa xato bermaydi, "mavjud emas" ko'rsatadi."""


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
    "matn": "Matn", "sabab": "Sabab", "ism": "Ism", "mahsulot": "Mahsulot", "vaqt": "Vaqt (qulay vaqt)",
    "qachon": "Qachon", "manzil": "Manzil", "kuryer": "Kuryer", "buyurtma": "Buyurtma",
    "mijoz_istagi": "Mijoz istagi", "telefon": "Boshqa raqam", "jonli_ulandi": "Jonli ulandimi",
    "oxirgi_gaplar": "Oxirgi gaplar", "telegram_yuborildi": "Guruhga yuborildi",
    "telegram_xato": "Guruhga yuborilmadi (xato)", "izoh": "Izoh", "savol": "Savol", "javob": "Javob",
    "qisqartirildi": "Qisqartirilgan",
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


# ── Buyurtmalar (sunop/buyurtma.py jadvali; o'qish — faqat ro, holat yozuvi — buyurtma.holat_ozgartir) ──
def _buyurtma_qator(r) -> dict:
    d = dict(r)
    for k in ("mahsulotlar", "bonus"):
        v = _loads(d.get(k), [])
        d[k] = [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    d["ish_vaqtida"] = bool(d.get("ish_vaqtida"))
    t = str(d.get("telegram") or "")
    d["tg_holat"] = "ok" if t.startswith("yuborildi") else ("xato" if t.startswith("xato") else "")
    d["kutadi"] = (not d["ish_vaqtida"]) and d.get("holat") == "yangi"      # ish vaqtidan tashqari, hali tasdiqlanmagan
    return d


class Buyurtmalar:
    def __init__(self, path: str):
        self.path = path

    @staticmethod
    def _shart(*, holat: str = "", tel: str = "", dan: date | None = None, gacha: date | None = None,
               call_id: str = "") -> tuple[str, list]:
        w, p = ["1=1"], []
        if holat:
            w.append("holat = ?")
            p.append(holat)
        if tel:
            w.append("(telefon LIKE ? OR phone LIKE ?)")
            p += [_tel_naqsh(tel)] * 2
        if dan:
            w.append("created_at >= ?")
            p.append(dan.isoformat())
        if gacha:
            w.append("created_at < ?")
            p.append((gacha + timedelta(days=1)).isoformat())
        if call_id:
            w.append("call_id = ?")
            p.append(call_id)
        return " AND ".join(w), p

    def royxat(self, *, holat: str = "", tel: str = "", dan: date | None = None, gacha: date | None = None,
               call_id: str = "", limit: int = 50, offset: int = 0) -> tuple[list[dict], int, int]:
        """(qatorlar, jami soni, filtrdagi jami summa). Yangilari birinchi."""
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "buyurtmalar"):
                return [], 0, 0
            where, p = self._shart(holat=holat, tel=tel, dan=dan, gacha=gacha, call_id=call_id)
            n, summa = con.execute(f"SELECT COUNT(*), COALESCE(SUM(jami), 0) FROM buyurtmalar WHERE {where}", p
                                   ).fetchone()
            rows = con.execute(f"SELECT * FROM buyurtmalar WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                               (*p, int(limit), int(offset))).fetchall()
        return [_buyurtma_qator(r) for r in rows], n, summa

    def ol(self, bid: int) -> dict | None:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "buyurtmalar"):
                return None
            r = con.execute("SELECT * FROM buyurtmalar WHERE id = ?", (int(bid),)).fetchone()
            y = None
            if r and _jadval_bor(con, "b24_yuborish"):        # BioLife24 paneliga yozilishi (sunop/b24.py)
                y = con.execute("SELECT holat, raqam, xato, updated_at FROM b24_yuborish WHERE buyurtma_id = ?",
                                (int(bid),)).fetchone()
        if not r:
            return None
        d = _buyurtma_qator(r)
        d["b24"] = dict(y) if y else None
        return d

    def sanoq(self) -> dict[str, int]:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "buyurtmalar"):
                return {}
            return {r["holat"]: r["n"] for r in con.execute(
                "SELECT holat, COUNT(*) AS n FROM buyurtmalar GROUP BY holat")}

    def bugun(self, since_iso: str) -> dict:
        """Bosh sahifa: shu vaqtdan beri buyurtmalar soni va summasi (bekor qilinganlarsiz) + kutayotganlar."""
        bosh = {"soni": 0, "summa": 0, "bekor": 0, "kutadi": 0}
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "buyurtmalar"):
                return bosh
            for r in con.execute("SELECT holat, COUNT(*) AS n, COALESCE(SUM(jami), 0) AS s FROM buyurtmalar "
                                 "WHERE created_at >= ? GROUP BY holat", (since_iso,)):
                if r["holat"] == "bekor":
                    bosh["bekor"] = r["n"]
                else:
                    bosh["soni"] += r["n"]
                    bosh["summa"] += r["s"]
            bosh["kutadi"] = con.execute("SELECT COUNT(*) FROM buyurtmalar WHERE ish_vaqtida = 0 AND holat = 'yangi'"
                                         ).fetchone()[0]
        return bosh

    def csv(self, *, holat: str = "", tel: str = "", dan: date | None = None, gacha: date | None = None,
            ajratgich: str = ";") -> str:
        """Excel uchun: UTF-8 BOM, standart ';'. Formula in'ektsiyasidan himoya (_csv_xavfsiz)."""
        rows, _, _ = self.royxat(holat=holat, tel=tel, dan=dan, gacha=gacha, limit=20_000)
        buf = io.StringIO()
        buf.write("﻿")
        w = csv.writer(buf, delimiter=ajratgich, lineterminator="\r\n")
        w.writerow(["id", "sana", "holat", "yonalish", "telefon", "qongiroq_raqami", "ism", "kompaniya", "manzil",
                    "moljal", "qavat", "mahsulotlar", "bonus", "jami", "tolov", "qulay_vaqt", "izoh",
                    "ish_vaqtida", "telegram", "xodim_izoh", "qongiroq_id"])
        for r in rows:
            mahsulot = "; ".join(f"{x.get('nom', '')} x {x.get('soni', '')} {x.get('birlik', '')}".strip()
                                 for x in r["mahsulotlar"])
            bonus = "; ".join(f"{x.get('nom', '')} x {x.get('soni', '')} {x.get('birlik', '')}".strip()
                              for x in r["bonus"])
            w.writerow([_csv_xavfsiz(x) for x in (
                r.get("id"), r.get("created_at"), r.get("holat"), "chiquvchi" if r.get("yonalish") == "out" else
                "kiruvchi", r.get("telefon"), r.get("phone"), r.get("ism"), r.get("kompaniya"), r.get("manzil"),
                r.get("moljal"), r.get("qavat"), mahsulot, bonus, r.get("jami"), r.get("tolov"), r.get("vaqt"),
                r.get("izoh"), "ha" if r.get("ish_vaqtida") else "yo'q", r.get("telegram"), r.get("xodim_izoh"),
                r.get("call_id"))])
        return buf.getvalue()


# ── Lidlar: chiquvchi qo'ng'iroq navbati (jurnal.dial_jobs) ──
class Lidlar:
    def __init__(self, path: str):
        self.path = path

    def royxat(self, *, holat: str = "", limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "dial_jobs"):
                return [], 0
            where, p = ("status = ?", [holat]) if holat else ("1=1", [])
            jami = con.execute(f"SELECT COUNT(*) FROM dial_jobs WHERE {where}", p).fetchone()[0]
            rows = con.execute(f"SELECT * FROM dial_jobs WHERE {where} ORDER BY created_at DESC, rowid DESC "
                               f"LIMIT ? OFFSET ?", (*p, int(limit), int(offset))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            c = _loads(d.get("context"), {})
            d["context"] = c if isinstance(c, dict) else {}
            out.append(d)
        return out, jami

    def sanoq(self) -> dict[str, int]:
        with _ro(self.path) as con:
            if con is None or not _jadval_bor(con, "dial_jobs"):
                return {}
            return {r["status"]: r["n"] for r in con.execute(
                "SELECT status, COUNT(*) AS n FROM dial_jobs GROUP BY status")}


# ── Qo'ng'iroq yozuvi (Asterisk MixMonitor: {YOZUV_DIR}/{call_id}.wav) ──
def yozuv_yol(papka: str | None, call_id: str) -> Path | None:
    """Yozuv fayli yo'li yoki None. id qat'iy tekshiriladi ([0-9a-fA-F-], 64 gacha) va yakuniy yo'l (symlink
    ham) papka ichida qolishi shart."""
    if not papka or not isinstance(call_id, str) or not YOZUV_ID_RE.fullmatch(call_id):
        return None
    try:
        baza = Path(papka).resolve()
        yol = (baza / f"{call_id}.wav").resolve()
        if yol.parent != baza or not yol.is_file():
            return None
    except (OSError, ValueError):
        return None
    return yol
