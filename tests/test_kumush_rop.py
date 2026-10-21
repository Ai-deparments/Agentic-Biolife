"""ROP (savdo bo'limi rahbari, AI agent — QURILISH_REJASI §5) — soxta VoiceLab va soxta Asterisk bilan (tests/test_vl.py
harness'i), haqiqiy vaqtda to'liq qo'ng'iroq:

  mijoz "rahbaringizni chaqiring" → operator LLM rop_ulash chaqiradi → LLM'ning keyingi raundi YO'Q: operator ovozida
  o'tkazish iborasi (keshdan) → pauza → ROP salomi ROP ovozida (ishga tushishda keshga yozilgan) → keyingi gaplarga
  ROP system prompti bilan javob, ROP ovozida (Lola), suhbat tarixi saqlangan → xayrlashuv, go'shak;
  jurnal metrics.rop, murojaat(rop) bazada."""

import asyncio
import json
import uuid

from aiohttp import web

from sunop import business, jurnal, murojaat, tools
from sunop.prompts import ROP_MARK
from tests import test_vl as V
from tests.test_kumush_tools import katalog_index

RAHBAR, KASSIR = 1870, 1980
V.FREQ_TEXT.update({RAHBAR: "rahbaringizni chaqiring", KASSIR: "kassir menga qo'pol gapirdi"})
ROP_ANSWER = "Kompaniya nomidan uzr so'rayman. Qaysi do'konimizda shunday bo'ldi?"
VOICES = {"uz": [("voice_UZ1", "Gulnoza"), ("voice_UZ2", "Lola")], "ru": [("voice_RU1", "Olga")],
          "en": [("voice_EN1", "Olga")]}


class RopMock(V.Mock):
    """VoiceLab dublyori: ovozlar katalogida Lola bor; "rahbar" — rop_ulash tool'i; ROP prompti bilan — ROP javobi."""

    async def voices(self, request):
        lang = request.query.get("language")
        langs = [lang] if lang else list(VOICES)
        return web.json_response({"data": [{"id": i, "display_name": n, "language": la}
                                           for la in langs for i, n in VOICES.get(la, [])]})

    async def chat(self, request):
        body = await request.json()
        if body.get("stream") is False:
            if body.get("max_tokens") == 1:
                return web.json_response({"id": "p", "choices": [{"message": {"role": "assistant", "content": "ok"},
                                                                    "finish_reason": "stop"}],
                                          "usage": {"prompt_tokens": 100}})
            self.analysis += 1
            a = {"xulosa": "Mijoz kassirdan shikoyat qildi, ROP'ga ulandi.", "mavzu": "shikoyat",
                 "natija": "rop_ulandi", "keyingi_qadam": "rop", "til": "uz"}
            return web.json_response({"id": "a", "choices": [{"message": {"role": "assistant",
                                                                          "content": json.dumps(a)}}]})
        self.bodies.append(body)
        msgs = body["messages"]
        last = msgs[-1]
        user = (last.get("content") or "").split("\n[CALL MEMORY")[0].lower()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)

        def ev(delta=None, finish=None):
            return ("data: " + json.dumps({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]},
                                          ensure_ascii=False) + "\n\n").encode()

        await asyncio.sleep(0.25)
        if last["role"] == "user" and "rahbar" in user:
            await resp.write(ev({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_r", "type": "function",
                                 "function": {"name": "rop_ulash", "arguments": ""}}]}))
            await resp.write(ev({"tool_calls": [{"index": 0, "function": {
                "arguments": '{"sabab": "mijoz rahbarni so\'radi"}'}}]}))
            await resp.write(ev(finish="tool_calls"))
        else:
            if "xayr" in user:
                text = business.GOODBYE
            elif ROP_MARK in msgs[0]["content"]:
                text = ROP_ANSWER
            else:
                text = V.ANSWER
            for i in range(0, len(text), 6):
                await resp.write(ev({"content": text[i:i + 6]}))
                await asyncio.sleep(0.01)
            await resp.write(ev(finish="stop"))
        await resp.write(b"data: [DONE]\n\n")
        return resp


def test_rop_persona_almashadi():
    out = {}
    mock = RopMock()

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        script = [V.sil(2.6), V.tone(440, 1.0), V.sil(4.5), V.tone(RAHBAR, 1.2), V.sil(7.5), V.tone(KASSIR, 1.2),
                  V.sil(5.0), V.tone(880, 1.0), V.sil(8.0)]
        got, hung = await V.fake_asterisk(port, cid, script, info="in|998900000031||")
        await asyncio.sleep(0.5)
        greet, transfer = business.rop_greeting("uz"), business.ROP_TRANSFER_TEXTS["uz"]
        # TTS kesh boshqa sinovlar bilan umumiy (VL_CACHE_DIR) — ovoz kalitlari keshdan ham tekshiriladi
        out.update(cid=cid, hung=hung, bodies=list(mock.bodies), tts=list(mock.tts_reqs),
                   rec=jurnal.get_call(cid) or {}, rop_voice=stack.voice_rop.voice,
                   transfer_main=stack.tts.cached(transfer, "uz"), greet_rop=stack.tts_rop.cached(greet, "uz"),
                   keys_differ=stack.tts_rop._path(greet, "uz") != stack.tts._path(greet, "uz"),
                   answer_rop=all(stack.tts_rop.cached(p, "uz") for p in V.vl_call.split_like_llm(ROP_ANSWER)))

    tools.set_katalog(katalog_index())
    asyncio.run(V._with_operator(run, mock))
    assert out["hung"], "xayrlashuvdan keyin go'shak qo'yilmadi"
    assert out["rop_voice"] == "voice_UZ2", out["rop_voice"]                  # VL_TTS_VOICE_ROP=Lola
    bots = [t["bot_text"] for t in out["rec"].get("turns") or []]
    transfer, greet = business.ROP_TRANSFER_TEXTS["uz"], business.rop_greeting("uz")
    i_t = next((i for i, b in enumerate(bots) if transfer in b), None)
    i_g = next((i for i, b in enumerate(bots) if b == greet), None)
    i_a = next((i for i, b in enumerate(bots) if b == ROP_ANSWER), None)
    assert None not in (i_t, i_g, i_a) and i_t < i_g < i_a, bots
    assert business.GOODBYE in bots[-1], bots
    # rop_ulash'dan keyin LLM'ning keyingi raundi yo'q (o'tkazish iborasini dvigatel aytadi)
    assert not any(b["messages"][-1]["role"] == "tool" for b in out["bodies"]), "rop_ulash'dan keyin LLM raundi"
    # ROP javobi — ROP prompti bilan, operator suhbati tarixi saqlangan
    rop_body = next(b for b in out["bodies"] if "kassir" in (b["messages"][-1].get("content") or ""))
    sysmsg, contents = rop_body["messages"][0]["content"], [m.get("content") or "" for m in rop_body["messages"]]
    assert ROP_MARK in sysmsg and "INBOUND" not in sysmsg
    assert "uyimga quyosh panel kerak" in contents and transfer in contents and greet in contents, contents
    assert "[SYSTEM: Mijoz savdo bo'limi rahbariga ulandi.]" in contents
    first_body = out["bodies"][0]["messages"][0]["content"]
    assert ROP_MARK not in first_body and "INBOUND" in first_body
    # ovozlar: o'tkazish iborasi — operator (Gulnoza), ROP salomi va javobi — ROP (Lola)
    by_text = {}
    for text, voice, lang in out["tts"]:
        by_text.setdefault(text, set()).add(voice)
    assert "voice_UZ2" not in by_text.get(transfer, set()) and out["transfer_main"], by_text.get(transfer)
    assert out["greet_rop"] and out["keys_differ"], out                       # ishga tushishda ROP ovozi keshiga
    rop_pieces = [t for t in by_text if t in ROP_ANSWER]
    assert all(by_text[t] == {"voice_UZ2"} for t in rop_pieces), {t: by_text[t] for t in rop_pieces}
    assert out["answer_rop"], "ROP javobi ROP ovozida sintez qilinmagan"
    # jurnal va dashboard
    assert (out["rec"].get("metrics") or {}).get("rop") is True, out["rec"].get("metrics")
    assert (out["rec"].get("lead_data") or {}).get("keyingi_qadam") == "rop", out["rec"].get("lead_data")
    rows = murojaat.royxat(call_id=out["cid"])
    assert [r["turi"] for r in rows] == ["rop"] and "rahbar" in rows[0]["mazmun"]["sabab"], rows


# ── _rop_handoff / _finish birlik sinovlari (deterministik, tarmoqsiz) ──
class _Player:
    def is_audible(self, t):
        return False


class _LLM:
    def __init__(self):
        self.system, self.texts = "", []

    def add_user_text(self, t):
        self.texts.append(t)


def _bare_call():
    """VoiceLabCall'ning _rop_handoff ishlatadigan qismi (ulanishsiz)."""
    from types import SimpleNamespace
    c = object.__new__(V.vl_call.VoiceLabCall)
    c.player, c.active, c.utt, c.closing, c.turns = _Player(), None, None, False, [{"bot_text": "o'tkazish"}]
    c.ctx = tools.ToolContext(call_id="rop-unit", phone="998900000032")
    c.ctx.handoff = "rop"
    c.llm, c.language, c.call_id, c.tag = _LLM(), "uz", "rop-unit", "rop-unit"
    c.info = SimpleNamespace(phone="998900000032")
    c.stack = SimpleNamespace(tts=SimpleNamespace(cached=lambda t, lang="uz": True, last_backend="kesh"),
                              tts_rop=None, voice_rop=None)
    c.rop, c.rop_started, c.rop_persona, c.last_activity = False, False, None, 0.0
    c.responses, c.hangup_scheduled = set(), False
    c.started_resps = []
    c._start = lambda resp: c.started_resps.append(resp)
    c.log = lambda msg: None
    return c


def test_rop_salomi_shovqindan_keyin_ham():
    """Pauzada qisqa shovqin (60 ms ovoz self.utt ni ochadi, keyin _drop_utt tashlaydi) — ROP salomi baribir aytiladi
    (aks holda IDLE_TIMEOUT gacha jimlik); haqiqiy gap (yangi javob yoki yangi turn) bo'lsa — salom aytilmaydi."""
    async def scenario(kind):
        c = _bare_call()
        task = asyncio.create_task(c._rop_handoff())
        await asyncio.sleep(0.1)
        c.utt = object()                                  # mijoz tomonda ovoz boshlandi (VAD)
        await asyncio.sleep(0.8)                          # pauza (0.2 + ROP_PAUZA_SECS 0.3) o'tdi, utt hali ochiq
        c.utt = None                                      # VL_END_SILENCE_MS dan keyin: shovqin tashlandi / gap tugadi
        if kind == "gap":
            c.active = object()                           # haqiqiy gap — mijoz javobi boshlandi
        elif kind == "turn":
            c.turns.append({"user_text": "kassir", "bot_text": "uzr"})
        await asyncio.wait_for(task, 5)
        return c

    c = asyncio.run(scenario("shovqin"))
    assert c.rop and V.vl_call.ROP_TRIGGER in c.llm.texts and ROP_MARK in c.llm.system
    assert [r.fixed for r in c.started_resps] == [business.rop_greeting("uz")], c.started_resps
    assert c.started_resps[0].greeting
    for kind in ("gap", "turn"):
        c = asyncio.run(scenario(kind))
        assert c.rop and not c.started_resps, kind


def test_otkazish_iborasi_eshitilmasa_persona_almashmaydi():
    """rop_ulash bajarilgan javob mijoz gapni davom ettirgani uchun ovozsiz bekor bo'ldi ("davom"): yangi ovozga
    o'tilmaydi (mijoz "ulayman" ni eshitmagan), handoff belgisi qaytariladi — keyingi rop_ulash to'liq ishlaydi."""
    from sunop.vl_llm import Turn

    async def run():
        c = _bare_call()
        resp = V.vl_call.Response("user", turn=Turn())
        resp.cancelled_by = "davom"
        await c._finish(resp)
        return c

    c = asyncio.run(run())
    assert c.ctx.handoff == "" and not c.rop_started and not c.rop
    r = json.loads(asyncio.run(tools.handle_tool_call("rop_ulash", {"sabab": "rahbar"}, c.ctx)))
    assert r.get("handoff") == "rop" and not r.get("already"), r


def test_rop_keshi_alohida_papkada():
    """ROP keshi tozalashi operator ovozining qutqaruv/xayrlashuv fayllarini o'chirmaydi: alohida papka, o'z
    saqlanadigan iboralari (ROP salomlari)."""
    import os
    from types import SimpleNamespace
    fake = SimpleNamespace(voice_id_for=lambda text, lang="uz": "v_rop", spliced=set())
    rc = V.vl_call._RopCache(fake, cache_dir=os.path.join(V.vl_call.VL_CACHE_DIR, "rop"))
    main = V.vl_call.TTSCache(SimpleNamespace(voice_id_for=lambda text, lang="uz": "v_main", spliced=set()))
    assert os.path.dirname(rc._path("salom")) != os.path.dirname(main._path("salom"))
    assert rc.keep_phrases() == V.vl_call.rop_phrases() and business.rop_greeting("uz") in rc.keep_phrases()
    keep = main.keep_phrases()
    assert V.vl_call.RESCUE_TEXTS["uz"].split(".")[0] in " ".join(keep) and business.rop_greeting("uz") in keep
    # ROP keshi to'lib tozalansa ham asosiy papkadagi fayl joyida
    os.makedirs(rc.dir, exist_ok=True)
    os.makedirs(main.dir, exist_ok=True)
    guard = os.path.join(main.dir, "zzz_asosiy_sinov.pcm")
    with open(guard, "wb") as f:
        f.write(b"\0" * 64)
    junk = os.path.join(rc.dir, "eski.pcm")
    with open(junk, "wb") as f:
        f.write(b"\0" * 2048)
    rc.max_bytes = 1
    rc.enforce_limit()
    assert os.path.exists(guard) and not os.path.exists(junk)
    os.unlink(guard)


def test_rop_ovozi_faqat_rop_personasi_bolsa():
    """Sun'ga ko'chirilganda (personas.ROP yo'q) ikkinchi ovoz umuman yaratilmaydi: ishga tushish Sun'dagidek (C4)."""
    old = V.vl_call._personas.ROP
    V.vl_call._personas.ROP = None
    try:
        st = V.vl_call.VoiceLabStack()
        assert st.voice_rop is None and st.tts_rop is None
    finally:
        V.vl_call._personas.ROP = old
    st = V.vl_call.VoiceLabStack()
    assert isinstance(st.tts_rop, V.vl_call._RopCache) and st.tts_rop.dir.endswith("rop")
