"""
Qo'lda kiritilgan tarkib (CSV): sayti yo'q, qo'lda yasalgan va brendsiz mollar (ketmon, belkurak, oddiy asboblar).

  import_csv(path, store, matcher, by="egasi", dry_run=False) -> ManualReport

Ustunlar (sarlavha qatori shart; vergul, nuqtali vergul yoki TAB; UTF-8, Excel'ning BOM'i ham, yoki cp1251):
  ox_id | sku     — mahsulot: "ox:123", "123", artikul (sku) yoki shtrix-kod (bittasi kifoya)
  field           — tarkib, material, ishlab_chiqaruvchi, mamlakat, standart, qollanilishi, kafolat, ogirlik, olcham
                    (saytdagi kabi nomlar ham bo'ladi: "Tarkibi", "Материал" ...)
  value_uz, value_ru — kamida bittasi
  source          — ixtiyoriy, faqat "manual"
Natija: source = manual, DARHOL tasdiqlangan (egasi o'zi kiritgan), saytdan kelgan faktdan ustun.
Xato bo'lsa HECH NARSA yozilmaydi (yarim import chalkashtiradi) — hisobotda qator raqami va sababi.
"""

import csv
import io
import re
from dataclasses import dataclass, field

from . import FIELDS
from .extract import classify_label, risky_value
from .match import CatalogMatcher
from .store import SpecStore, now_iso, product_id

MAX_VALUE = 400
BOSH = "bo'sh"
_HEADER_ALIASES = {
    "ox_id": "ox_id", "id": "ox_id", "product_id": "ox_id", "mahsulot_id": "ox_id", "mahsulot": "ox_id",
    "sku": "sku", "artikul": "sku", "barcode": "sku", "shtrix_kod": "sku",
    "field": "field", "maydon": "field",
    "value_uz": "value_uz", "qiymat_uz": "value_uz", "uz": "value_uz",
    "value_ru": "value_ru", "qiymat_ru": "value_ru", "ru": "value_ru",
    "source": "source", "manba": "source", "izoh": "izoh", "note": "izoh",
}


@dataclass
class ManualReport:
    rows: int = 0
    written: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors


def _read_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _field_name(value: str) -> str:
    v = (value or "").strip().lower()
    if v in FIELDS:
        return v
    kind, name = classify_label(value or "")
    return name if kind == "field" else ""


def parse_rows(text: str) -> tuple[list[tuple[int, dict]], list[str]]:
    """(qatorlar [(satr_raqami, {kanonik_ustun: qiymat})], xatolar)."""
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delim = dialect.delimiter
    except csv.Error:
        delim = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    try:
        header = next(reader)
    except StopIteration:
        return [], ["fayl bo'sh"]
    cols = [_HEADER_ALIASES.get(re.sub(r"[\s\-]+", "_", h.strip().lower()), "") for h in header]
    errs = []
    if "field" not in cols or not ({"ox_id", "sku"} & set(cols)):
        errs.append(f"sarlavha: 'ox_id' yoki 'sku', 'field', 'value_uz'/'value_ru' ustunlari kerak (bor: {header})")
        return [], errs
    if not ({"value_uz", "value_ru"} & set(cols)):
        errs.append("sarlavha: 'value_uz' yoki 'value_ru' ustuni kerak")
        return [], errs
    rows = []
    for lineno, rec in enumerate(reader, start=2):
        if not any(c.strip() for c in rec):
            continue
        d = {}
        for c, v in zip(cols, rec):
            if c:
                d[c] = v.strip()
        rows.append((lineno, d))
    return rows, errs


def import_csv(path: str, store: SpecStore, matcher: CatalogMatcher | None, *, by: str = "egasi",
               dry_run: bool = False) -> ManualReport:
    rep = ManualReport(dry_run=dry_run)
    try:
        text = _read_text(path)
    except OSError as e:
        rep.errors.append(f"fayl o'qilmadi: {e}")
        return rep
    rows, errs = parse_rows(text)
    rep.errors += errs
    if errs:
        return rep
    if matcher is None or not matcher.products:
        rep.warnings.append("katalog snapshot yo'q — ox_id tekshirilmadi, sku bo'yicha topib bo'lmaydi")
    seen: dict[tuple[str, str], int] = {}
    ts = now_iso()
    for lineno, d in rows:
        rep.rows += 1
        where = f"{lineno}-qator"
        ref_id, ref_sku = d.get("ox_id", ""), d.get("sku", "")
        pid = None
        if matcher is not None and matcher.products:
            pid = matcher.resolve(ref_id) if ref_id else None
            if pid is None and ref_sku:
                pid = matcher.resolve(ref_sku)
            if pid is None:
                rep.errors.append(f"{where}: mahsulot topilmadi ({ref_id or ref_sku or BOSH})")
                continue
        else:
            if not ref_id:
                rep.errors.append(f"{where}: katalogsiz faqat ox_id bilan ({ref_sku or BOSH})")
                continue
            pid = product_id(ref_id)
        fname = _field_name(d.get("field", ""))
        if not fname:
            rep.errors.append(f"{where}: maydon noma'lum: {d.get('field', '')!r} "
                              f"(bo'lishi mumkin: {', '.join(FIELDS)})")
            continue
        src = (d.get("source") or "manual").strip().lower()
        if src != "manual":
            rep.errors.append(f"{where}: source faqat 'manual' (bu fayl qo'lda kiritish uchun)")
            continue
        uz, ru = d.get("value_uz", "").strip(), d.get("value_ru", "").strip()
        if not uz and not ru:
            rep.errors.append(f"{where}: value_uz ham, value_ru ham bo'sh")
            continue
        bad = [v for v in (uz, ru) if "<" in v or ">" in v]
        if bad:
            rep.errors.append(f"{where}: namuna matn (<...>) qolib ketgan: {bad[0][:60]!r}")
            continue
        if len(uz) > MAX_VALUE or len(ru) > MAX_VALUE:
            rep.errors.append(f"{where}: matn {MAX_VALUE} belgidan uzun (bot qisqa aytsin)")
            continue
        if risky_value(uz) or risky_value(ru):
            rep.warnings.append(f"{where}: telefon/sayt bor — bot shuni ovoz chiqarib aytadi, ishonchingiz komilmi?")
        key = (pid, fname)
        if key in seen:
            rep.warnings.append(f"{where}: {pid} {fname} {seen[key]}-qatorda ham bor — oxirgisi olinadi")
            rep.facts = [f for f in rep.facts if (f["product_id"], f["field"]) != key]
        seen[key] = lineno
        rep.facts.append({
            "product_id": pid, "field": fname, "value": uz or ru, "lang": "uz" if uz else "ru", "label": "",
            "value_uz": uz or None, "value_ru": ru or None, "source": "manual", "source_id": "manual", "url": "",
            "fetched_at": ts, "confidence": 1.0, "approved": True, "approved_by": f"qolda:{by}", "approved_at": ts,
            "stale": False, "note": d.get("izoh", ""),
        })
    if rep.errors:
        return rep
    if not dry_run and rep.facts:
        rep.written = store.facts_upsert(rep.facts)
    return rep
