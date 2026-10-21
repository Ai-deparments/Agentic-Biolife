"""
Bot snapshot'i (data/katalog.json): QURILISH_REJASI.md §1 formati AYNAN. Bot faqat shu faylni o'qiydi.

  snap = build_snapshot(db, source="ox_api")   # bazadan: faol mahsulotlar + qoldiq + sinonimlar + TASDIQLANGAN faktlar
  errors = validate_snapshot(snap)              # [] — format to'g'ri
  write_snapshot(path, snap)                    # tekshiradi, .tmp ga yozadi, fsync, os.replace (atomar)
  refresh(db, path)                             # specs/dashboard fakt tasdiqlaganda (yoki sync_ox.py --snapshot-only)

Qoidalar: faqat active mahsulotlar (active: true); manfiy qoldiq 0 ga tushiriladi (bot "-3 ta bor" demasin);
stock kalitlari = locations[].code; specs — faqat approved va eskirmagan, har maydon uchun bitta (qo'lda yozilgani
ustun, keyin eng yangi versiya). Xato bo'lsa eski fayl joyida qoladi (bot eski katalog bilan ishlayveradi).
"""

import json
import os
import time
from datetime import datetime, timedelta, timezone

from . import JOB
from .models import SOLD_BY, tidy

VERSION = 1
SOURCES = ("ox_api", "ox_excel", "fixture")
TASHKENT = timezone(timedelta(hours=5))
TOP_KEYS = ("version", "generated_at", "source", "locations", "products")
LOCATION_KEYS = ("code", "name_uz", "name_ru", "address_uz", "address_ru", "hours")
PRODUCT_KEYS = ("id", "sku", "barcode", "name", "name_uz", "name_ru", "category", "brand", "manufacturer", "color",
                "size_text", "unit", "sold_by", "price", "price_wholesale", "currency", "active", "stock", "aliases",
                "specs")
SPEC_KEYS = ("field", "value_uz", "value_ru", "source", "url", "fetched_at")


class SnapshotError(Exception):
    """Snapshot yozilmadi (format xato yoki disk); eski fayl saqlandi."""


def _iso(dt) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    return dt.astimezone(TASHKENT).isoformat(timespec="seconds")


def _pick_specs(rows: list[dict]) -> dict[str, list[dict]]:
    """(ox_id, field) bo'yicha bitta fakt: manual > site, keyin katta version, keyin oxirgi id."""
    best: dict[tuple, dict] = {}
    for s in rows:
        k = (s["ox_id"], s["field"])
        rank = (1 if s.get("source") == "manual" else 0, int(s.get("version") or 0), int(s.get("id") or 0))
        if k not in best or rank > best[k][0]:
            best[k] = (rank, s)
    out: dict[str, list[dict]] = {}
    for (oid, _), (_, s) in sorted(best.items()):
        if not (s.get("value_uz") or s.get("value_ru")):
            continue
        out.setdefault(oid, []).append({"field": s["field"], "value_uz": s.get("value_uz"),
                                        "value_ru": s.get("value_ru"), "source": s.get("source"),
                                        "url": s.get("url"), "fetched_at": _iso(s.get("fetched_at"))})
    return out


def build_snapshot(db, *, source: str, now: datetime | None = None) -> dict:
    """Bazadan §1 formatidagi dict. source: ox_api | ox_excel | fixture."""
    cat = db.read_catalog()
    codes = {loc["code"] for loc in cat["locations"]}
    stock: dict[str, dict] = {}
    for oid, code, qty in cat["stock"]:
        if code not in codes or qty is None:
            continue
        stock.setdefault(oid, {})[code] = max(0, tidy(qty))
    aliases: dict[str, list[str]] = {}
    for oid, alias in cat["aliases"]:
        a = (alias or "").strip()
        if a and a not in aliases.setdefault(oid, []):
            aliases[oid].append(a)
    specs = _pick_specs(cat["specs"])
    products = []
    for p in cat["products"]:
        oid = p["ox_id"]
        products.append({
            "id": f"ox:{oid}",
            "sku": p["sku"], "barcode": p["barcode"],
            "name": p["name_raw"],
            "name_uz": p["name_uz"], "name_ru": p["name_ru"],
            "category": p["category"], "brand": p["brand"], "manufacturer": p["manufacturer"],
            "color": p["color"], "size_text": p["size_text"],
            "unit": p["unit"],
            "sold_by": p["sold_by"] if p["sold_by"] in SOLD_BY else "unknown",
            "price": p["price"], "price_wholesale": p["price_wholesale"], "currency": p["currency"] or "UZS",
            "active": True,
            "stock": dict(sorted(stock.get(oid, {}).items())),
            "aliases": aliases.get(oid, []),
            "specs": specs.get(oid, []),
        })
    locations = [{k: loc.get(k) for k in LOCATION_KEYS} for loc in cat["locations"]]
    return {
        "version": VERSION,
        "generated_at": _iso(now or datetime.now(timezone.utc)),
        "source": source,
        "locations": locations,
        "products": products,
    }


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_snapshot(snap) -> list[str]:
    """§1 formatiga moslik. Qaytaradi: xatolar ro'yxati (bo'sh — to'g'ri). Birinchi 20 tasi."""
    errs: list[str] = []
    if not isinstance(snap, dict):
        return ["snapshot obyekt emas"]
    if set(snap.keys()) != set(TOP_KEYS):
        errs.append(f"yuqori kalitlar {sorted(snap.keys())}, kutilgan {list(TOP_KEYS)}")
    if snap.get("version") != VERSION:
        errs.append(f"version {snap.get('version')!r} != {VERSION}")
    if snap.get("source") not in SOURCES:
        errs.append(f"source {snap.get('source')!r} {SOURCES} dan emas")
    ga = snap.get("generated_at")
    try:
        if not isinstance(ga, str) or datetime.fromisoformat(ga).tzinfo is None:
            errs.append("generated_at vaqt mintaqasi bilan ISO bo'lishi kerak")
    except ValueError:
        errs.append(f"generated_at ISO emas: {ga!r}")
    locs = snap.get("locations")
    codes: set = set()
    if not isinstance(locs, list) or not locs:
        errs.append("locations bo'sh yoki ro'yxat emas")
        locs = []
    for loc in locs:
        if not isinstance(loc, dict) or set(loc.keys()) != set(LOCATION_KEYS):
            errs.append(f"location kalitlari noto'g'ri: {loc!r}"[:200])
            continue
        if not loc["code"] or loc["code"] in codes:
            errs.append(f"location code bo'sh yoki takror: {loc['code']!r}")
        codes.add(loc["code"])
    prods = snap.get("products")
    if not isinstance(prods, list) or not prods:
        errs.append("products bo'sh yoki ro'yxat emas (bo'sh katalog yozilmaydi)")
        prods = []
    ids: set = set()
    for p in prods:
        if len(errs) >= 20:
            break
        if not isinstance(p, dict) or set(p.keys()) != set(PRODUCT_KEYS):
            errs.append(f"mahsulot kalitlari noto'g'ri: {sorted(p.keys()) if isinstance(p, dict) else p!r}"[:200])
            continue
        pid = p["id"]
        if not isinstance(pid, str) or not pid.startswith("ox:") or pid in ids:
            errs.append(f"id noto'g'ri yoki takror: {pid!r}")
        ids.add(pid)
        if not isinstance(p["name"], str) or not p["name"].strip():
            errs.append(f"{pid}: name bo'sh")
        for f in ("price", "price_wholesale"):
            if p[f] is not None and (not _is_num(p[f]) or p[f] < 0):
                errs.append(f"{pid}: {f} son emas yoki manfiy: {p[f]!r}")
        if not isinstance(p["currency"], str) or not p["currency"]:
            errs.append(f"{pid}: currency bo'sh")
        if p["active"] is not True:
            errs.append(f"{pid}: active true emas (faqat faol mahsulotlar yoziladi)")
        if p["sold_by"] not in SOLD_BY:
            errs.append(f"{pid}: sold_by {p['sold_by']!r}")
        if p["unit"] is not None and not isinstance(p["unit"], str):
            errs.append(f"{pid}: unit matn emas")
        st = p["stock"]
        if not isinstance(st, dict):
            errs.append(f"{pid}: stock obyekt emas")
        else:
            for k, v in st.items():
                if k not in codes:
                    errs.append(f"{pid}: stock kaliti {k!r} locations da yo'q")
                if not _is_num(v) or v < 0:
                    errs.append(f"{pid}: stock[{k}] son emas yoki manfiy")
        if not isinstance(p["aliases"], list) or not all(isinstance(a, str) for a in p["aliases"]):
            errs.append(f"{pid}: aliases matnlar ro'yxati emas")
        if not isinstance(p["specs"], list):
            errs.append(f"{pid}: specs ro'yxat emas")
        else:
            for s in p["specs"]:
                if not isinstance(s, dict) or set(s.keys()) != set(SPEC_KEYS):
                    errs.append(f"{pid}: spec kalitlari noto'g'ri")
                elif s["source"] not in ("site", "manual"):
                    errs.append(f"{pid}: spec source {s['source']!r}")
    return errs[:20]


def write_snapshot(path: str, snap: dict) -> int:
    """Atomar yozish. Qaytaradi: bayt. Xato — SnapshotError, eski fayl tegilmaydi, .tmp qolmaydi."""
    errs = validate_snapshot(snap)
    if errs:
        raise SnapshotError("snapshot formati noto'g'ri: " + "; ".join(errs[:5]))
    try:
        data = json.dumps(snap, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as e:
        raise SnapshotError(f"snapshot JSON'ga aylanmadi: {e}") from None
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(3):                 # Windows: o'quvchi faylni ochib turgan bo'lsa bir oz kutamiz
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.2)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise SnapshotError(f"snapshot yozilmadi: {type(e).__name__}: {e.strerror or e}") from None
    try:
        os.chmod(path, 0o640)
    except OSError:
        pass
    return len(data)


def read_snapshot(path: str) -> dict | None:
    """Joriy faylni o'qish (sinov va CLI uchun). Yo'q yoki buzilgan — None."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def refresh(db, path: str, *, source: str | None = None, job: str = JOB) -> dict:
    """Bazadan qayta qurib yozadi (specs tasdiqlanganda). source berilmasa oxirgi muvaffaqiyatli sinxronniki."""
    if source is None:
        st = db.state(job) or {}
        source = st.get("last_source") or "ox_api"
    snap = build_snapshot(db, source=source)
    write_snapshot(path, snap)
    return snap
