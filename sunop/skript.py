"""
Bot skripti — dashboard'dan tahrir qilinadi (RB Academy "Skript" sahifasi andozasi, Biolife telefon promptiga moslangan).

Promptning SOTUV qismlari (kiruvchi/chiquvchi qo'ng'iroq tartibi, sotuv, mijoz so'zlari, buyurtma, e'tirozlar, shikoyat)
bo'limlarga bo'lingan. Bo'lim faylda bo'lmasa — koddagi standart matn (sunop/prompts.py) ishlaydi; demak kod yangilansa,
o'zgartirilmagan bo'limlar ham yangilanadi. Ovoz, halollik, FACTS va eshitish qoidalari tahrirga ochilmaydi (himoya).
Qo'shimcha "qoidalar": "shart" (albatta qiladi) va "taqiq" (hech qachon qilmaydi) — promptga alohida blok bo'lib qo'shiladi.
"senariylar" (12-08): o'zbekcha bosqichli senariylar (senariy.py) — faqat tahrir qilingani saqlanadi va promptga tushadi.

Saqlash: DATA_DIR/skript.json (atomik yozuv), har saqlash DATA_DIR/skript_tarix/ ga nusxa (kim, qachon) — qaytarish mumkin.
Bot har qo'ng'iroq boshida build_prompt() orqali o'qiydi (mtime keshi): saqlangach keyingi qo'ng'iroqdan kuchga kiradi.
Bu modul prompts.py ni import qilmaydi (aylanma import yo'q): standart matnlarni prompts.standart_bolimlar() beradi.
"""

import json
import os
import re
import time
from datetime import datetime

from . import config
from . import senariy as SN

# (id, sarlavha, tushuntirish) — tartib promptdagi tartib bilan bir xil
BOLIMLAR = (
    ("kiruvchi", "Kiruvchi qo'ng'iroq",
     "Mijoz o'zi qo'ng'iroq qilganda bot nimadan boshlaydi va qanday yo'naltiradi."),
    ("chiquvchi", "Chiquvchi qo'ng'iroq (A lid, B qaytgan mijoz, C kompaniya)",
     "Bot o'zi qo'ng'iroq qilganda: saytdan lid, avval buyurtma bergan mijoz va kompaniyalarga (ofislar) skript bosqichlari."),
    ("sotuv", "Sotuv qoidalari",
     "Har javob buyurtmaga olib boradigan savol bilan tugashi, tanlov berish, bonus taklifi, ruxsat etilgan dalillar."),
    ("holatlar", "Mijoz so'zlari nimani anglatadi",
     "\"Ha\", \"bandman\", \"kerak emas\", \"qo'ng'iroq qilmang\" kabi gaplarga botning javobi."),
    ("buyurtma", "Buyurtma qabul qilish",
     "Mahsulot va son → manzil → telefon → to'lov → o'qib berib tasdiqlatish tartibi, idish savoli."),
    ("etirozlar", "E'tirozlar",
     "\"Qimmat\", \"o'ylab ko'raman\", \"sifatiga ishonmayman\", \"yetkazib beruvchimiz bor\" va boshqalarga javob."),
    ("shikoyat", "Shikoyat, qaytarish va bosh operator",
     "Shikoyat, mahsulotni qaytarish, odam (bosh operator) so'ralganda va qayta qo'ng'iroq."),
)
IDLAR = tuple(b[0] for b in BOLIMLAR)
LIM_BOLIM = 12_000                  # bitta bo'lim matni (belgi)
LIM_QOIDA = 30
LIM_QOIDA_MATN = 400
TARIX_MAX = 200
_BOSHQARUV = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_KESH: dict = {"mtime": None, "d": None}


def yol() -> str:
    return os.path.join(config.DATA_DIR, "skript.json")


def tarix_papka() -> str:
    return os.path.join(config.DATA_DIR, "skript_tarix")


def bosh() -> dict:
    return {"bolimlar": {}, "qoidalar": [], "senariylar": {}}


def _uzun(s, n: int) -> str:
    """Ko'p qatorli matn: qatorlar saqlanadi, boshqaruv belgilari va qator oxiridagi bo'shliqlar olib tashlanadi."""
    t = _BOSHQARUV.sub("", str(s or "").replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(x.rstrip() for x in t.split("\n")).strip()[:n]


def _qisqa(s, n: int) -> str:
    return re.sub(r"\s+", " ", _BOSHQARUV.sub(" ", str(s or ""))).strip()[:n]


def tekshir(d, standart: dict | None = None) -> tuple[dict, list[str]]:
    """Kirgan ma'lumotni tozalaydi. Standartga teng yoki bo'sh bo'lim saqlanmaydi (standart ishlaydi)."""
    xato: list[str] = []
    if not isinstance(d, dict):
        return bosh(), ["ma'lumot noto'g'ri"]
    senariylar, sx = SN.tekshir_hammasi(d.get("senariylar") or {})
    xato += sx
    standart = standart or {}
    bolimlar = {}
    for k, v in (d.get("bolimlar") or {}).items():
        if k not in IDLAR:
            continue
        xom = str(v or "")
        if len(xom) > LIM_BOLIM + 500:
            nom = dict((b[0], b[1]) for b in BOLIMLAR)[k]
            xato.append(f"«{nom}»: matn juda uzun ({len(xom)} belgi, ko'pi bilan {LIM_BOLIM})")
            continue
        t = _uzun(xom, LIM_BOLIM)
        if not t or t == _uzun(standart.get(k, ""), LIM_BOLIM):
            continue
        bolimlar[k] = t
    qoidalar = []
    for q in (d.get("qoidalar") or [])[:LIM_QOIDA]:
        if not isinstance(q, dict):
            continue
        matn = _qisqa(q.get("matn"), LIM_QOIDA_MATN)
        if not matn:
            continue
        qoidalar.append({"tur": q.get("tur") if q.get("tur") in ("shart", "taqiq") else "shart", "matn": matn})
    if len(d.get("qoidalar") or []) > LIM_QOIDA:
        xato.append(f"Qoidalar soni {LIM_QOIDA} tadan oshmasin")
    return {"bolimlar": bolimlar, "qoidalar": qoidalar, "senariylar": senariylar}, xato


def joriy() -> dict:
    """Saqlangan skript (fayl yo'q yoki buzuq — bo'sh: bot standart skript bilan ishlaydi). mtime bo'yicha keshlanadi."""
    try:
        st = os.stat(yol())
        mt = (yol(), st.st_mtime_ns, st.st_size)
    except OSError:
        return bosh()
    if _KESH["mtime"] == mt and _KESH["d"] is not None:
        return _KESH["d"]
    try:
        with open(yol(), encoding="utf-8") as f:
            raw = json.load(f)
        d, _ = tekshir(raw)
        d["_meta"] = raw.get("_meta") if isinstance(raw.get("_meta"), dict) else {}
    except (OSError, ValueError):
        d = bosh()
    _KESH.update(mtime=mt, d=d)
    return d


def _yoz(path: str, matn: str) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(matn)
    os.replace(tmp, path)                       # yarim yozilgan fayl hech qachon o'qilmaydi


def saqla(d: dict, kim: str = "", standart: dict | None = None) -> tuple[bool, list[str]]:
    toza, xato = tekshir(d, standart)
    if xato:
        return False, xato
    toza["_meta"] = {"vaqt": datetime.now(config_tz()).strftime("%Y-%m-%d %H:%M:%S"), "kim": _qisqa(kim, 80)}
    matn = json.dumps(toza, ensure_ascii=False, indent=1)
    os.makedirs(config.DATA_DIR, exist_ok=True)
    _yoz(yol(), matn)
    os.makedirs(tarix_papka(), exist_ok=True)
    nom = f"{datetime.now(config_tz()):%Y%m%d-%H%M%S}-{int(time.time() * 1000) % 1000:03d}.json"
    _yoz(os.path.join(tarix_papka(), nom), matn)
    eski = sorted(x for x in os.listdir(tarix_papka()) if x.endswith(".json"))[:-TARIX_MAX]
    for x in eski:
        try:
            os.remove(os.path.join(tarix_papka(), x))
        except OSError:
            pass
    _KESH.update(mtime=None, d=None)
    return True, []


def tarix(n: int = 50) -> list[dict]:
    try:
        nomlar = sorted((x for x in os.listdir(tarix_papka()) if x.endswith(".json")), reverse=True)[:n]
    except OSError:
        return []
    out = []
    for nom in nomlar:
        try:
            with open(os.path.join(tarix_papka(), nom), encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        m = d.get("_meta") or {}
        out.append({"nom": nom, "vaqt": m.get("vaqt", ""), "kim": m.get("kim", ""),
                    "bolimlar": sorted((d.get("bolimlar") or {}).keys()), "qoida": len(d.get("qoidalar") or []),
                    "senariylar": [x for x in SN.IDLAR if x in (d.get("senariylar") or {})]})
    return out


def tarixdan(nom: str) -> dict | None:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]{3}\.json", nom or ""):
        return None
    try:
        with open(os.path.join(tarix_papka(), nom), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def qoidalar_matn(qoidalar) -> str:
    """Promptga qo'shiladigan blok (qoida bo'lmasa — bo'sh)."""
    sh = [q["matn"] for q in qoidalar or [] if q.get("tur") == "shart" and q.get("matn")]
    tq = [q["matn"] for q in qoidalar or [] if q.get("tur") == "taqiq" and q.get("matn")]
    if not (sh or tq):
        return ""
    q = ["COMPANY RULES (set by the owner in the dashboard; they apply on top of everything above, but never break "
         "HONESTY, FACTS ONLY or PROMISES):"]
    q += [f"- MUST: {x}" for x in sh]
    q += [f"- NEVER: {x}" for x in tq]
    return "\n".join(q)


def config_tz():
    from .business import TASHKENT_TZ
    return TASHKENT_TZ


# ── AI taklifi (senariy qoralamasi): egasi "Qabul qilish"ni bosmaguncha botga ta'sir qilmaydi ──
def taklif_yol() -> str:
    return os.path.join(config.DATA_DIR, "skript_taklif.json")


def _takliflar() -> dict:
    try:
        with open(taklif_yol(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def taklif_ol(sid: str) -> dict | None:
    t = _takliflar().get(sid)
    if not isinstance(t, dict):
        return None
    s, xato = SN.tozala(t.get("senariy"))
    if xato:
        return None
    return {"senariy": s, "izoh": _qisqa(t.get("izoh"), 800), "vaqt": _qisqa(t.get("vaqt"), 40),
            "kim": _qisqa(t.get("kim"), 80)}


def taklif_saqla(sid: str, s: dict, izoh: str = "", kim: str = "") -> None:
    d = _takliflar()
    d[sid] = {"senariy": s, "izoh": izoh, "kim": kim,
              "vaqt": datetime.now(config_tz()).strftime("%Y-%m-%d %H:%M")}
    os.makedirs(config.DATA_DIR, exist_ok=True)
    _yoz(taklif_yol(), json.dumps(d, ensure_ascii=False, indent=1))


def taklif_ochir(sid: str) -> None:
    d = _takliflar()
    if d.pop(sid, None) is not None:
        _yoz(taklif_yol(), json.dumps(d, ensure_ascii=False, indent=1))
