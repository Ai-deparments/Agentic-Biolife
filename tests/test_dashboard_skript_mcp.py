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
        r = c.get("/skript/prompt")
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
        d = _forma(c.get("/skript/prompt").text)
        d["b_etirozlar"] = d["b_etirozlar"] + "\n- \"Juda uzoq kutdim\" → \"Uzr so'raymiz, bugun tezroq yetkazamiz.\""
        d["q_matn_0"], d["q_tur_0"] = "kuler bepul deb aytma", "taqiq"
        d["q_matn_1"], d["q_tur_1"] = "har buyurtmada mo'ljalni so'ra", "shart"
        r = c.post("/skript/prompt", data=d)
        assert r.status_code == 303 and r.headers["location"] == "/skript/prompt?ok=saqlandi", r.text[:500]
        sk = skript.joriy()
        assert set(sk["bolimlar"]) == {"etirozlar"}, sk["bolimlar"].keys()     # faqat o'zgargan bo'lim saqlanadi
        assert len(sk["qoidalar"]) == 2 and sk["_meta"]["kim"].startswith("admin")
        p = prompts.build_prompt(P, "in", "998901234567")
        assert "Juda uzoq kutdim" in p and "- NEVER: kuler bepul deb aytma" in p and "- MUST: har buyurtmada" in p
        assert p.index("COMPANY RULES") < p.index("GOODBYE") < p.index(prompts.CONTEXT_MARK)
        s = c.get("/skript/prompt?ok=saqlandi").text
        assert "Saqlandi" in s and s.count("o&#39;zgartirilgan</span>") + s.count("o'zgartirilgan</span>") >= 1
        # ikkinchi saqlash: standartga qaytarish + qoidani o'chirish
        d2 = _forma(s)
        d2["std_etirozlar"] = "1"
        d2["q_ochir_0"] = "1"
        assert c.post("/skript/prompt", data=d2).status_code == 303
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
        d = _forma(c.get("/skript/prompt").text)
        d2 = dict(d, csrf="notogri", b_sotuv="buzildi")
        assert c.post("/skript/prompt", data=d2).status_code == 403 and not os.path.exists(skript.yol())
        katta = dict(d, b_etirozlar=d["b_etirozlar"] + ("\nQo'shimcha juda uzun qoida matni." * 300)[:11500])
        r = c.post("/skript/prompt", data=katta)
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


# ── 12-08: o'zbekcha senariylar (ProAudit "Oltin senariylar" andozasi) ──
def _senariy_forma(html: str) -> dict:
    """Senariy tahrir formasining joriy qiymatlari (input + textarea)."""
    d = {"csrf": _csrf(html)}
    for nom, q in re.findall(r'<input type="text"[^>]*name="(nom|q\d+_b)" value="([^"]*)"', html):
        d[nom] = unescape(q)
    for nom, m in re.findall(r'<textarea[^>]*name="(maqsad|q\d+_o|q\d+_j\d+_[mo])"[^>]*>(.*?)</textarea>', html, re.S):
        d[nom] = unescape(m)
    d["s"] = re.search(r'name="s" value="(\w+)"', html).group(1)
    return d


def test_senariy_sahifa_tahrir_va_botga_tasir():
    from sunop import senariy as SN
    c, _, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        r = c.get("/skript")
        t = _mat(r.text)
        assert r.status_code == 200 and "Bu sahifa qanday ishlaydi?" in t and "Operator javobi" in t
        for _, nom, _, _ in SN.SENARIYLAR:
            assert nom in t, nom
        assert "Mijoz o'zi qo'ng'iroq qilsa" not in t and "«Narxi qancha?»" in t       # standart kiruvchi senariy
        assert 'class="faol"' in r.text and 'href="/skript?s=kompaniya"' in r.text
        assert c.get("/skript?s=yoq").status_code == 200                                 # noma'lum — birinchisi
        # tahrir: forma standart qiymatlar bilan, tuzilma tugmalari saqlamaydi
        h = c.get("/skript?s=kompaniya&tahrir=1").text
        d = _senariy_forma(h)
        n = len(SN.standart("kompaniya")["qadamlar"])
        assert d["s"] == "kompaniya" and f"q{n - 1}_b" in d and f"q{n}_b" not in d
        r = c.post("/skript/senariy", data={**d, "amal": "qadam_qosh:0"})
        assert r.status_code == 200 and 'name="q1_b" value=""' in r.text and not os.path.exists(skript.yol())
        d2 = _senariy_forma(r.text)
        assert d2["q2_b"] == d["q1_b"]                                                   # keyingilari surildi
        r = c.post("/skript/senariy", data={**d2, "amal": "javob_qosh:1"})
        d3 = _senariy_forma(r.text)
        d3["q1_b"], d3["q1_o"] = "Salomlashuvdan keyin", "Bugun ofisingizga suv kerakmi?"
        d3["q1_j0_m"], d3["q1_j0_o"] = "«Bizda suv bor»", "Unda zaxira sifatida raqamimizni yozib qo'ying."
        d3["q0_j0_o"] = "Ajoyib, siz bilan gaplashaman."
        r = c.post("/skript/senariy", data={**d3, "amal": "saqla"})
        assert r.status_code == 303 and r.headers["location"] == "/skript?s=kompaniya&ok=saqlandi", r.text[:400]
        sk = skript.joriy()
        assert list(sk["senariylar"]) == ["kompaniya"] and len(sk["senariylar"]["kompaniya"]["qadamlar"]) == n + 1
        # bot: faqat kompaniya qo'ng'iroqlarida egasining skripti
        pk = prompts.build_prompt(P, "out", "998901234567", {"manba": "kompaniya", "kompaniya": "Alfa"})
        assert "OWNER'S CALL SCRIPT" in pk and "Unda zaxira sifatida raqamimizni" in pk
        assert pk.index("OWNER'S CALL SCRIPT") < pk.index("GOODBYE")
        for lead, d_ in (({"manba": "instagram"}, "out"), (None, "in")):
            assert "OWNER'S CALL SCRIPT" not in prompts.build_prompt(P, d_, "998901234567", lead)
        s = c.get("/skript?s=kompaniya&ok=saqlandi").text
        assert "Saqlandi" in s and "o'zgartirilgan</span>" in _mat(s) and 'class="nuqta"' in s
        # o'chirish va bo'sh senariy — saqlanmaydi
        d4 = {"csrf": d["csrf"], "s": "etirozlar", "nom": "E'tirozlar", "maqsad": "", "q0_b": "", "q0_o": ""}
        r = c.post("/skript/senariy", data={**d4, "amal": "saqla"})
        assert r.status_code == 400 and "kamida bitta bosqich" in _mat(r.text) and "etirozlar" not in skript.joriy()["senariylar"]
        # standartga qaytarish
        r = c.post("/skript/senariy/standart", data={"s": "kompaniya", "csrf": d["csrf"]})
        assert r.status_code == 303 and not skript.joriy()["senariylar"]
        assert "OWNER'S CALL SCRIPT" not in prompts.build_prompt(P, "out", "998901234567", {"manba": "kompaniya"})
        assert len(skript.tarix()) == 2
        # CSRF'siz — yo'q
        assert c.post("/skript/senariy", data={**d3, "csrf": "x", "amal": "saqla"}).status_code == 403


def test_senariy_ai_taklif_docx_va_qoidalar():
    import io
    import zipfile
    from sunop import senariy as SN
    c, _, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        csrf = _csrf(c.get("/skript").text)
        chaqiruv = []

        def soxta(sid, joriy_s):
            chaqiruv.append((sid, len(joriy_s["qadamlar"])))
            s = SN.standart(sid)
            s["qadamlar"][0]["operator"] = "Assalomu alaykum! AI taklif qilgan salom."
            return s, "Salomni qisqartirdim."
        c.app.state.ai_yarat = soxta
        r = c.post("/skript/ai", data={"s": "kiruvchi", "csrf": csrf})
        assert r.status_code == 303 and chaqiruv == [("kiruvchi", len(SN.standart("kiruvchi")["qadamlar"]))]
        s = _mat(c.get("/skript?s=kiruvchi&ok=ai").text)
        assert "AI taklifi" in s and "Salomni qisqartirdim." in s and "AI taklif qilgan salom" in s
        assert not skript.joriy()["senariylar"]                                  # qabul qilinmaguncha botga ta'sir yo'q
        r = c.post("/skript/taklif", data={"s": "kiruvchi", "amal": "qabul", "csrf": csrf})
        assert r.status_code == 303 and "kiruvchi" in skript.joriy()["senariylar"] and skript.taklif_ol("kiruvchi") is None
        assert "AI taklif qilgan salom" in prompts.build_prompt(P, "in", "998901234567")
        # AI xatosi — sahifa ochiladi, hech narsa saqlanmaydi
        c.app.state.ai_yarat = lambda sid, s: (_ for _ in ()).throw(RuntimeError("tarmoq"))
        r = c.post("/skript/ai", data={"s": "ariza", "csrf": csrf})
        assert r.status_code == 502 and "AI javob bermadi" in _mat(r.text) and skript.taklif_ol("ariza") is None
        # DOCX — haqiqiy Word fayli
        r = c.get("/skript/docx")
        assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
        z = zipfile.ZipFile(io.BytesIO(r.content))
        doc = z.read("word/document.xml").decode()
        assert "[Content_Types].xml" in z.namelist() and "AI taklif qilgan salom" in doc and "Kompaniyaga qo" in doc
        # qoidalar
        r = c.post("/skript/qoidalar", data={"csrf": csrf, "q_tur_0": "taqiq", "q_matn_0": "kuler bepul deb aytma",
                                             "q_tur_1": "shart", "q_matn_1": ""})
        assert r.status_code == 303 and skript.joriy()["qoidalar"] == [{"tur": "taqiq", "matn": "kuler bepul deb aytma"}]
        assert "kiruvchi" in skript.joriy()["senariylar"]                         # qoidalar senariyga tegmaydi
        assert "kuler bepul deb aytma" in c.get("/skript?s=qoidalar").text


def test_claude_sahifa_nusxalash_va_holat():
    c, _, papka = _skript_ilova()
    with _cfg(DATA_DIR=papka):
        s = c.get("/claude").text
        assert 'id="mcp-manzil"' in s and 'data-nusxa="mcp-manzil"' in s and 'data-nusxa="mcp-buyruq"' in s
        assert "hali bo&#39;lmagan" in s or "hali bo'lmagan" in s
        k = re.search(r"/mcp/(blm_[\w-]+)", s).group(1)
        _mcp(c, k, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        s = _mat(c.get("/claude").text)
        assert "1 ta so'rov" in s and "Claude'dan so'rang" in s
        r = c.get("/static/app.js")
        assert r.status_code == 200 and "data-nusxa" in r.text
