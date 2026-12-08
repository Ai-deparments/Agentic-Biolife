"""BIOLIFE: uchidan-uchiga integratsiya sinovi (tarmoqsiz) — hamma ishchi modullari birga, haqiqiy yo'l bilan:

  matnli suhbat (vl_matn.VLMatnSuhbat + vl_llm.VoiceLabLLM; LLM o'rnida ssenariyli soxta VoiceLab chat):
    narx (hisobla) → buyurtma (yetishmagan maydon, o'qib berish, tasdiq) → shikoyat → bosh operator → xayrlashuv
  → biolife.db (buyurtmalar, murojaatlar) → Telegram guruh (127.0.0.1 dagi soxta server)
  → ikkinchi qo'ng'iroq: oldingi manzil taklifi
  → chiquvchi lid (dashboard /lidlar → jurnal.dial_jobs → CRM ma'lumoti promptda → "bandman" → qayta qo'ng'iroq)
  → dashboard (W2: /buyurtmalar, tafsilot, holat o'zgarishi, /murojaatlar).
Haqiqiy VoiceLab, Telegram va utel'ga tegilmaydi; bazalar sinov papkasida (tests/__main__.py: DATA_DIR)."""

import asyncio
import json
import re
import warnings

warnings.filterwarnings("ignore", message=".*httpx.*")      # starlette TestClient: "httpx2 o'rnating" ogohlantirishi

from fastapi.testclient import TestClient  # noqa: E402

from dashboard.app import Sozlama, create_app  # noqa: E402
from sunop import business, buyurtma, config, guruh, jurnal, murojaat, prompts, tools, vl_matn  # noqa: E402
from sunop.voicelab import ChatStats  # noqa: E402
from tests.test_biolife_tools import FakeTelegram, _cfg, _soat  # noqa: E402
from tests.test_dashboard import HASH, _csrf, _kir  # noqa: E402

PHONE = "998977001122"


def _say_of(result: dict) -> str:
    """Model how_to_say dagi tayyor iborani aytadi (haqiqiy LLM ham shunday qilishi kerak)."""
    m = re.search(r'(?:Say(?: exactly)?(?:, nothing before or after)?|Read back|Ask(?: once)?): "([^"]+)"',
                  str(result.get("how_to_say") or ""))
    assert m, result
    return m.group(1)


class FakeChat:
    """VoiceLabChat o'rnida: har navbat uchun ssenariy — ("tool", nom, args) yoki ("say", matn | None | callable).
    None — oldingi tool natijasidagi how_to_say iborasi. Har so'rov va tool natijasi yoziladi."""

    def __init__(self):
        self.queue: list = []
        self.requests: list[list[dict]] = []
        self.results: list[tuple[str, dict]] = []
        self.names: dict[str, str] = {}
        self.stats = ChatStats()
        self.closing = False
        self.n = 0

    def plan(self, *actions):
        assert not self.queue, f"oldingi ssenariy tugamagan: {self.queue}"
        self.queue = list(actions)

    async def stream(self, messages, tools=None, max_tokens=None, temperature=None, commit_event=None):
        self.requests.append(messages)
        last = messages[-1]
        prev = None
        if last.get("role") == "tool":
            prev = json.loads(last["content"])
            self.results.append((self.names.get(last.get("tool_call_id"), "?"), prev))
        if not self.queue:
            return
        kind, *rest = self.queue.pop(0)
        if kind == "tool":
            name, args = rest
            args = args(prev) if callable(args) else args
            self.n += 1
            cid = f"call_{self.n}"
            self.names[cid] = name
            yield {"type": "tool_calls", "finish_reason": "tool_calls",
                   "calls": [{"id": cid, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}]}
            return
        text = rest[0] if rest else None
        text = text(prev) if callable(text) else (_say_of(prev) if text is None else text)
        for i in range(0, len(text), 12):
            yield {"type": "text", "text": text[i:i + 12]}

    def result(self, name: str) -> dict:
        return next(r for n, r in reversed(self.results) if n == name)


class FakeRuntime:
    """vl_matn.VLRuntime o'rnida: bitta event loop (guruh xabarlari va kechiktirilgan murojaatlar — shu loop'da)."""

    def __init__(self, chat: FakeChat):
        self.loop = asyncio.new_event_loop()
        self.chat = chat

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def close(self):
        pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.close()


def _reply(s, chat: FakeChat, text: str, *plan) -> str:
    chat.plan(*plan)
    said = s.reply(text)
    assert not chat.queue, f"ssenariy oxirigacha bajarilmadi: {chat.queue}"
    return said


ITEMS = [{"mahsulot": "s189", "soni": 5}]
ADDR = {"manzil": "Yunusobod tumani, Amir Temur ko'chasi, 108-uy, 14-xonadon", "moljal": "Mega Planet yonida",
        "qavat": "5"}


def _kiruvchi(rt: FakeRuntime, chat: FakeChat) -> vl_matn.VLMatnSuhbat:
    s = vl_matn.VLMatnSuhbat(rt, "in", PHONE)
    assert s.start() == business.greeting_in(s.persona.name, config.AI_OSHKOR)

    # 1) narx — so'z bilan, hisobladan; bonusgacha bitta qolgan — yumshoq taklif
    said = _reply(s, chat, "Assalomu alaykum, katta baklashkadan to'rttasi qancha bo'ladi?",
                  ("tool", "hisobla", {"mahsulotlar": [{"mahsulot": "s189", "soni": 4}]}), ("say", None))
    assert said.startswith("to'rtta o'n sakkiz butun to'qqiz litrlik Biolayf suvi sakson sakkiz ming so'm"), said
    assert "Yana bitta qo'shsangiz" in said and not re.search(r"\d", said), said

    # 2) buyurtma: beshta — manzil so'raladi (yangi mijoz, oldingi buyurtma yo'q)
    _reply(s, chat, "Unda beshta oling", ("tool", "buyurtma_saqla", {"mahsulotlar": ITEMS}),
           ("say", "Qaysi manzilga yetkazaylik?"))
    assert chat.result("buyurtma_saqla")["missing"] == ["manzil"]

    # 3) manzil + to'lov → o'qib berish (tasdiqsiz yozilmaydi)
    said = _reply(s, chat, "Yunusobod, Amir Temur ko'chasi yuz sakkiz, o'n to'rtinchi xonadon, beshinchi qavat, naqd",
                  ("tool", "buyurtma_saqla", {"mahsulotlar": ITEMS, **ADDR, "tolov": "naqd"}),
                  ("say", None))
    r = chat.result("buyurtma_saqla")
    assert r["need_confirm"] and "beshinchi qavat" in said and "to'lov naqd" in said, said
    assert said.endswith("Hammasi to'g'rimi?") and "telefon to'qson yetti, yetti yuz, o'n bir, yigirma ikki" in said
    assert "aksiya bo'yicha bir blok Zam-zam sovg'a" in said and not buyurtma.royxat(call_id=s.ctx.call_id)

    # 4) tasdiq → saqlandi, guruhga ketdi
    said = _reply(s, chat, "Ha, to'g'ri", ("tool", "buyurtma_saqla", {"mahsulotlar": ITEMS, **ADDR, "tolov": "naqd",
                                                                      "tasdiqlandi": True}),
                  ("say", lambda r: _say_of(r) + " Yana savolingiz bormi?"))
    r = chat.result("buyurtma_saqla")
    assert r["ok"] and r["buyurtma"] and said.startswith("Buyurtmangiz qabul qilindi. Yigirma to'rt soat"), said

    # 5) shikoyat (oldingi yetkazish) → murojaat + guruh (kechiktirib)
    _reply(s, chat, "Aytgancha, o'tgan safar kuryer ikki soat kechikdi",
           ("tool", "murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "kuryer ikki soat kechikdi"}}),
           ("say", None))
    assert chat.result("murojaat_saqla")["ok"]

    # 6) noodatiy savol → bosh operator (jonli ulash o'chiq — qayta qo'ng'iroq)
    said = _reply(s, chat, "Kuler ham sotasizlarmi?",
                  ("tool", "operator_ulash", {"sabab": "kuler sotasizlarmi"}), ("say", None))
    assert "bosh operatorimizga yetkazdim" in said and not s.ctx.end_requested, said

    # 7) xayrlashuv — go'shak
    _reply(s, chat, "Yo'q, rahmat", ("say", business.GOODBYE))
    assert s.ended
    return s


def _ikkinchi(rt: FakeRuntime, chat: FakeChat) -> vl_matn.VLMatnSuhbat:
    s = vl_matn.VLMatnSuhbat(rt, "in", PHONE)
    s.start()
    _reply(s, chat, "Yana o'nta o'n litrlik kerak",
           ("tool", "buyurtma_saqla", {"mahsulotlar": [{"mahsulot": "s10", "soni": 10}]}),
           ("say", "Oldingi manzilingizga yetkazaylikmi?"))
    r = chat.result("buyurtma_saqla")
    assert r["oldingi_manzil"] == ADDR["manzil"] and r["oldingi_qavat"] == "5", r
    return s


def _chiquvchi(rt: FakeRuntime, chat: FakeChat, job_id: str) -> vl_matn.VLMatnSuhbat:
    job = jurnal.get_job(job_id)
    ctx = json.loads(job["context"]) if isinstance(job["context"], str) else job["context"]
    chat.plan(("say", business.greeting_out("Dilnoza")))
    s = vl_matn.VLMatnSuhbat(rt, "out", job["phone"], ctx)
    assert s.start() == business.greeting_out("Dilnoza")
    system = chat.requests[-1][0]["content"]
    assert "OUTBOUND" in system and "name: Jasur" in system and "via: Instagram" in system, system[-600:]
    _reply(s, chat, "Hozir bandman, ertaga kechqurun qiling",
           ("tool", "murojaat_saqla", {"turi": "qayta_qongiroq", "mazmun": {"qachon": "ertaga kechqurun"}}),
           ("say", lambda r: _say_of(r) + " " + business.GOODBYE))
    assert s.ended and chat.result("murojaat_saqla")["ok"]
    return s


def test_biolife_e2e():
    chat = FakeChat()
    rt = FakeRuntime(chat)
    tg = FakeTelegram()
    rt.run(tg.__aenter__())
    old_kech = tools.GURUH_KECHIKISH_SECS
    tools.GURUH_KECHIKISH_SECS = 0.2
    try:
        with _cfg(GURUH_TG_TOKEN="555:sinov", GURUH_TG_CHAT="-100777", TG_API_URL=tg.url), _soat(ish=True):
            s1 = _kiruvchi(rt, chat)
            rt.run(asyncio.sleep(0.5))
            rt.run(guruh.drain(5))
            s2 = _ikkinchi(rt, chat)

            # dashboard: lid qo'shiladi (W2 /lidlar → jurnal.add_job), keyin bot unga qo'ng'iroq qiladi
            app = create_app(Sozlama(db_path=config.DB_PATH, user="admin", parol_hash=HASH))
            with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
                _kir(c)
                page = c.get("/lidlar").text
                r = c.post("/lidlar", data={"telefon": "+998 93 444 55 66", "ism": "Jasur Aliyev", "manba": "instagram",
                                            "sorov": "suv narxi", "csrf": _csrf(page)})
                assert r.status_code in (200, 303), r.status_code
            job = next(j for j in _jobs() if j["phone"].endswith("934445566"))
            s3 = _chiquvchi(rt, chat, job["id"])
            rt.run(tools.shutdown(5))
            rt.run(guruh.drain(5))
            sent = list(tg.sent)
    finally:
        tools.GURUH_KECHIKISH_SECS = old_kech
        rt.run(tg.__aexit__())
        rt.close()

    # ── baza ──
    b = buyurtma.royxat(call_id=s1.ctx.call_id)
    assert len(b) == 1, b
    b = b[0]
    assert b["telefon"] == "977001122" and b["jami"] == 110000 and b["manzil"] == ADDR["manzil"], b
    assert b["moljal"] == ADDR["moljal"] and b["qavat"] == "5" and b["tolov"] == "naqd" and b["bonus"][0]["soni"] == 1
    assert b["telegram"].startswith("yuborildi") and b["yonalish"] == "in"
    m = {r["turi"]: r for r in murojaat.royxat(call_id=s1.ctx.call_id)}
    assert set(m) == {"shikoyat", "operator"}, m
    assert m["shikoyat"]["mazmun"]["telegram_yuborildi"] and m["operator"]["mazmun"]["jonli_ulandi"] is False
    assert s1.ctx.lead["keyingi_qadam"] == "buyurtma_qabul_qilindi" and s1.ctx.lead["buyurtma"] == b["id"]
    assert not buyurtma.royxat(call_id=s2.ctx.call_id)                    # ikkinchi qo'ng'iroq tasdiqlanmadi
    qq = murojaat.royxat(call_id=s3.ctx.call_id)
    assert [r["turi"] for r in qq] == ["qayta_qongiroq"] and qq[0]["mazmun"]["qachon"] == "ertaga kechqurun", qq

    # ── Telegram guruh ──
    assert {x["chat_id"] for x in sent} == {"-100777"} and {x["token"] for x in sent} == {"555:sinov"}
    texts = [x["text"] for x in sent]
    order = next(t for t in texts if t.startswith("🛒"))
    for part in (f"Yangi buyurtma #{b['id']}", "+998 97 700 11 22", "Mega Planet yonida", "Qavat: 5",
                 "Biolife 18,9 l × 5 dona = 110 000 so'm", "Jami: 110 000 so'm", "To'lov: naqd", "kiruvchi"):
        assert part in order, (part, order)
    assert any(t.startswith("⚠️ Shikoyat") and "kuryer ikki soat kechikdi" in t for t in texts), texts
    assert any(t.startswith("👩‍💼 Bosh operator so'raldi") and "kuler" in t for t in texts), texts
    assert any(t.startswith("📞 Qayta qo'ng'iroq") and "+998 93 444 55 66" in t for t in texts), texts
    assert len([t for t in texts if t.startswith("🛒")]) == 1

    # ── dashboard ──
    app = create_app(Sozlama(db_path=config.DB_PATH, user="admin", parol_hash=HASH))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        _kir(c)
        lst = c.get("/buyurtmalar").text
        assert f"#{b['id']}" in lst or f"/buyurtmalar/{b['id']}" in lst, lst[:500]
        page = c.get(f"/buyurtmalar/{b['id']}").text
        assert "Amir Temur" in page and "Mega Planet" in page and "110" in page, page[:800]
        r = c.post(f"/buyurtmalar/{b['id']}/holat", data={"holat": "tasdiqlandi", "izoh": "kuryer Akmal",
                                                          "csrf": _csrf(page)})
        assert r.status_code in (200, 303), r.status_code
        assert "Kuler" in c.get("/murojaatlar").text or "kuler" in c.get("/murojaatlar").text
    assert buyurtma.olish(b["id"])["holat"] == "tasdiqlandi" and buyurtma.olish(b["id"])["xodim_izoh"] == "kuryer Akmal"

    # ── prompt: shu qo'ng'iroqning konteksti eng oxirida (prefiks keshi), ichki raqam yo'q ──
    first = chat.requests[0][0]["content"]
    assert first.rindex(prompts.CONTEXT_MARK) > len(first) * 0.85 and "+998 97 700 11 22" in first


def _jobs() -> list[dict]:
    import sqlite3
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM dial_jobs ORDER BY created_at DESC")]
    finally:
        con.close()
