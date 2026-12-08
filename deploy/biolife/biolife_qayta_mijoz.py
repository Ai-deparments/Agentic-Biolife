#!/usr/bin/env python3
"""BIOLIFE: qaytgan mijozlar ro'yxati — oldin onlayn buyurtma qilgan, keyin to'xtagan mijozlarga bot qayta qo'ng'iroq
qiladi (egasi 2026-10-28). Root, biolife-qayta-mijoz.timer (har kuni 07:30 Toshkent).

Manba: Logistika bazasi (QAYTA_MANBA_DB, Linko'dan keladigan buyurtmalar) — faqat O'QILADI (mode=ro). Linko mijozlarida
telefon maydoni bo'sh; raqam onlayn buyurtmaning "client"/"comment" matnida yoki izohida turadi — shundan olinadi.
Tanlov: kanal "online", kamida bitta yetkazilgan buyurtma, oxirgi buyurtmadan QAYTA_KUN..QAYTA_MAX_KUN kun o'tgan
(bekor qilinganlari ham "oxirgi" hisoblanadi — yaqinda urinib ko'rgan mijozni bezovta qilmaymiz). Eng uzoq
kutayotganlar birinchi, ko'pi bilan QAYTA_KUNLIK ta.
Natija: $APP/data/qayta_mijozlar.csv (biolife:biolife 0600, atomar) — ustunlar telefon, ism, manba=qayta, sorov (odatdagi
buyurtma), sana (oxirgi buyurtma kuni). Dialer uni o'qiydi; bir raqamga faqat bir marta avtomatik qo'ng'iroq
(jurnal.add_job), ro'yxatda qolsa ham qayta terilmaydi.
Sozlamalar $APP/.env dan faqat QAYTA_* sonlar va QAYTA_MANBA_DB yo'li olinadi (boshqa qiymat o'qilmaydi).

  biolife_qayta_mijoz.py              # yozish
  biolife_qayta_mijoz.py --korsat     # faqat sonlar (raqamlar ekranga chiqmaydi)
"""

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone

APP = os.environ.get("BIOLIFE_APP", "/opt/biolife")
USER = os.environ.get("BIOLIFE_USER", "biolife")
TASHKENT = timezone(timedelta(hours=5))
DEFAULTS = {"QAYTA_KUN": 14, "QAYTA_MAX_KUN": 120, "QAYTA_KUNLIK": 150}
DEFAULT_DB = "/home/claude/BioLifeData/data/biolife.db"
PHONE_RE = re.compile(r"(?:\+?998)?[\s\-()]*(\d{2})[\s\-()]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?!\d)")
# O'zbekiston mobil va Toshkent shahar kodlari (9 raqamning boshi) — boshqa sonlar (summa, buyurtma raqami) olinmaydi
OPERATOR_CODES = {"20", "33", "50", "55", "61", "62", "65", "66", "67", "69", "70", "71", "72", "73", "74", "75", "76",
                  "77", "78", "79", "88", "90", "91", "93", "94", "95", "97", "98", "99"}
FIELDS = ("telefon", "ism", "manba", "sorov", "sana", "manzil")


def settings(env_path: str) -> dict:
    out = dict(DEFAULTS, QAYTA_MANBA_DB=DEFAULT_DB)
    try:
        lines = open(env_path, encoding="utf-8").read().splitlines()
    except OSError:
        return out
    for ln in lines:
        m = re.match(r"\s*(QAYTA_[A-Z_]+)\s*=\s*(.*?)\s*$", ln)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip("'\"")
        if k in DEFAULTS and v.isdigit() and 0 < int(v) <= 3650:
            out[k] = int(v)
        elif k == "QAYTA_MANBA_DB" and re.fullmatch(r"/[A-Za-z0-9_/.-]+\.db", v) and ".." not in v:
            out[k] = v
    return out


def phones_in(text: str) -> list[str]:
    out = []
    for m in PHONE_RE.finditer(text or ""):
        p = "".join(m.groups())
        if p[:2] in OPERATOR_CODES and p not in out:
            out.append(p)
    return out


def client_name(text: str) -> str:
    """Raqam va belgilarsiz ism (40 belgigacha); harf bo'lmasa — bo'sh."""
    t = PHONE_RE.sub(" ", str(text or ""))
    t = re.sub(r"[^\w\s'ʻʼ-]|\d|_", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:40] if re.search(r"[A-Za-zА-Яа-яЎўҚқҒғҲҳ]", t) else ""


def _parse_ts(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def collect(con: sqlite3.Connection) -> dict[str, dict]:
    """telefon(9) -> {last, delivered, items Counter, name}."""
    items: dict[int, list[tuple[str, float]]] = {}
    for oid, name, qty in con.execute(
            "SELECT oi.order_id, oi.name, oi.quantity FROM order_items oi JOIN orders o ON o.id = oi.order_id "
            "WHERE o.channel = 'online' AND o.deleted_at IS NULL"):
        items.setdefault(oid, []).append((str(name or "").strip(), float(qty or 0)))
    out: dict[str, dict] = {}
    # Linko mijozi (customers): ismi va manzili — bot so'ramasdan biladi. Jadval/ustun bo'lmasa (eski baza) — bo'sh
    cols = {r[1] for r in con.execute("PRAGMA table_info(orders)")}
    has_cust = "customer_id" in cols and con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='customers'").fetchone()
    sql = ("SELECT o.id, o.status, o.created_at, o.external_meta, o.note, o.phone, c.name, "
           "COALESCE(NULLIF(o.address, ''), c.address) FROM orders o LEFT JOIN customers c ON c.id = o.customer_id "
           "WHERE o.channel = 'online' AND o.deleted_at IS NULL ORDER BY o.created_at" if has_cust else
           "SELECT id, status, created_at, external_meta, note, phone, '', '' FROM orders "
           "WHERE channel = 'online' AND deleted_at IS NULL ORDER BY created_at")
    for oid, status, created, meta, note, phone, cname, addr in con.execute(sql):
        try:
            m = json.loads(meta) if meta else {}
        except ValueError:
            m = {}
        client = str(m.get("client") or "") if not isinstance(m.get("client"), dict) else ""
        text = " ".join((str(phone or ""), client, str(m.get("comment") or ""), str(note or "")))
        ts = _parse_ts(created)
        if ts is None:
            continue
        for p in phones_in(text):
            r = out.setdefault(p, {"last": ts, "delivered": 0, "items": Counter(), "orders": 0, "name": "",
                                   "manzil": ""})
            r["orders"] += 1
            if ts > r["last"]:
                r["last"] = ts
            if status == "delivered":
                r["delivered"] += 1
                for n, q in items.get(oid, []):
                    if n and q > 0:
                        r["items"][n] += q
                if addr:                                    # oxirgi yetkazilgan buyurtma manzili (vaqt bo'yicha tartib)
                    r["manzil"] = re.sub(r"\s+", " ", str(addr)).strip()[:120]
            name = client_name(cname) or client_name(client)
            if name:
                r["name"] = name
    return out


def usual_order(r: dict) -> str:
    """Odatdagi buyurtma: eng ko'p olingan 2 mahsulot, bir buyurtmaga o'rtacha miqdor."""
    n = max(r["delivered"], 1)
    parts = [f"{name} x{max(1, round(q / n))}" for name, q in r["items"].most_common(2)]
    return ("odatda: " + ", ".join(parts)) if parts else ""


def select(data: dict[str, dict], now: datetime, kun: int, max_kun: int, limit: int) -> list[dict]:
    rows = []
    for p, r in data.items():
        age = (now - r["last"]).days
        if r["delivered"] >= 1 and kun <= age <= max_kun:
            rows.append({"telefon": p, "ism": r["name"], "manba": "qayta", "sorov": usual_order(r)[:120],
                         "sana": r["last"].astimezone(TASHKENT).strftime("%Y-%m-%d"),
                         "manzil": r.get("manzil", ""), "_age": age})
    rows.sort(key=lambda x: -x["_age"])
    return rows[:limit]


def write_csv(rows: list[dict], path: str, owner: str | None = USER) -> None:
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".qayta_", suffix=".csv", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        os.chmod(tmp, 0o600)
        if owner and os.geteuid() == 0:
            import pwd
            pw = pwd.getpwnam(owner)
            os.chown(tmp, pw.pw_uid, pw.pw_gid)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--korsat", action="store_true", help="faqat sonlar, fayl yozilmaydi")
    ap.add_argument("--app", default=APP)
    a = ap.parse_args(argv)
    s = settings(os.path.join(a.app, ".env"))
    db = s["QAYTA_MANBA_DB"]
    if not os.path.exists(db):
        print(f"biolife-qayta-mijoz: manba bazasi yo'q: {db}", file=sys.stderr)
        return 1
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        data = collect(con)
    finally:
        con.close()
    rows = select(data, datetime.now(timezone.utc), s["QAYTA_KUN"], s["QAYTA_MAX_KUN"], s["QAYTA_KUNLIK"])
    print(f"onlayn mijoz raqamlari: {len(data)}; qayta qo'ng'iroqqa: {len(rows)} "
          f"(oxirgi buyurtmadan {s['QAYTA_KUN']}..{s['QAYTA_MAX_KUN']} kun, ko'pi bilan {s['QAYTA_KUNLIK']})")
    if a.korsat:
        return 0
    out = os.path.join(a.app, "data", "qayta_mijozlar.csv")
    write_csv(rows, out)
    print(f"yozildi: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
