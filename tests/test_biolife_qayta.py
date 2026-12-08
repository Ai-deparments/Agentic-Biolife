"""BIOLIFE: qaytgan mijozlarga qayta qo'ng'iroq (egasi 2026-10-28) — Logistika bazasidan ro'yxat (biolife_qayta_mijoz),
dialer CSV ustunlari (manba/sorov/sana), qaytgan mijoz OPENER'i va prompt qoidasi, 2 kiruvchi + 1 chiquvchi kanal."""

import csv
import importlib.util
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sunop import business, dialer as D, personas, prompts, vl_call

ROOT = Path(__file__).resolve().parent.parent
BDIR = ROOT / "deploy" / "biolife"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"biolife_deploy_{name}", BDIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


Q = _load("biolife_qayta_mijoz")
BC = _load("biolife_conf")
NOW = datetime(2026, 10, 28, 8, 0, tzinfo=timezone.utc)
SIP = {"ALERT_TG_TOKEN": "t", "ALERT_TG_CHAT": "-1", "SIP_IN_SERVER": "utc367.utel.uz", "SIP_IN_USER": "555140000",
       "SIP_IN_PASS": "x"}


def _db(orders: list[tuple]) -> sqlite3.Connection:
    """orders: (id, status, kun_oldin, client, comment, [(nomi, soni)])"""
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE orders (id INTEGER, status TEXT, created_at TEXT, external_meta TEXT, note TEXT, phone TEXT,
                             channel TEXT, deleted_at TEXT);
        CREATE TABLE order_items (order_id INTEGER, name TEXT, quantity REAL);""")
    for oid, status, days, client, comment, items in orders:
        ts = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        con.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,NULL)",
                    (oid, status, ts, json.dumps({"client": client, "comment": comment}), "", "", "online"))
        for n, q in items:
            con.execute("INSERT INTO order_items VALUES (?,?,?)", (oid, n, q))
    return con


def test_telefon_matndan():
    assert Q.phones_in("Aziza +998 90 123-45-67") == ["901234567"]
    assert Q.phones_in("tel: (93) 555 12 34, 998971112233") == ["935551234", "971112233"]
    # summa, buyurtma raqami, noma'lum kod — telefon emas
    assert Q.phones_in("Summa 125000 so'm, buyurtma 1234567890") == []
    assert Q.phones_in("12 345 67 89") == []
    assert Q.client_name("Aziza opa +998901234567") == "Aziza opa"
    assert Q.client_name("+998901234567") == ""


def test_tanlov_kun_va_yetkazilgan():
    con = _db([
        (1, "delivered", 30, "Aziza +998901234567", "", [("Био Лайф 18.9", 2)]),
        (2, "delivered", 20, "Aziza +998901234567", "", [("Био Лайф 18.9", 2), ("Капсула 18,9 л", 1)]),
        (3, "delivered", 3, "Bobur 935551234", "", [("Био Лайф 10 л", 5)]),             # yaqinda olgan — yo'q
        (4, "cancelled", 40, "Vali 971112233", "", [("Био Лайф 5 л", 10)]),             # yetkazilmagan — yo'q
        (5, "delivered", 200, "Eski 991234567", "", [("Био Лайф 5 л", 10)]),            # juda eski — yo'q
        (6, "delivered", 50, "Gulnora", "tel 881234567", [("Био Лайф 18.9", 4)]),
        (7, "cancelled", 2, "Gulnora 881234567", "", []),                               # yaqinda urinib ko'rgan
    ])
    data = Q.collect(con)
    assert set(data) == {"901234567", "935551234", "971112233", "991234567", "881234567"}
    rows = Q.select(data, NOW, kun=14, max_kun=120, limit=150)
    assert [r["telefon"] for r in rows] == ["901234567"]
    r = rows[0]
    assert r["manba"] == "qayta" and r["ism"] == "Aziza" and r["sana"] == "2026-10-08"
    assert r["sorov"] == "odatda: Био Лайф 18.9 x2, Капсула 18,9 л x1"
    # eng uzoq kutganlar birinchi, limit
    con = _db([(i, "delivered", 15 + i, f"M {90}{1000000 + i}", "", []) for i in range(1, 6)])
    rows = Q.select(Q.collect(con), NOW, 14, 120, 3)
    assert [r["_age"] for r in rows] == [20, 19, 18]


def test_linko_ismi_va_manzili():
    """Linko mijozi (customers) bor bo'lsa — ism undan, manzil oxirgi yetkazilgan buyurtmadan; bot so'ramaydi."""
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE customers (id INTEGER, name TEXT, address TEXT);
        CREATE TABLE orders (id INTEGER, status TEXT, created_at TEXT, external_meta TEXT, note TEXT, phone TEXT,
                             channel TEXT, deleted_at TEXT, customer_id INTEGER, address TEXT);
        CREATE TABLE order_items (order_id INTEGER, name TEXT, quantity REAL);
        INSERT INTO customers VALUES (7, 'Karimova Aziza', 'Yunusobod 4-12');""")
    for oid, days, addr in ((1, 40, ""), (2, 25, "Chilonzor 9-3-15")):
        ts = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        con.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,NULL,7,?)",
                    (oid, "delivered", ts, json.dumps({"client": "+998 90 123 45 67"}), "", "", "online", addr))
    rows = Q.select(Q.collect(con), NOW, 14, 120, 10)
    assert rows[0]["ism"] == "Karimova Aziza" and rows[0]["manzil"] == "Chilonzor 9-3-15", rows


def test_sozlamalar_faqat_qayta_sonlar():
    d = tempfile.mkdtemp()
    p = os.path.join(d, ".env")
    with open(p, "w", encoding="utf-8") as f:
        f.write("QAYTA_KUN=21\nQAYTA_KUNLIK=abc\nQAYTA_MAX_KUN=99999\nQAYTA_MANBA_DB=/x/../etc/shadow.db\n"
                "VOICELAB_API_KEY=sir\n")
    s = Q.settings(p)
    assert s["QAYTA_KUN"] == 21 and s["QAYTA_KUNLIK"] == 150 and s["QAYTA_MAX_KUN"] == 120
    assert s["QAYTA_MANBA_DB"] == Q.DEFAULT_DB and "VOICELAB_API_KEY" not in s
    assert Q.settings(os.path.join(d, "yoq.env"))["QAYTA_KUN"] == 14


def test_csv_dialerga_tushadi():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "qayta_mijozlar.csv")
    Q.write_csv([{"telefon": "901234567", "ism": "Aziza", "manba": "qayta", "sorov": "odatda: 18.9 x2",
                  "sana": "2026-10-08", "_age": 20}], path, owner=None)
    if os.name == "posix":
        assert (os.stat(path).st_mode & 0o777) == 0o600
    with open(path, encoding="utf-8") as f:
        assert list(csv.DictReader(f))[0]["telefon"] == "901234567"
    old = D.DIALER_CSV, D.DIALER_QAYTA_CSV
    D.DIALER_CSV, D.DIALER_QAYTA_CSV = os.path.join(d, "yoq.csv"), path
    try:
        rows = D.Dialer(d, d, d, source="csv")._csv_rows()
    finally:
        D.DIALER_CSV, D.DIALER_QAYTA_CSV = old
    assert rows == [{"phone": "901234567", "name": "Aziza", "lead_id": None,
                     "context": {"ism": "Aziza", "izoh": "", "manba": "qayta", "sorov": "odatda: 18.9 x2",
                                 "sana": "2026-10-08"}}]


def test_qaytgan_mijoz_opener_va_prompt():
    p = personas.ALL[0]
    op = vl_call.opener_text(p, qayta=True)
    assert op == business.greeting_out_qayta(p.name, vl_call.AI_OSHKOR) and "Oldin bizdan suv buyurtma" in op
    assert vl_call.opener_text(p) == business.greeting_out(p.name, "", vl_call.AI_OSHKOR)
    assert vl_call._is_qayta({"manba": "qayta"}) and not vl_call._is_qayta({"manba": "instagram"})
    assert not vl_call._is_qayta(None)
    assert not vl_call.private_text(op) or op in vl_call._fixed_greetings()   # ismsiz — keshlanadi
    assert all(x in vl_call.essential_phrases() for x in vl_call.split_like_llm(op))
    pr = prompts.build_prompt(p, "out", "998901234567", {"ism": "Aziza", "manba": "qayta",
                                                         "sorov": "odatda: Био Лайф 18.9 x2", "sana": "2026-10-08"})
    assert "RETURNING CUSTOMER" in pr and op in pr and "odatda: Био Лайф 18.9 x2" in pr
    plain = prompts.build_prompt(p, "out", "998901234567", {"ism": "Aziz", "manba": "instagram"})
    assert business.greeting_out(p.name, "", vl_call.AI_OSHKOR) in plain and op not in plain


def _ext(env):
    text = BC.render_extensions(env)
    ctx, cur = {}, None
    for ln in BC.active_lines(text):
        if ln.startswith("[") and ln.endswith("]"):
            cur = ln[1:-1]
            ctx[cur] = []
        elif cur:
            ctx[cur].append(ln)
    return ctx


def test_ikki_kiruvchi_bir_chiquvchi():
    bot = _ext(dict(SIP, BIOLIFE_KIRUVCHI_MAX="2"))["biolife-bot"]
    s = "\n".join(bot)
    assert "Set(GROUP(biolife_kir)=kiruvchi)" in s
    assert "GotoIf($[${GROUP_COUNT(kiruvchi@biolife_kir)} > 2]?band,1)" in s
    assert s.index("GROUP_COUNT(kiruvchi@biolife_kir)") < s.index("Answer()")
    assert "Set(GROUP(biolife_kir)=)" in s                       # band: ikkala guruhdan chiqadi
    out = "\n".join(_ext(dict(SIP, BIOLIFE_KIRUVCHI_MAX="2"))["biolife-chiquvchi"])
    assert "biolife_kir" not in out                              # chiquvchi kiruvchilar sonini egallamaydi
    # bo'sh — BIOLIFE_MAX_CALLS (eski xatti-harakat)
    assert "GROUP_COUNT(kiruvchi@biolife_kir)} > 3]" in "\n".join(_ext(dict(SIP))["biolife-bot"])
    assert BC.kiruvchi_max({}) == 3 and BC.kiruvchi_max({"BIOLIFE_KIRUVCHI_MAX": "2"}) == 2
    for bad in ("0", "4", "x", "2;Dial(PJSIP/1)"):
        assert any("BIOLIFE_KIRUVCHI_MAX" in e for e in BC.validate(dict(SIP, BIOLIFE_KIRUVCHI_MAX=bad), [])[0]), bad
    env, _ = BC.load_env(ROOT / ".env.example")
    assert env.get("BIOLIFE_KIRUVCHI_MAX") == "2" and env.get("DIALER_SOAT") == "08:00-20:00"
