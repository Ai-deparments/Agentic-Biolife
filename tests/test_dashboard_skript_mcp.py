"""
Dashboard: bot skripti muharriri (/skript, tarix, qaytarish, hajm chegarasi, botga ta'siri) va Claude MCP serveri
(/mcp: kalit, initialize, tools/list, tools/call, faqat o'qish, kalit almashtirish, logda kalit yo'q).
"""

import json
import logging
import os
import re
from html import unescape

from sunop import personas, prompts, skript

from tests.test_dashboard import C1, _cfg, _csrf, _kirgan, _mat, _papka

P = personas.ALL[0]


def _skript_ilova():
    papka = _papka()
    c, db = _kirgan(papka=papka)
    return c, db, papka


def _forma(html: str) -> dict:
    """Skript sahifasidagi formaning joriy qiymatlari (textarea, matn maydonlari, select)."""
    d = {"csrf": _csrf(html)}
    for nom, matn in re.findall(r'<textarea name="(b_\w+)"[^>]*>(.*?)</textarea>', html, re.S):
        d[nom] = unescape(matn)
    for nom, qiymat in re.findall(r'name="(q_matn_\d+)" value="([^"]*)"', html):
        d[nom] = unescape(qiymat)
    for nom in re.findall(r'<select name="(q_tur_\d+)"', html):
        d[nom] = "shart"
    return d


def test_skript_sahifa_va_standart():
    c, db, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        assert prompts.static_prefix("in") == prompts.static_prefix("in", {"bolimlar": {}, "qoidalar": []})
        r = c.get("/skript")
        assert r.status_code == 200
        for _, nom, _ in skript.BOLIMLAR:
            assert _mat(nom) in _mat(r.text), nom
        assert r.text.count('class="belgi">standart<') == len(skript.BOLIMLAR)
        assert "hali o&#39;zgartirilmagan" in r.text or "hali o'zgartirilmagan" in _mat(r.text)
        assert "Skript" in r.text and 'href="/skript"' in r.text and 'class="faol"' in r.text
        # kirmagan — login'ga
        from tests.test_dashboard import _ilova
        c2, _ = _ilova(papka=papka, db=db)
        assert c2.get("/skript").status_code == 303


def test_skript_saqlash_botga_tasir_va_qaytarish():
    c, _, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        d = _forma(c.get("/skript").text)
        d["b_etirozlar"] = d["b_etirozlar"] + "\n- \"Juda uzoq kutdim\" → \"Uzr so'raymiz, bugun tezroq yetkazamiz.\""
        d["q_matn_0"], d["q_tur_0"] = "kuler bepul deb aytma", "taqiq"
        d["q_matn_1"], d["q_tur_1"] = "har buyurtmada mo'ljalni so'ra", "shart"
        r = c.post("/skript", data=d)
        assert r.status_code == 303 and r.headers["location"] == "/skript?ok=saqlandi", r.text[:500]
        sk = skript.joriy()
        assert set(sk["bolimlar"]) == {"etirozlar"}, sk["bolimlar"].keys()     # faqat o'zgargan bo'lim saqlanadi
        assert len(sk["qoidalar"]) == 2 and sk["_meta"]["kim"].startswith("admin")
        p = prompts.build_prompt(P, "in", "998901234567")
        assert "Juda uzoq kutdim" in p and "- NEVER: kuler bepul deb aytma" in p and "- MUST: har buyurtmada" in p
        assert p.index("COMPANY RULES") < p.index("GOODBYE") < p.index(prompts.CONTEXT_MARK)
        s = c.get("/skript?ok=saqlandi").text
        assert "Saqlandi" in s and s.count("o&#39;zgartirilgan</span>") + s.count("o'zgartirilgan</span>") >= 1
        # ikkinchi saqlash: standartga qaytarish + qoidani o'chirish
        d2 = _forma(s)
        d2["std_etirozlar"] = "1"
        d2["q_ochir_0"] = "1"
        assert c.post("/skript", data=d2).status_code == 303
        sk = skript.joriy()
        assert sk["bolimlar"] == {} and [q["matn"] for q in sk["qoidalar"]] == ["har buyurtmada mo'ljalni so'ra"]
        assert "Juda uzoq kutdim" not in prompts.static_prefix("in")
        # tarix va qaytarish
        tr = skript.tarix()
        assert len(tr) == 2 and tr[1]["bolimlar"] == ["etirozlar"]
        t = c.get("/skript/tarix").text
        assert "E&#39;tirozlar" in t or "E'tirozlar" in _mat(t)
        r = c.post("/skript/qaytar", data={"nom": tr[1]["nom"], "csrf": _csrf(t)})
        assert r.status_code == 303 and r.headers["location"] == "/skript?ok=qaytarildi"
        assert "Juda uzoq kutdim" in prompts.static_prefix("in") and len(skript.tarix()) == 3
        assert c.post("/skript/qaytar", data={"nom": "../../etc/passwd", "csrf": _csrf(t)}).status_code == 404


def test_skript_csrf_va_hajm_chegarasi():
    c, _, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        d = _forma(c.get("/skript").text)
        d2 = dict(d, csrf="notogri", b_sotuv="buzildi")
        assert c.post("/skript", data=d2).status_code == 403 and not os.path.exists(skript.yol())
        katta = dict(d, b_etirozlar=d["b_etirozlar"] + ("\nQo'shimcha juda uzun qoida matni." * 300)[:11500])
        r = c.post("/skript", data=katta)
        assert r.status_code == 400 and "Saqlanmadi" in r.text and "juda katta" in r.text, r.text[:400]
        assert not os.path.exists(skript.yol())                       # bot eski (standart) skriptda qoladi
        assert "Qo&#39;shimcha juda uzun" in r.text or "Qo'shimcha juda uzun" in r.text   # kiritilgan matn yo'qolmaydi


def test_skript_korish():
    c, _, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        r = c.get("/skript/korish?y=out")
        assert r.status_code == 200 and "CALL TYPE: OUTBOUND" in _mat(r.text) and prompts.CONTEXT_MARK in r.text
        assert "CALL TYPE: INBOUND" in _mat(c.get("/skript/korish?y=in").text)


def _mcp(c, kalit, m, **kw):
    return c.post(f"/mcp/{kalit}" if kalit is not None else "/mcp", content=json.dumps(m),
                  headers={"content-type": "application/json", **kw.pop("headers", {})}, **kw)


def test_mcp_kalit_va_asboblar():
    c, db, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        assert _mcp(c, "blm_yoq", {"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401   # kalit yo'q
        s = c.get("/claude").text
        k = re.search(r"/mcp/(blm_[\w-]+)", s).group(1)
        assert "claude mcp add --transport http biolife" in s
        assert _mcp(c, "blm_notogri", {"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
        r = _mcp(c, k, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "biolife-ai-operator"
        assert _mcp(c, k, {"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
        t = _mcp(c, k, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
        assert len(t) == 10 and all(x["annotations"]["readOnlyHint"] for x in t)
        # Bearer ham ishlaydi
        r = _mcp(c, None, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "statistika", "arguments": {}}}, headers={"authorization": f"Bearer {k}"})
        st = json.loads(r.json()["result"]["content"][0]["text"])
        assert st["buyurtmalar"]["soni"] >= 2 and st["qongiroqlar"]["jami"] >= 2, st
        r = _mcp(c, k, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "qongiroqni_oqish", "arguments": {"id": C1}}})
        q = json.loads(r.json()["result"]["content"][0]["text"])
        assert q["suhbat"][0] == {"kim": "mijoz", "vaqt": "10:00:01", "matn": "Salom, suv buyurtma qilmoqchiman"}
        assert q["buyurtmalar"] and q["murojaatlar"]
        for nom in ("buyurtmalar_royxati", "qongiroqlar_royxati", "murojaatlar", "lidlar", "kompaniyalar", "bot_skripti",
                    "mahsulotlar_va_narxlar"):
            r = _mcp(c, k, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": nom, "arguments": {}}})
            assert not r.json()["result"].get("isError"), (nom, r.text[:300])
        r = _mcp(c, k, {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                        "params": {"name": "statistika", "arguments": {"dan": "kecha"}}})
        assert r.json()["result"]["isError"]
        assert c.get(f"/mcp/{k}").status_code == 405
        # yangi kalit — eskisi bekor
        s = c.post("/claude/yangi", data={"csrf": _csrf(s)}).text
        k2 = re.search(r"/mcp/(blm_[\w-]+)", s).group(1)
        assert k2 != k and "Yangi manzil yaratildi" in s
        assert _mcp(c, k, {"jsonrpc": "2.0", "id": 7, "method": "ping"}).status_code == 401
        assert _mcp(c, k2, {"jsonrpc": "2.0", "id": 7, "method": "ping"}).status_code == 200


def test_mcp_faqat_oqish_va_logda_kalit_yoq():
    c, db, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        k = re.search(r"/mcp/(blm_[\w-]+)", c.get("/claude").text).group(1)
        yozuvlar = []

        class H(logging.Handler):
            def emit(self, rec):
                yozuvlar.append(rec.getMessage())
        h = H()
        logging.getLogger("dashboard.kirish").addHandler(h)
        eski = logging.getLogger("dashboard.kirish").level
        logging.getLogger("dashboard.kirish").setLevel(logging.INFO)
        try:
            _mcp(c, k, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            c.post(f"/mcp?kalit={k}", content="{}")
        finally:
            logging.getLogger("dashboard.kirish").removeHandler(h)
            logging.getLogger("dashboard.kirish").setLevel(eski)
        assert yozuvlar and not any(k in y for y in yozuvlar), yozuvlar
        from dashboard import mcp
        import sqlite3
        con = mcp._db(db)
        try:
            con.execute("DELETE FROM buyurtmalar")
            raise AssertionError("o'qish rejimida yozib bo'ldi")
        except sqlite3.OperationalError:
            pass
        finally:
            con.close()
