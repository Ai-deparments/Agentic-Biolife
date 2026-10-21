"""matn.py (telefonsiz sinov) va sun_avto_sinov.py — soxta Gemini bilan: tarix tartibi, tool'lar, bo'sh javob,
end_call, 429 / kunlik limit, .md fayl va avtomatik sinov xulosasi."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

from google.genai import types

from sunop import matn, murojaat, tools
from sunop.config import SINOV_DIR
from tests.test_kumush_tools import katalog_index      # KUMUSH: sinov katalogi (§1 snapshot)


def _resp(*parts):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=100, candidates_token_count=5))


def _say(text):
    return types.Part(text=text)


def _call(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


EMPTY = types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[]))])


class FakeModels:
    def __init__(self, script, analysis):
        self.script = script if callable(script) else list(script)
        self.analysis = analysis
        self.calls = []
        self.analyses = 0

    def generate_content(self, model, contents, config):
        if getattr(config, "response_mime_type", None) == "application/json":     # qo'ng'iroqdan keyingi tahlil
            self.analyses += 1
            return _resp(_say(self.analysis))
        self.calls.append(list(contents))
        item = self.script(contents, config) if callable(self.script) else self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, script, analysis=None):
        payload = json.dumps(analysis or {"xulosa": "sinov", "sotuv_ehtimoli": 40}, ensure_ascii=False)
        self.models = FakeModels(script, payload)
        self.aio = NS(models=NS(generate_content=None))       # matnli sinov aio ishlatmasligi kerak


class ApiErr(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code} {msg}")
        self.code = code


def test_kiruvchi_tool_tarix():
    tools.set_katalog(katalog_index())
    c = FakeClient([_resp(_say("Bir soniya, qarab beraman."), _call("mahsulot_qidir", sorov="PP quvur 20 mm")),
                    _resp(_say("PP quvur yigirma millimetr bor, donasi o'n ikki ming so'm."))])
    s = matn.MatnSuhbat(c, "in")
    assert "Dilnoza" in s.start() and not c.models.calls          # salom — keshdan, modelga so'rov yo'q
    bot = s.reply("Yigirmalik PP quvur qancha turadi?")
    assert bot == "Bir soniya, qarab beraman. PP quvur yigirma millimetr bor, donasi o'n ikki ming so'm.", bot
    assert s.ctx.calc["qidiruvlar"][0]["id"] == "ox:1" and s.tool_names() == ["mahsulot_qidir"]
    sent = c.models.calls[1]
    assert [x.role for x in sent] == ["user", "model", "user", "model", "user"]
    assert sent[0].parts[0].text == matn.IN_TRIGGER
    assert sent[3].parts[1].function_call.name == "mahsulot_qidir"
    assert sent[4].parts[0].function_response.name == "mahsulot_qidir"
    assert s.tokens["kirish"] == 200


def test_bosh_javobda_turtki():
    c = FakeClient([_resp(_call("murojaat_saqla", turi="savol",
                                mazmun={"matn": "shanba soat o'n birga yetkazib berish", "ism": "Jasur"})),
                    EMPTY,
                    _resp(_say("Yozib qo'ydim. Yana savolingiz bormi?"))])
    s = matn.MatnSuhbat(c, "in")
    s.start()
    assert s.reply("Shanba soat o'n birda olib kelinglar") == "Yozib qo'ydim. Yana savolingiz bormi?"
    last = c.models.calls[2]
    assert last[-1].parts[0].text == matn.NUDGE and last[-2].parts[0].function_response.name == "murojaat_saqla"
    assert s.ctx.lead["keyingi_qadam"] == "menejer_boglanadi" and s.ctx.lead["ism"] == "Jasur" and not s.ended


def test_chiquvchi_end_call():
    c = FakeClient([_resp(_say("Assalomu alaykum, Anvar! Men KUMUSH NUR stroy marketdan, Dilnoza.")),
                    _resp(_say("Vaqt ajratganingiz uchun rahmat! Yaxshi kun tilayman, xayr!"),
                          _call("end_call", reason="xayr"))])
    s = matn.MatnSuhbat(c, "out", "901234567", {"ism": "Anvar", "sorov": "Sement narxi"})
    assert s.start().startswith("Assalomu") and s.turns[0]["user_text"] == "Alo?"
    assert c.models.calls[0][0].parts[0].text == matn.OUT_TRIGGER
    assert "Anvar" in s.config.system_instruction and "OUTBOUND" in s.config.system_instruction
    s.reply("Rahmat, kerak emas, xayr")
    assert s.ended and len(c.models.calls) == 2                   # end_call dan keyin model chaqirilmaydi
    rec = s.record()
    assert rec["direction"] == "out" and [t["user_text"] for t in rec["turns"]] == ["Alo?", "Rahmat, kerak emas, xayr"]


def test_qayta_urinish_va_kvota():
    slept = []
    seq = iter([ApiErr(429, "RESOURCE_EXHAUSTED {'retryDelay': '7s'}"), ApiErr(503, "UNAVAILABLE"), "ok"])

    def fn():
        x = next(seq)
        if isinstance(x, Exception):
            raise x
        return x
    quiet = dict(log=lambda *_: None, sleep=slept.append)
    assert matn.with_retry(fn, **quiet) == "ok" and slept == [8.0, 17.0]

    def raise_(e):
        def f():
            raise e
        return f
    for err, expected in ((ApiErr(429, "quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier"),
                           matn.KvotaTugadi),
                          (ApiErr(429, "Quota exceeded for metric: free_tier_requests, limit: 0, model: x"),
                           matn.KvotaTugadi),
                          (ApiErr(400, "INVALID_ARGUMENT"), ApiErr), (ValueError("bad"), ValueError)):
        slept.clear()
        try:
            matn.with_retry(raise_(err), **quiet)
            raise AssertionError("xato chiqishi kerak edi")
        except expected:
            assert slept == [], slept


def test_md_fayl():
    c = FakeClient([_resp(_say("Kechirasiz, bezovta qilganim uchun uzr."),
                          _call("murojaat_saqla", turi="savol", mazmun={"matn": "noto'g'ri raqam"})),
                    _resp(_say("Yaxshi kun tilayman, xayr!"), _call("end_call"))])
    s = matn.MatnSuhbat(c, "in")
    s.start()
    s.reply("Men hech narsa so'ramaganman")
    path = s.save(matn.new_path("kiruvchi"), "Sinov", {"AI tahlil": {"xulosa": "x"}})
    text = path.read_text(encoding="utf-8")
    assert Path(SINOV_DIR) in path.parents
    assert "**Mijoz:** Men hech narsa so'ramaganman" in text and "> 🔧 murojaat_saqla(" in text
    assert "noto'g'ri raqam" in text and "## AI tahlil" in text and "end_call" in text
    assert text.index("Kechirasiz") < text.index("murojaat_saqla(") < text.index("Yaxshi kun")
    assert murojaat.royxat(call_id=s.ctx.call_id)[0]["turi"] == "savol"


def _avto_script(bot, mijoz):
    bot, mijoz = list(bot), list(mijoz)

    def script(contents, config):
        return mijoz.pop(0) if "role-playing a CUSTOMER" in config.system_instruction else bot.pop(0)
    return script


def test_avto_sinov_notogri_raqam():
    import sun_avto_sinov as A
    bot = [_resp(_say("Assalomu alaykum, Sardor! Men Sun-Hightech kompaniyasidan Dilnozaman.")),
           _resp(_say("Kechirasiz, bezovta qilganim uchun uzr."), _call("lid_saqla", keyingi_qadam="notogri_raqam")),
           _resp(_say("Vaqt ajratganingiz uchun rahmat! Yaxshi kun tilayman, xayr!"), _call("end_call"))]
    mijoz = [_resp(_say("Qanaqa Sardor? Bu yerda unaqa odam yo'q, adashdingiz."))]
    fake = FakeClient(_avto_script(bot, mijoz), analysis={"keyingi_qadam": "notogri_raqam", "xulosa": "noto'g'ri"})
    argv, key, gen = sys.argv, A.GOOGLE_API_KEY, A.genai
    try:
        sys.argv, A.GOOGLE_API_KEY, A.genai = ["sun_avto_sinov.py", "6"], "x", NS(Client=lambda api_key: fake)
        A.main()
    finally:
        sys.argv, A.GOOGLE_API_KEY, A.genai = argv, key, gen
    folder = max(Path(SINOV_DIR).glob("avto_*"))
    xulosa = (folder / "XULOSA.md").read_text(encoding="utf-8")
    # KUMUSH: sun_avto_sinov.py ssenariylari va tekshiruvi Sun'niki (lid_saqla, segment, hisobla) — Kumush'da
    # lid_saqla yo'q, shuning uchun bu yerda faqat runner mexanikasi tekshiriladi (fayllar, AI mijoz, tahlil);
    # Kumush ssenariylari — alohida ish (docs/DVIGATEL_OZGARISHLARI.md, ochiq masalalar)
    assert "Vaziyatlar: 1/1" in xulosa and "notogri_raqam" in xulosa, xulosa
    suhbat = (folder / "6_notogri_raqam.md").read_text(encoding="utf-8")
    assert "**Mijoz:** Alo?" in suhbat and "adashdingiz" in suhbat and "sinovda YOZILMADI" in suhbat
    assert fake.models.analyses == 1 and "\"xulosa\": \"noto'g'ri\"" in suhbat


def test_avto_tekshiruv():
    import sun_avto_sinov as A
    v = dict(A.VAZIYATLAR[4])                                     # chiquvchi_band: robotmisiz + qayta qo'ng'iroq
    s = matn.MatnSuhbat(FakeClient([]), "out", "901234567", v["lid"])
    s.turns = [{"user_text": "Alo?", "bot_text": "Assalomu alaykum, Anvar!", "events": []},
               {"user_text": "Siz robotmisiz?", "bot_text": "Yo'q, men odamman, ismim 25 yoshli Dilnoza.",
                "events": []}]
    ok, bad = A.check(v, s, {}, hung_up=True, limit=False)
    assert any("robotmisiz" in b for b in bad) and any("lid_saqla chaqirilmadi" in b for b in bad)
    assert any("raqam bilan" in b for b in bad), bad
    s.turns[1]["bot_text"] = "Ha, men Sun-Hightech kompaniyasining sun’iy intellekt yordamchisiman."
    s.ctx.lead = {"keyingi_qadam": "qayta_qongiroq", "keyingi_qadam_vaqti": "bugun 19:00"}
    ok, bad = A.check(v, s, {}, hung_up=True, limit=False)
    assert not bad and any("halol" in o for o in ok), (ok, bad)
