"""
MCP server (faqat O'QISH): Biolife bazasini Claude'ga (Claude Code, Claude Desktop, claude.ai) ulaydi.
RB Academy rb/mcp.py andozasi, Biolife jadvallariga moslangan.

Transport: Streamable HTTP, holatsiz (stateless) JSON javoblar — POST /mcp yoki /mcp/<kalit>.
Avtorizatsiya: "Authorization: Bearer <kalit>" yoki manzil ichida /mcp/<kalit> (claude.ai connector oynasi sarlavha
so'ramaydi). Kalit: DATA_DIR/.mcp_kalit (dashboard'dagi "Claude" sahifasida ko'rinadi va almashtiriladi). Kalit fayli
bo'lmasa MCP yopiq (401). Baza `mode=ro` + `query_only` bilan ochiladi — yozadigan asbob yo'q. Javob hajmi cheklangan.
"""

import hmac
import json
import os
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta

from sunop import config

from .data import TASHKENT_TZ

PROTOKOLLAR = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_BELGI = 40_000                     # bitta javob (Claude kontekstini to'ldirmaslik uchun)
_URINISH: dict[str, list[float]] = {}


def kalit_fayl() -> str:
    return os.path.join(config.DATA_DIR, ".mcp_kalit")


def kalit(yangi: bool = False) -> str:
    f = kalit_fayl()
    if yangi or not os.path.exists(f):
        k = "blm_" + secrets.token_urlsafe(32)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        tmp = f + ".tmp"
        with open(tmp, "w", encoding="utf-8") as h:
            h.write(k)
        os.chmod(tmp, 0o600)
        os.replace(tmp, f)
        return k
    with open(f, encoding="utf-8") as h:
        return h.read().strip()


def kalit_bor() -> bool:
    return os.path.exists(kalit_fayl())


def togri(berilgan: str) -> bool:
    try:
        with open(kalit_fayl(), encoding="utf-8") as h:
            k = h.read().strip()
    except OSError:
        return False
    return bool(berilgan and k) and hmac.compare_digest(berilgan.strip().encode(), k.encode())


def cheklov(ip: str, max_: int = 120) -> bool:
    """Daqiqasiga max_ so'rov (IP bo'yicha). True — ruxsat."""
    now = time.time()
    t = [x for x in _URINISH.get(ip, []) if now - x < 60]
    if len(t) >= max_:
        _URINISH[ip] = t
        return False
    _URINISH[ip] = t + [now]
    if len(_URINISH) > 1000:
        _URINISH.clear()
    return True


# ── yordamchilar ──
def _db(path: str) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


def _jadval(c, nom: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (nom,)).fetchone() is not None


def _ustunlar(c, jadval: str) -> set:
    return {r[1] for r in c.execute(f"PRAGMA table_info({jadval})")}


def _sana(s, nom: str) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        raise ValueError(f"{nom}: sana YYYY-MM-DD ko'rinishida bo'lsin")


def _iso(d: date) -> str:
    return datetime.combine(d, datetime.min.time(), TASHKENT_TZ).isoformat(timespec="seconds")


def _n(a: dict, nom: str, std: int, mx: int) -> int:
    try:
        return max(1, min(int(a.get(nom, std)), mx))
    except (TypeError, ValueError):
        return std


def _q(a: dict) -> str:
    return str(a.get("q") or "").strip()[:100]


def _json(v, default):
    try:
        x = json.loads(v) if isinstance(v, str) else v
        return x if x is not None else default
    except ValueError:
        return default


def _davr(a: dict, kun: int = 6) -> tuple[date, date]:
    bugun = datetime.now(TASHKENT_TZ).date()
    gacha = _sana(a.get("gacha"), "gacha") or bugun
    dan = _sana(a.get("dan"), "dan") or (gacha - timedelta(days=kun))
    if dan > gacha or (gacha - dan).days > 92:
        raise ValueError("davr 93 kundan oshmasin va dan <= gacha bo'lsin")
    return dan, gacha


# ── asboblar ──
def t_statistika(db: str, a: dict):
    dan, gacha = _davr(a)
    t0, t1 = _iso(dan), _iso(gacha + timedelta(days=1))
    out = {"davr": {"dan": dan.isoformat(), "gacha": gacha.isoformat()}}
    with _db(db) as c:
        if _jadval(c, "calls"):
            out["qongiroqlar"] = dict(c.execute(
                "SELECT count(*) jami, sum(direction='in') kiruvchi, sum(direction='out') chiquvchi, "
                "sum(status='tugadi') tugadi, sum(status='jim') jim, sum(status='xato') xato, "
                "round(sum(duration_s)/60.0,1) daqiqa, round(avg(latency_p50_ms)) kechikish_p50_ms "
                "FROM calls WHERE started_at>=? AND started_at<?", (t0, t1)).fetchone())
        if _jadval(c, "buyurtmalar"):
            out["buyurtmalar"] = dict(c.execute(
                "SELECT count(*) soni, coalesce(sum(CASE WHEN holat!='bekor' THEN jami END),0) summa_som, "
                "sum(holat='yangi') yangi, sum(holat='tasdiqlandi') tasdiqlandi, sum(holat='yetkazildi') yetkazildi, "
                "sum(holat='bekor') bekor FROM buyurtmalar WHERE created_at>=? AND created_at<?", (t0, t1)).fetchone())
        if _jadval(c, "murojaatlar"):
            out["murojaatlar_turi_boyicha"] = {r[0]: r[1] for r in c.execute(
                "SELECT turi, count(*) FROM murojaatlar WHERE created_at>=? AND created_at<? GROUP BY turi", (t0, t1))}
            out["ochiq_murojaatlar"] = c.execute(
                "SELECT count(*) FROM murojaatlar WHERE holat IN ('yangi','jarayonda')").fetchone()[0]
        if _jadval(c, "dial_jobs"):
            out["chiquvchi_navbat_hozir"] = {r[0]: r[1] for r in c.execute(
                "SELECT status, count(*) FROM dial_jobs GROUP BY status")}
    return out


def t_buyurtmalar(db: str, a: dict):
    sql, arg = ("SELECT id, created_at, yonalish, holat, telefon, ism, manzil, mahsulotlar, jami, tolov, kompaniya, izoh "
                "FROM buyurtmalar WHERE 1=1"), []
    if a.get("holat"):
        sql += " AND holat=?"
        arg.append(str(a["holat"])[:20])
    if a.get("dan"):
        sql += " AND created_at>=?"
        arg.append(_iso(_sana(a["dan"], "dan")))
    if _q(a):
        sql += " AND (telefon LIKE ? OR ism LIKE ? OR manzil LIKE ? OR izoh LIKE ?)"
        arg += [f"%{_q(a)}%"] * 4
    sql += " ORDER BY id DESC LIMIT ?"
    arg.append(_n(a, "limit", 30, 100))
    with _db(db) as c:
        rows = [dict(r) for r in c.execute(sql, arg)] if _jadval(c, "buyurtmalar") else []
    for r in rows:
        r["mahsulotlar"] = _json(r.get("mahsulotlar"), [])
    return {"soni": len(rows), "buyurtmalar": rows}


def t_buyurtma(db: str, a: dict):
    with _db(db) as c:
        r = c.execute("SELECT * FROM buyurtmalar WHERE id=?", (int(a.get("id") or 0),)).fetchone()
    if not r:
        return {"topilmadi": True}
    d = dict(r)
    for k in ("mahsulotlar", "bonus"):
        d[k] = _json(d.get(k), [])
    return d


def t_qongiroqlar(db: str, a: dict):
    sql = ("SELECT id, direction yonalish, started_at, round(duration_s) davom_s, phone telefon, status holat, lang til, "
           "ended_by tugatdi, CASE WHEN json_valid(turns) THEN json_array_length(turns) ELSE 0 END turnlar "
           "FROM calls WHERE 1=1")
    arg: list = []
    if a.get("dan"):
        sql += " AND started_at>=?"
        arg.append(_iso(_sana(a["dan"], "dan")))
    if a.get("yonalish") in ("in", "out"):
        sql += " AND direction=?"
        arg.append(a["yonalish"])
    if a.get("holat"):
        sql += " AND status=?"
        arg.append(str(a["holat"])[:20])
    if _q(a):
        sql += " AND (phone LIKE ? OR turns LIKE ?)"
        arg += [f"%{_q(a)}%"] * 2
    sql += " ORDER BY started_at DESC LIMIT ?"
    arg.append(_n(a, "limit", 30, 100))
    with _db(db) as c:
        rows = [dict(r) for r in c.execute(sql, arg)] if _jadval(c, "calls") else []
    return {"soni": len(rows), "qongiroqlar": rows}


def t_qongiroq(db: str, a: dict):
    with _db(db) as c:
        r = c.execute("SELECT * FROM calls WHERE id=?", (str(a.get("id") or "")[:80],)).fetchone()
        if not r:
            return {"topilmadi": True}
        d = dict(r)
        blar = [dict(x) for x in c.execute("SELECT id, holat, jami, mahsulotlar FROM buyurtmalar WHERE call_id=?",
                                           (d["id"],))] if _jadval(c, "buyurtmalar") else []
        mlar = [dict(x) for x in c.execute("SELECT id, turi, holat, mazmun FROM murojaatlar WHERE call_id=?",
                                           (d["id"],))] if _jadval(c, "murojaatlar") else []
    suhbat = []
    for t in _json(d.get("turns"), []):
        if not isinstance(t, dict):
            continue
        if t.get("user_text"):
            suhbat.append({"kim": "mijoz", "vaqt": t.get("time", ""), "matn": t["user_text"]})
        if t.get("bot_text"):
            suhbat.append({"kim": "bot", "vaqt": t.get("time", ""), "matn": t["bot_text"]})
    out = {k: d.get(k) for k in ("id", "direction", "started_at", "ended_at", "duration_s", "phone", "persona", "status",
                                 "lang", "ended_by", "end_detail", "latency_p50_ms")}
    out["suhbat"] = suhbat
    out["mijoz_malumoti"] = _json(d.get("lead_data"), {})
    an = _json(d.get("analysis"), None)
    if isinstance(an, dict) and an.get("ai"):
        out["ai_xulosa"] = an["ai"]
    for x in blar:
        x["mahsulotlar"] = _json(x.get("mahsulotlar"), [])
    for x in mlar:
        x["mazmun"] = _json(x.get("mazmun"), {})
    out["buyurtmalar"], out["murojaatlar"] = blar, mlar
    return out


def t_murojaatlar(db: str, a: dict):
    sql, arg = "SELECT id, created_at, call_id, phone, turi, holat, mazmun, izoh FROM murojaatlar WHERE 1=1", []
    if a.get("turi"):
        sql += " AND turi=?"
        arg.append(str(a["turi"])[:20])
    if a.get("holat") == "ochiq":
        sql += " AND holat IN ('yangi','jarayonda')"
    elif a.get("holat"):
        sql += " AND holat=?"
        arg.append(str(a["holat"])[:20])
    sql += " ORDER BY id DESC LIMIT ?"
    arg.append(_n(a, "limit", 30, 100))
    with _db(db) as c:
        rows = [dict(r) for r in c.execute(sql, arg)] if _jadval(c, "murojaatlar") else []
    for r in rows:
        r["mazmun"] = _json(r.get("mazmun"), {})
    return {"soni": len(rows), "murojaatlar": rows}


def t_lidlar(db: str, a: dict):
    sql = "SELECT id, phone telefon, name ism, context, status holat, attempts urinish, next_at, last_result, created_at FROM dial_jobs WHERE 1=1"
    arg: list = []
    if a.get("holat"):
        sql += " AND status=?"
        arg.append(str(a["holat"])[:20])
    if _q(a):
        sql += " AND (phone LIKE ? OR name LIKE ? OR context LIKE ?)"
        arg += [f"%{_q(a)}%"] * 3
    sql += " ORDER BY created_at DESC LIMIT ?"
    arg.append(_n(a, "limit", 30, 100))
    with _db(db) as c:
        rows = [dict(r) for r in c.execute(sql, arg)] if _jadval(c, "dial_jobs") else []
    for r in rows:
        r["context"] = _json(r.get("context"), {})
    return {"soni": len(rows), "lidlar": rows}


def t_kompaniyalar(db: str, a: dict):
    with _db(db) as c:
        if not _jadval(c, "kompaniyalar"):
            return {"soni": 0, "kompaniyalar": [], "sohalar": {}}
        bor = _ustunlar(c, "kompaniyalar")
        sohalar = {r[0]: r[1] for r in c.execute("SELECT soha, count(*) FROM kompaniyalar GROUP BY soha ORDER BY 2 DESC")}
        cols = [x for x in ("id", "nomi", "soha", "tel1", "manzil", "holat", "qoshilgan") if x in bor]
        sql, arg = f"SELECT {', '.join(cols)} FROM kompaniyalar WHERE 1=1", []
        if a.get("soha"):
            sql += " AND soha=?"
            arg.append(str(a["soha"])[:60])
        if _q(a):
            sql += " AND (nomi LIKE ? OR manzil LIKE ?)"
            arg += [f"%{_q(a)}%"] * 2
        sql += " ORDER BY id DESC LIMIT ?"
        arg.append(_n(a, "limit", 30, 100))
        rows = [dict(r) for r in c.execute(sql, arg)]
    return {"soni": len(rows), "sohalar_boyicha_jami": sohalar, "kompaniyalar": rows}


def t_skript(db: str, a: dict):
    from sunop import prompts, skript
    from sunop import senariy as SN
    sk = skript.joriy()
    std = prompts.standart_bolimlar()
    saq = sk.get("senariylar") or {}
    return {"senariylar": [{"id": i, "nom": nom, "qongiroq": izoh, "ozgartirilgan": i in saq,
                            "senariy": SN.joriy(saq, i)} for i, nom, _, izoh in SN.SENARIYLAR],
            "bolimlar": [{"id": i, "nom": nom, "izoh": iz, "ozgartirilgan": i in sk["bolimlar"],
                          "matn": sk["bolimlar"].get(i) or std[i]} for i, nom, iz in skript.BOLIMLAR],
            "qoidalar": sk.get("qoidalar") or [], "oxirgi_ozgartirish": sk.get("_meta") or {}}


def t_mahsulotlar(db: str, a: dict):
    from sunop import business
    return {"mahsulotlar": business.mahsulotlar(), "bot_biladigan_faktlar": business.FACTS}


def _sx(props: dict, req=()):
    return {"type": "object", "properties": props, "required": list(req), "additionalProperties": False}


_DAN = {"type": "string", "description": "Sana YYYY-MM-DD (Toshkent vaqti)"}
_LIM = {"type": "integer", "description": "Nechta yozuv (standart 30, ko'pi bilan 100)"}
_Q = {"type": "string", "description": "Qidiruv: telefon, ism yoki matn bo'yicha"}
ASBOBLAR = [
    ("statistika", "Biolife AI operatori statistikasi davr uchun: qo'ng'iroqlar (kiruvchi/chiquvchi, daqiqa, kechikish), "
     "buyurtmalar soni va summasi holat bo'yicha, murojaatlar turi bo'yicha, chiquvchi navbat holati. Standart: oxirgi 7 kun.",
     _sx({"dan": _DAN, "gacha": _DAN}), t_statistika),
    ("buyurtmalar_royxati", "Bot qabul qilgan buyurtmalar (eng yangisi birinchi). holat: yangi, tasdiqlandi, yetkazildi, bekor.",
     _sx({"holat": {"type": "string", "enum": ["yangi", "tasdiqlandi", "yetkazildi", "bekor"]}, "dan": _DAN, "q": _Q,
          "limit": _LIM}), t_buyurtmalar),
    ("buyurtma", "Bitta buyurtmaning to'liq ma'lumoti (id — buyurtmalar_royxati'dan).",
     _sx({"id": {"type": "integer"}}, ["id"]), t_buyurtma),
    ("qongiroqlar_royxati", "Qo'ng'iroqlar ro'yxati (matnsiz). yonalish: in (kiruvchi) yoki out (chiquvchi); "
     "holat: tugadi, jim, xato, jarayonda.", _sx({"yonalish": {"type": "string", "enum": ["in", "out"]},
                                                  "holat": {"type": "string"}, "dan": _DAN, "q": _Q, "limit": _LIM}),
     t_qongiroqlar),
    ("qongiroqni_oqish", "Bitta qo'ng'iroqning TO'LIQ suhbat matni (mijoz va bot gaplari), AI xulosasi, shu qo'ng'iroqdagi "
     "buyurtma va murojaatlar. id — qongiroqlar_royxati'dan.", _sx({"id": {"type": "string"}}, ["id"]), t_qongiroq),
    ("murojaatlar", "Shikoyat, savol, qayta qo'ng'iroq, qaytarish va bosh operator so'rovlari. holat: ochiq (yangi+jarayonda), "
     "yangi, jarayonda, hal_qilindi, yopildi.", _sx({"turi": {"type": "string", "enum": ["shikoyat", "savol",
                                                     "qayta_qongiroq", "qaytarish", "operator"]},
                                                     "holat": {"type": "string"}, "limit": _LIM}), t_murojaatlar),
    ("lidlar", "Chiquvchi qo'ng'iroq navbati (lidlar): holat navbatda, qayta, terilmoqda, gaplashildi, javobsiz, xato.",
     _sx({"holat": {"type": "string"}, "q": _Q, "limit": _LIM}), t_lidlar),
    ("kompaniyalar", "Lid boti yig'gan kompaniyalar (ofislar) bazasi: soha bo'yicha jami va ro'yxat.",
     _sx({"soha": {"type": "string"}, "q": _Q, "limit": _LIM}), t_kompaniyalar),
    ("bot_skripti", "Botning hozirgi skripti: o'zbekcha senariylar (bosqich, operator gapi, mijoz javoblari), "
     "prompt bo'limlari (o'zgartirilgan yoki standart) va kompaniya qoidalari.",
     _sx({}), t_skript),
    ("mahsulotlar_va_narxlar", "Mahsulotlar, narxlar, eng kam miqdor, bonuslar va bot aytadigan faktlar.", _sx({}),
     t_mahsulotlar),
]
_TAVSIF = [{"name": n, "description": d, "inputSchema": s,
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}
           for n, d, s, _ in ASBOBLAR]
_FN = {n: f for n, _, _, f in ASBOBLAR}


def _jr(id_, natija=None, xato=None):
    d = {"jsonrpc": "2.0", "id": id_}
    if xato:
        d["error"] = xato
    else:
        d["result"] = natija
    return d


def chaqir(db: str, nom: str, args) -> dict:
    f = _FN.get(nom)
    if not f:
        return {"content": [{"type": "text", "text": f"noma'lum asbob: {nom}"}], "isError": True}
    try:
        matn = json.dumps(f(db, args if isinstance(args, dict) else {}), ensure_ascii=False, default=str, indent=1)
        if len(matn) > MAX_BELGI:
            matn = matn[:MAX_BELGI] + "\n… (javob qisqartirildi: limit yoki sanani toraytiring)"
        return {"content": [{"type": "text", "text": matn}]}
    except (ValueError, TypeError, KeyError) as e:
        return {"content": [{"type": "text", "text": f"so'rov noto'g'ri: {e}"}], "isError": True}
    except Exception as e:  # noqa: BLE001
        return {"content": [{"type": "text", "text": f"server xatosi: {type(e).__name__}"}], "isError": True}


def jarayon(db: str, m) -> dict | None:
    if not isinstance(m, dict) or m.get("jsonrpc") != "2.0":
        return _jr(None, xato={"code": -32600, "message": "noto'g'ri so'rov"})
    met, id_, p = m.get("method"), m.get("id"), m.get("params") or {}
    if id_ is None:                                   # xabarnoma (notifications/initialized) — javobsiz
        return None
    if met == "initialize":
        v = p.get("protocolVersion")
        return _jr(id_, {"protocolVersion": v if v in PROTOKOLLAR else PROTOKOLLAR[0],
                         "capabilities": {"tools": {"listChanged": False}},
                         "serverInfo": {"name": "biolife-ai-operator", "title": "Biolife AI operator", "version": "1.0"},
                         "instructions": "Biolife 24 (suv yetkazib berish) AI telefon operatori ma'lumotlari, faqat o'qish: "
                                         "qo'ng'iroqlar va suhbat matnlari, buyurtmalar, murojaatlar, lidlar, kompaniyalar, "
                                         "bot skripti va narxlar. Vaqtlar Toshkent vaqti bilan."})
    if met == "ping":
        return _jr(id_, {})
    if met == "tools/list":
        return _jr(id_, {"tools": _TAVSIF})
    if met == "tools/call":
        return _jr(id_, chaqir(db, str(p.get("name") or ""), p.get("arguments") or {}))
    return _jr(id_, xato={"code": -32601, "message": f"usul yo'q: {met}"})
