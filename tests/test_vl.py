"""VoiceLab operatori (vl_call.py): soxta VoiceLab serveri (LLM SSE, realtime STT/TTS WebSocket) va soxta Asterisk
(AudioSocket 8 kHz) bilan haqiqiy vaqtda to'liq qo'ng'iroqlar. Mijoz ovozi o'rniga ton: chastota → matn (soxta STT).

  - kiruvchi: salom keshdan darhol, savol → javob (oldindan javob), tool (KUMUSH: mahsulot_qidir), xayrlashuvdan keyin go'shak, jurnal,
    fonda tahlil (VoiceLab LLM, Gemini'siz);
  - mijoz pauza qilib gapni davom ettirdi — oldindan javob tashlandi, javob butun gapga;
  - mijoz bot gapini bo'ldi — bot to'xtadi; bot gapirayotganda qisqa "ha" — e'tiborsiz;
  - LLM javobi o'rtasida uzildi — aytilgan joyidan davom; TTS jumla o'rtasida uzildi — qolgani aytildi;
  - liniya uzildi → 30 daqiqa ichida qayta qo'ng'iroq: "aloqa uzilib qolgan edi" va oldingi suhbat;
  - VoiceLab ishlamay qoldi (LLM 502): 1-xatoda "eshitmadim", 2-xatoda uzr + qayta qo'ng'iroq (lid), go'shak;
  - chiquvchi: mijoz jim — OPENER bilan bot o'zi boshlaydi.
"""

import asyncio
import json
import os
import socket
import time
import uuid

import numpy as np
from aiohttp import web

from sunop import business, jurnal, tahlil, tools, vl_call, xotira
from sunop.audiosocket import KIND_AUDIO, KIND_HANGUP, KIND_UUID, packet, read_packet
from sunop.config import CALLS_DIR, VOICELAB_API_KEY
from tests.test_kumush_tools import katalog_index      # KUMUSH: sinov katalogi (§1 snapshot)

PORT = int(os.environ.get("SUN_SINOV_VL_PORT", "0"))
ANSWER = "Albatta, uyingiz uchun stansiya tanlab beramiz. Qaysi viloyatdansiz?"
AFTER_TOOL = "PP quvur yigirma millimetr bor, donasi o'n ikki ming so'm. Yana nima kerak bo'ladi sizga?"
OPENER = "Assalomu alaykum, Sun-Hightech kompaniyasidan qo'ng'iroq qilyapman, so'rovingiz bo'yicha."
LONG = " ".join(["Bu juda uzun javob bo'lib, mijoz uni bo'lishi kerak."] * 6)
FREQ_TEXT = {440: "uyimga quyosh panel kerak", 550: "toshkent viloyatidanman", 660: "oyiga to'rt million to'layman",
             880: "rahmat xayr", 990: "uzun gapirib bering", 770: "sekin javob bering", 1210: "tez uzun gapiring",
             1320: "Здравствуйте, хочу солнечные панели на дом", 1430: "Hello, I want solar panels for my house",
             1540: "menejer raqamini ayting", 1650: "alo eshityapsizmi", 1760: "Да, да"}
PHONE_LEAK = "Menejer raqami to'qson bir, bir yuz yigirma uch, qirq besh, oltmish yetti. Qo'ng'iroq qiling."
RU_ANSWER = "Конечно, подберём станцию для вашего дома. Из какого вы города?"
EN_ANSWER = "Sure, we will pick a station for your house. Which city are you from?"


def tone(freq, secs, rate=8000, amp=6000, lead=0.0):
    t = np.arange(int(rate * secs)) / rate
    x = (np.sin(2 * np.pi * freq * t) * amp).astype(np.int16)
    return (np.zeros(int(rate * lead), np.int16).tobytes() if lead else b"") + x.tobytes()


def sil(secs):
    return bytes(int(8000 * secs) * 2)


def classify(pcm: bytes, rate=16000):
    x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], np.int16).astype(np.float32)
    if x.size < rate // 10 or float(np.sqrt(np.mean(x * x))) < 200:
        return None
    spec = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    f = float(np.argmax(spec)) * rate / x.size
    best = min(FREQ_TEXT, key=lambda k: abs(k - f))
    return FREQ_TEXT[best] if abs(best - f) < 40 else None


class Mock:
    def __init__(self):
        self.bodies, self.analysis = [], 0
        self.llm_cut_next, self.llm_fail, self.tts_cut_next = 0, False, 0
        self.tts_texts = []
        self.tts_reqs = []                                      # (matn, voice_id, til)
        self.stt_langs = []                                     # STT "start" dagi til

    async def chat(self, request):
        assert request.headers.get("Authorization") == f"Bearer {VOICELAB_API_KEY}"
        body = await request.json()
        if self.llm_fail:
            return web.Response(status=502, text="<html>502 Bad Gateway</html>", content_type="text/html")
        if body.get("stream") is False and body.get("max_tokens") == 1:   # startup probe / prime (1 token)
            return web.json_response({"id": "p", "choices": [{"message": {"role": "assistant", "content": "ok"},
                                                                "finish_reason": "stop"}],
                                      "usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 90}}})
        if body.get("stream") is False:                        # qo'ng'iroqdan keyingi tahlil (JSON)
            self.analysis += 1
            a = {"xulosa": "Mijoz uyiga stansiya so'radi.", "segment": "B2C", "keyingi_qadam": "obyektga_chiqish",
                 "sotuv_ehtimoli": 70, "qiziqish": "issiq"}
            return web.json_response({"id": "a", "choices": [{"message": {
                "role": "assistant", "content": "```json\n" + json.dumps(a) + "\n```"}, "finish_reason": "stop"}]})
        self.bodies.append(body)
        msgs = body["messages"]
        last = msgs[-1]
        user = (last.get("content") or "").split("\n[CALL MEMORY")[0].lower()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "X-LLM-Request-ID": "llm_sinov"})
        await resp.prepare(request)

        def ev(delta=None, finish=None):
            return ("data: " + json.dumps({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]},
                                          ensure_ascii=False) + "\n\n").encode()

        await asyncio.sleep(1.5 if "sekin" in user else 0.25)  # birinchi token ~0,25 s ("sekin" — bot o'ylaydi)
        if last["role"] == "user" and "million" in user:
            await resp.write(ev({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_h", "type": "function",
                                 "function": {"name": "mahsulot_qidir", "arguments": ""}}]}))
            await resp.write(ev({"tool_calls": [{"index": 0, "function": {
                "arguments": '{"sorov": "PP quvur 20 mm"}'}}]}))
            await resp.write(ev(finish="tool_calls"))
        else:
            if last["role"] == "tool":
                text = AFTER_TOOL
            elif "continue from exactly where it stopped" in user:
                said = msgs[-2].get("content") or ""
                text = ANSWER[len(said):] if said and ANSWER.startswith(said) else ANSWER
            elif "opener" in user:
                text = OPENER
            elif "xayr" in user:
                text = business.GOODBYE
            elif "здравствуйте" in user:
                text = RU_ANSWER
            elif "hello" in user:
                text = EN_ANSWER
            elif "raqamini" in user:
                text = PHONE_LEAK
            elif "да, да" in user:
                text = ANSWER
            elif "uzun" in user:
                text = LONG
            else:
                text = ANSWER
            pieces = [text[i:i + 6] for i in range(0, len(text), 6)]
            delay = 0.12 if ("uzun" in user and "tez" not in user) else 0.01   # "uzun" — oqim sekin (bo'lish paytida)
            cut = self.llm_cut_next > 0
            if cut:
                self.llm_cut_next -= 1
            for i, p in enumerate(pieces):
                if cut and i == 4:
                    return resp                                 # [DONE] siz — oqim o'rtasida uzildi
                await resp.write(ev({"content": p}))
                await asyncio.sleep(delay)
            await resp.write(ev(finish="stop"))
        await resp.write(b"data: [DONE]\n\n")
        return resp

    async def models(self, request):
        return web.json_response({"object": "list", "data": [{"id": "aisha-comet", "object": "model"}]})

    async def voices(self, request):
        lang = request.query.get("language")
        if not lang:                                    # butun katalog (hamma til)
            return web.json_response({"data": [self._voice(x) for x in ("uz", "ru", "en")]})
        return web.json_response({"data": [self._voice(lang)]})

    @staticmethod
    def _voice(lang: str) -> dict:
        return {"id": f"voice_{lang.upper()}1", "display_name": "Gulnoza" if lang == "uz" else "Olga",
                "language": lang}

    async def stt(self, request):
        assert request.headers.get("xvl-api-key") == VOICELAB_API_KEY
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"event": "ready", "audio_format": "pcm_s16le", "sample_rate": 16000, "channels": 1})
        buf, started = bytearray(), False
        async for msg in ws:
            if msg.type.name == "BINARY":
                if started:
                    buf += msg.data
                continue
            obj = json.loads(msg.data)
            if obj.get("type") == "start":
                assert obj["word_timestamps"] is True and obj["sample_rate"] == 16000
                self.stt_langs.append(obj["language"])
                buf, started = bytearray(), True
            elif obj.get("type") == "commit":
                started = False
                await asyncio.sleep(0.15)
                text = classify(bytes(buf))
                if text is None:
                    await ws.send_json({"event": "error", "code": "no_speech_detected", "message": "jim"})
                else:
                    await ws.send_json({"event": "final", "text": text, "language": "uz", "segments": []})
            elif obj.get("action") == "interrupt":
                started = False
                await ws.send_json({"event": "interrupted"})
        return ws

    async def tts(self, request):
        assert request.headers.get("xvl-api-key") == VOICELAB_API_KEY
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"event": "ready", "format": "pcm_s16le", "sample_rate": 24000, "channels": 1})
        msg = await ws.receive()
        if msg.type.name != "TEXT":
            return ws
        obj = json.loads(msg.data)
        self.tts_texts.append(obj["text"])
        self.tts_reqs.append((obj["text"], obj["voice_id"], obj["language"]))
        await asyncio.sleep(0.12)
        pcm = tone(300, min(2.0, 0.035 * len(obj["text"])), 24000, lead=0.1)
        third = (len(pcm) // 3) & ~1
        cut = self.tts_cut_next > 0
        if cut:
            self.tts_cut_next -= 1
        for n, part in enumerate((pcm[:third], pcm[third:2 * third], pcm[2 * third:])):
            if cut and n == 1:
                await ws.close()                                # jumla o'rtasida uzildi
                return ws
            await ws.send_bytes(part)
            await asyncio.sleep(0.02)
        await ws.send_json({"event": "done", "duration_ms": len(pcm) // 48})
        async for _ in ws:
            pass
        return ws


async def start_mock(mock: Mock):
    app = web.Application()
    app.router.add_post("/v1/chat/completions", mock.chat)
    app.router.add_get("/v1/models", mock.models)
    app.router.add_get("/v1/voices", mock.voices)
    app.router.add_get("/v1/stt/stream", mock.stt)
    app.router.add_get("/v1/tts/stream", mock.tts)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    return runner


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def fake_asterisk(port, call_id, script, wait_hangup=True, info="in|998901234567||"):
    """Soxta Asterisk: UUID, keyin skript (20 ms kadrlar, real vaqt). Qaytaradi: bot ovozi kelgan paytlar, go'shak."""
    os.makedirs(CALLS_DIR, exist_ok=True)
    with open(os.path.join(CALLS_DIR, call_id), "w") as f:
        f.write(info)
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(packet(KIND_UUID, uuid.UUID(call_id).bytes))
    got, hung = [], asyncio.Event()
    t0 = time.perf_counter()

    async def rx():
        try:
            while True:
                kind, payload = await read_packet(reader)
                if kind == KIND_AUDIO and np.abs(np.frombuffer(payload, np.int16)).max(initial=0) > 300:
                    got.append(time.perf_counter() - t0)
                elif kind == KIND_HANGUP:
                    hung.set()
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            hung.set()

    rx_task = asyncio.create_task(rx())
    audio = b"".join(script)
    n = 0
    for i in range(0, len(audio), 320):
        try:
            writer.write(packet(KIND_AUDIO, audio[i:i + 320].ljust(320, b"\0")))
            n += 1
            await writer.drain()
        except ConnectionError:
            # KUMUSH: bot go'shak qo'yib ulanishni yopdi — rx() KIND_HANGUP ni o'qishidan oldin yozish uzilishi mumkin
            # (Windows'da ConnectionResetError): bu ham go'shak (sinovdagi poyga, dvigatel xatosi emas)
            hung.set()
            break
        await asyncio.sleep(max(0.0, t0 + n * 0.02 - time.perf_counter()))
        if hung.is_set():
            break
    if wait_hangup:
        try:
            await asyncio.wait_for(hung.wait(), 12)
        except asyncio.TimeoutError:
            pass
    else:
        writer.write(packet(KIND_HANGUP))
        await writer.drain()
    rx_task.cancel()
    writer.close()
    return got, hung.is_set()


async def _with_operator(fn, mock: Mock | None = None):
    mock = mock or Mock()
    tools.set_katalog(katalog_index())                         # KUMUSH: tool sinov katalogidan javob beradi
    runner = await start_mock(mock)
    stack = vl_call.VoiceLabStack()
    try:
        assert await vl_call.prepare(stack), "ovoz tayyor emas"
        port = _free_port()
        server = await asyncio.start_server(lambda r, w: vl_call.handle_connection(stack, r, w), "127.0.0.1", port)
        try:
            return await fn(port, mock, stack)
        finally:
            server.close()
            await asyncio.sleep(0.2)
            if tahlil._background:
                await asyncio.wait(set(tahlil._background), timeout=10)
    finally:
        await stack.close()
        await runner.cleanup()


def _user_texts(bodies):
    return [(b["messages"][-1].get("content") or "").split("\n[CALL MEMORY")[0] for b in bodies
            if b["messages"][-1]["role"] == "user"]


def test_inbound_full_call():
    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        # salom (~2 s) → savol → pauza → hisob (tool) → xayr
        script = [sil(2.6), tone(440, 1.2), sil(5.0), tone(660, 1.2), sil(6.0), tone(880, 1.0), sil(8.0)]
        got, hung = await fake_asterisk(port, cid, script, info="in|998900000001||")
        return cid, got, hung

    cid, got, hung = asyncio.run(_with_operator(run))
    assert got and got[0] < 0.6, f"salom kechikdi: {got[:1]}"
    q1_end = 2.6 + 1.2
    after = [g for g in got if g > q1_end + 0.05]
    lat = after[0] - q1_end
    assert 0.5 <= lat <= 1.6, f"javob kechikishi {lat:.2f} s"
    assert hung, "xayrlashuvdan keyin go'shak qo'yilmadi"
    rec = jurnal.get_call(cid) or {}
    turns = rec.get("turns") or []
    assert turns and turns[0]["bot_text"] == vl_call.greeting_text(vl_call.ALL_PERSONAS[0]), turns[:1]
    assert any(t["user_text"] == "uyimga quyosh panel kerak" and t["bot_text"] == ANSWER for t in turns), turns
    assert any(t["user_text"] == "oyiga to'rt million to'layman" and t["bot_text"] == AFTER_TOOL for t in turns), turns
    assert any(business.GOODBYE in t["bot_text"] for t in turns), turns
    assert (rec.get("calc") or {}).get("qidiruvlar"), "mahsulot_qidir natijasi jurnalda yo'q"


def test_inbound_turns_and_tools():
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        await fake_asterisk(port, cid, [sil(2.6), tone(660, 1.2), sil(6.0), tone(880, 1.0), sil(8.0)],
                            info="in|998900000002||")
        out["bodies"] = list(mock.bodies)

    mock = Mock()
    asyncio.run(_with_operator(run, mock))
    out["analysis"] = mock.analysis                             # fonda: qo'ng'iroqdan keyin
    texts = _user_texts(out["bodies"])
    assert "oyiga to'rt million to'layman" in texts, texts
    tool_rounds = [b for b in out["bodies"] if b["messages"][-1]["role"] == "tool"]
    assert tool_rounds and '"topildi"' in tool_rounds[0]["messages"][-1]["content"], "mahsulot_qidir bajarilmadi"
    assert out["analysis"] >= 1, "tahlil VoiceLab'da bo'lmadi"
    assert all("[SYSTEM: Mijoz qo'ng'iroq qildi.]" == b["messages"][1]["content"] for b in out["bodies"]
               if len(b["messages"]) > 2), "tarix boshida qo'ng'iroq belgisi yo'q"


def test_pause_then_continue():
    """Mijoz 0,35 s to'xtab gapni davom ettirdi: pauzadagi oldindan javob tashlanadi, javob butun gapga beriladi."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        got, _ = await fake_asterisk(port, cid, [sil(2.6), tone(440, 1.0), sil(0.35), tone(550, 1.0), sil(4.0)],
                                     wait_hangup=False, info="in|998900000003||")
        await asyncio.sleep(1.0)
        out["bodies"] = list(mock.bodies)
        out["got"] = got
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []

    asyncio.run(_with_operator(run))
    texts = _user_texts(out["bodies"])
    assert texts and texts[-1] == "uyimga quyosh panel kerak toshkent viloyatidanman", texts
    # oldindan javobning ovozi chiqmadi: birinchi gap tugagan joydan ikkinchisi tugaguncha bot jim; bitta javob
    q1_end, q2_end = 3.6, 3.6 + 0.35 + 1.0
    assert not [g for g in out["got"] if q1_end + 0.1 < g < q2_end], "tashlangan oldindan javob eshitildi"
    assert [t["user_text"] for t in out["turns"] if t["user_text"]] == [
        "uyimga quyosh panel kerak toshkent viloyatidanman"], out["turns"]


def test_barge_in_and_short_backchannel():
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        # uzun javob boshlanadi; 1,5 s dan keyin mijoz qisqa "ha" (0,2 s) — e'tiborsiz; keyin 1 s gapiradi — bo'ladi
        script = [sil(2.6), tone(990, 1.0), sil(2.2), tone(550, 0.2), sil(1.0), tone(550, 1.0), sil(4.0)]
        got, _ = await fake_asterisk(port, cid, script, wait_hangup=False, info="in|998900000004||")
        await asyncio.sleep(1.0)
        out["got"] = got
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []
        out["bodies"] = list(mock.bodies)

    asyncio.run(_with_operator(run))
    texts = _user_texts(out["bodies"])
    assert texts[0] == "uzun gapirib bering" and texts[-1] == "toshkent viloyatidanman", texts
    assert len(texts) == 2, f"qisqa 'ha' javobsiz qolishi kerak edi: {texts}"
    hist = out["bodies"][-1]["messages"]
    long_said = [m for m in hist if m["role"] == "assistant" and m["content"].startswith("Bu juda uzun")]
    assert long_said and len(long_said[0]["content"]) < len(LONG), "bo'lingan javob tarixda to'liq qolgan"
    long_turn = [t["bot_text"] for t in out["turns"] if t["user_text"] == "uzun gapirib bering"]
    assert long_turn and long_turn[0].endswith("[bo'lindi]"), long_turn


def test_llm_and_tts_resume():
    out = {}
    mock = Mock()

    async def run(port, mock, stack):
        mock.llm_cut_next = 1
        cid = str(uuid.uuid4())
        await fake_asterisk(port, cid, [sil(2.6), tone(440, 1.0), sil(5.0)], wait_hangup=False,
                            info="in|998900000005||")
        await asyncio.sleep(0.5)
        out["bodies"] = list(mock.bodies)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []
        mock.tts_cut_next = 1
        n0 = stack.voice.resumed
        pcm = b"".join([c async for c in stack.tts.synthesize("Ertaga soat o'n beshda mutaxassis boradi.")])
        out["tts"] = (stack.voice.resumed - n0, len(pcm), stack.tts.cached("Ertaga soat o'n beshda mutaxassis boradi."))

    asyncio.run(_with_operator(run, mock))
    bodies = out["bodies"]
    assert any(b["messages"][-1]["content"].startswith("[SYSTEM: the connection dropped") for b in bodies), \
        "uzilgan javob davom ettirilmadi"
    answer = [t["bot_text"] for t in out["turns"] if t["user_text"] == "uyimga quyosh panel kerak"]
    assert answer == [ANSWER], f"javob uzilgan joyidan to'liq davom etmadi: {answer}"
    resumed, size, cached = out["tts"]
    assert resumed == 1 and size > 24000 * 2 * 0.5 and not cached, out["tts"]


def test_memory_restore_after_drop():
    out = {}

    async def run(port, mock, stack):
        c1, c2 = str(uuid.uuid4()), str(uuid.uuid4())
        await fake_asterisk(port, c1, [sil(2.6), tone(660, 1.2), sil(6.0)], wait_hangup=False,
                            info="in|998905556677||")
        await asyncio.sleep(1.0)
        n0 = len(mock.bodies)
        await fake_asterisk(port, c2, [sil(4.0), tone(550, 1.0), sil(4.0)], wait_hangup=False,
                            info="in|998905556677||")
        await asyncio.sleep(1.0)
        out["bodies2"] = mock.bodies[n0:]
        out["tts"] = list(mock.tts_texts)
        out["c2"] = c2

    asyncio.run(_with_operator(run))
    b = out["bodies2"][0]["messages"]
    assert "RESTORED CALL" in b[0]["content"], "tiklash ko'rsatmasi yo'q"
    contents = [m.get("content") or "" for m in b]
    assert "oyiga to'rt million to'layman" in contents, "oldingi suhbat tiklanmadi"
    assert xotira.RESUME_GREETING in contents, "uzilish salomi tarixda yo'q"
    assert any("tool_call_id" in m for m in b), "oldingi tool natijasi (mahsulot_qidir) tiklanmadi"


def test_rescue_when_voicelab_fails():
    out = {}
    mock = Mock()

    async def run(port, mock, stack):
        mock.llm_fail = True
        cid = str(uuid.uuid4())
        got, hung = await fake_asterisk(port, cid, [sil(2.6), tone(440, 1.0), sil(5.0), tone(550, 1.0), sil(10.0)],
                                        info="in|998901112233||")
        out["hung"] = hung
        mock.llm_fail = False
        await asyncio.sleep(0.5)
        out["rec"] = jurnal.get_call(cid) or {}

    asyncio.run(_with_operator(run, mock))
    assert out["hung"], "qutqaruvdan keyin go'shak qo'yilmadi"
    bots = [t["bot_text"] for t in out["rec"].get("turns") or []]
    assert vl_call.INFRA_FAIL_TEXTS["uz"] in bots and vl_call.RESCUE_TEXT in bots, bots
    lead = out["rec"].get("lead_data") or {}
    assert lead.get("keyingi_qadam") == "qayta_qongiroq" and "texnik nosozlik" in lead.get("izoh", ""), lead
    assert out["rec"].get("status") == "xato" and (out["rec"].get("metrics") or {}).get("rescued"), out["rec"]


def test_outbound_opener():
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        got, _ = await fake_asterisk(port, cid, [sil(5.0)], wait_hangup=False, info="out|998901234567||")
        await asyncio.sleep(0.5)
        out["got"] = got
        out["bodies"] = list(mock.bodies)

    asyncio.run(_with_operator(run))
    assert not out["bodies"], "OPENER keshdan bo'lishi kerak — LLM chaqirilmasin"
    assert out["got"] and 2.4 <= out["got"][0] <= 3.6, f"chiquvchida bot o'z vaqtida boshlamadi: {out['got'][:1]}"


def test_text_chat_voicelab():
    """sun_chat.py / sun_avto_sinov.py (OPERATOR=voicelab): matnli suhbat VoiceLab LLM bilan, tool'lar, tahlil."""
    import threading

    from sunop.vl_matn import VLMatnSuhbat, VLMijoz, VLRuntime

    mock = Mock()
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    holder = {}

    def serve():
        asyncio.set_event_loop(loop)
        holder["runner"] = loop.run_until_complete(start_mock(mock))
        ready.set()
        loop.run_forever()

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    assert ready.wait(10)
    tools.set_katalog(katalog_index())
    rt = VLRuntime()
    try:
        s = VLMatnSuhbat(rt, "in", "998900000009")
        hello = s.start()
        a1 = s.reply("oyiga to'rt million to'layman")
        a2 = s.reply("rahmat xayr")
        analysis = s.analyze()
        m = VLMijoz(rt, "Sen mijozsan.", outbound=False)
        said = m.reply("Assalomu alaykum!")
    finally:
        rt.close()
        asyncio.run_coroutine_threadsafe(holder["runner"].cleanup(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        th.join(5)
    assert hello.startswith("Assalomu alaykum") and a1 == AFTER_TOOL and a2 == business.GOODBYE, (hello, a1, a2)
    assert s.ended and s.ctx.calc.get("qidiruvlar") and "mahsulot_qidir" in s.tool_names(), s.tool_names()
    assert analysis and analysis["sotuv_ehtimoli"] == 70 and said == ANSWER, (analysis, said)


def test_barge_in_after_generation():
    """Javob to'liq yozilgan (tez), ovozi hali chalinayotganda mijoz bo'ldi: tarix va jurnalda faqat eshitilgani."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        script = [sil(2.6), tone(1210, 1.0), sil(3.0), tone(550, 1.0), sil(4.0)]
        await fake_asterisk(port, cid, script, wait_hangup=False, info="in|998900000011||")
        await asyncio.sleep(1.0)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []
        out["bodies"] = list(mock.bodies)

    asyncio.run(_with_operator(run))
    long_turn = [t["bot_text"] for t in out["turns"] if t["user_text"] == "tez uzun gapiring"]
    assert long_turn and long_turn[0].endswith("[bo'lindi]") and len(long_turn[0]) < len(LONG), long_turn
    hist = out["bodies"][-1]["messages"]
    said = [m["content"] for m in hist if m["role"] == "assistant" and m["content"].startswith("Bu juda uzun")]
    assert said and len(said[0]) < len(LONG), said


def test_answer_right_after_bot_stops():
    """Mijoz bot gapi tugashi bilan (aks-sado oralig'ida, 0,1 s keyin) javob berdi — javob tashlanmaydi."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        greet = vl_call.greeting_text(vl_call.ALL_PERSONAS[0])
        secs = min(2.0, 0.035 * len(greet)) + 0.1               # soxta TTS salom davomiyligi
        await fake_asterisk(port, cid, [sil(secs + 0.1), tone(440, 1.0), sil(4.0)], wait_hangup=False,
                            info="in|998900000012||")
        await asyncio.sleep(1.0)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []

    asyncio.run(_with_operator(run))
    assert any(t["user_text"] == "uyimga quyosh panel kerak" and t["bot_text"] == ANSWER for t in out["turns"]), \
        out["turns"]


def test_user_continues_while_bot_thinks():
    """Bot hali javob bermagan (o'ylayapti) — mijoz gapini davom ettirdi: bitta javob, butun gapga."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        await fake_asterisk(port, cid, [sil(2.6), tone(770, 1.0), sil(0.75), tone(550, 1.0), sil(5.0)],
                            wait_hangup=False, info="in|998900000013||")
        await asyncio.sleep(1.0)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []

    asyncio.run(_with_operator(run))
    users = [t["user_text"] for t in out["turns"] if t["user_text"]]
    assert users == ["sekin javob bering toshkent viloyatidanman"], out["turns"]
    assert len(out["turns"]) == 2, f"ortiqcha javob: {out['turns']}"


def test_interrupted_goodbye_still_hangs_up():
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        t0 = time.perf_counter()
        _, hung = await fake_asterisk(port, cid, [sil(2.6), tone(880, 1.0), sil(1.3), tone(550, 1.0), sil(6.0)],
                                      info="in|998900000014||")
        out["hung"], out["secs"] = hung, time.perf_counter() - t0

    asyncio.run(_with_operator(run))
    assert out["hung"] and out["secs"] < 14, out


def test_three_languages():
    """O'zbekcha → ruscha → inglizcha: har javob o'z tilining ovozida, STT keyingi gapni yangi tilda taniydi
    (bu yerda almashish uchun 1 gap yetarli qilib qo'yilgan; 2 gap qoidasi — test_language_switch_rule)."""
    out = {}
    vl_call.VL_LANG_SWITCH_SENTENCES = 1

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        script = [sil(2.6), tone(440, 1.0), sil(4.5), tone(1320, 1.2), sil(5.0), tone(1430, 1.2), sil(5.0),
                  tone(1430, 1.2), sil(4.0)]                    # oxirgisi — inglizcha rejimda tanib olinadi
        await fake_asterisk(port, cid, script, wait_hangup=False, info="in|998900000021||")
        await asyncio.sleep(1.0)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []
        out["tts"] = list(mock.tts_reqs)
        out["stt"] = list(mock.stt_langs)

    try:
        asyncio.run(_with_operator(run))
    finally:
        vl_call.VL_LANG_SWITCH_SENTENCES = 2
    bots = [t["bot_text"] for t in out["turns"]]
    assert ANSWER in bots and RU_ANSWER in bots and EN_ANSWER in bots, bots
    by_text = {}
    for text, voice, lang in out["tts"]:
        by_text.setdefault(text, (voice, lang))
    ru = [v for t, v in by_text.items() if t in RU_ANSWER]
    en = [v for t, v in by_text.items() if t in EN_ANSWER]
    uz = [v for t, v in by_text.items() if t in ANSWER]
    assert ru and all(v == ("voice_RU1", "ru") for v in ru), ru
    assert en and all(v == ("voice_EN1", "en") for v in en), en
    assert all(v == ("voice_UZ1", "uz") for v in uz), uz      # (o'zbekcha javob oldingi sinovdan keshda bo'lishi mumkin)
    # gap o'sha paytdagi suhbat tilida taniladi: uz, uz, ru (inglizcha gap — hali rus rejimida), en
    assert out["stt"][:2] == ["uz", "uz"] and "ru" in out["stt"] and out["stt"][-1] == "en", out["stt"]


def test_language_detection():
    from sunop.nutq import detect_language as d
    cases = {"Ha.": "uz", "Toshkentdan": "uz", "Oyiga to'rt million so'm to'layman.": "uz",
             "Оига тоьрт миллион соьм тоьлайман.": "uz", "Ёьк, керак емас.": "uz",
             "Net, spasibo.": "ru", "Нет, спасибо.": "ru", "Плачу примерно четыре миллиона в месяц.": "ru",
             "Yes.": "en", "No, thank you.": "en", "From Tashkent.": "en", "I pay about four million a month": "en"}
    bad = {t: d(t) for t, want in cases.items() if d(t) != want}
    assert not bad, bad
    assert d("12345", "ru") == "ru" and d("Ok", "en") == "en"       # noaniq — suhbat tili qoladi


def test_uzbek_voice_for_russian():
    """VL_TTS_VOICE_RU=Gulnoza: ruscha katalogda yo'q — butun katalogdan topiladi (o'zbekcha ovoz ruscha o'qiydi).
    Berilmasa — avvalgidek ruscha katalogdagi ovoz."""
    from sunop import voicelab

    async def run():
        mock = Mock()
        runner = await start_mock(mock)
        try:
            vl = voicelab.VoiceLab()
            tts = voicelab.VoiceLabTTS(vl, voice="Gulnoza", voice_ru="Gulnoza", voice_en="", pool=0)
            assert await tts.start(), tts.start_error
            got = (tts.voice, tts.voice_ru, tts.voice_en)
            await tts.close()
            tts2 = voicelab.VoiceLabTTS(vl, voice="Gulnoza", voice_ru="", voice_en="", pool=0)
            assert await tts2.start(), tts2.start_error
            got2 = (tts2.voice, tts2.voice_ru, tts2.voice_en)
            await tts2.close()
            await vl.close()
            return got, got2
        finally:
            await runner.cleanup()

    got, got2 = asyncio.run(run())
    assert got == ("voice_UZ1", "voice_UZ1", "voice_EN1"), got
    assert got2 == ("voice_UZ1", "voice_RU1", "voice_EN1"), got2


def test_language_switch_rule():
    """POYDEVOR 9.3: til faqat mijozning ketma-ket 2 ta TO'LIQ gapidan keyin almashadi; "Да, да" almashtirmaydi;
    botning o'z javobi tilni boshqarmaydi (ruscha javob ovozi ruscha, lekin STT hali o'zbekcha)."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        # uz → "Да, да" (qisqa, almashmaydi) → ru to'liq (1) → ru to'liq (2 → almashadi) → keyingi gap ru rejimida
        script = [sil(2.6), tone(440, 1.0), sil(4.0), tone(1760, 0.8), sil(4.0), tone(1320, 1.2), sil(5.0),
                  tone(1320, 1.2), sil(5.0), tone(1320, 1.2), sil(4.0)]
        await fake_asterisk(port, cid, script, wait_hangup=False, info="in|998900000022||")
        await asyncio.sleep(1.0)
        out["stt"] = list(mock.stt_langs)
        out["tts"] = list(mock.tts_reqs)
        out["rec"] = jurnal.get_call(cid) or {}

    asyncio.run(_with_operator(run))
    stt = out["stt"]
    assert stt[:4] == ["uz", "uz", "uz", "uz"] and stt[-1] == "ru", stt
    bots = [t["bot_text"] for t in out["rec"].get("turns") or []]
    assert bots.count(RU_ANSWER) == 3 and ANSWER in bots, bots       # ruscha javob til almashmasa ham ruscha
    assert out["rec"].get("lang") == "ru" and (out["rec"].get("metrics") or {}).get("lang_switches") == 1, out["rec"]


def test_noise_while_bot_thinks_keeps_answer():
    """Bot o'ylayotganda (javob hali aytilmagan) 80 ms chertish bo'ldi — javob yo'qolmaydi (POYDEVOR 4.7 hold:
    faqat haqiqiy gap javobni tashlaydi)."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        await fake_asterisk(port, cid, [sil(2.6), tone(770, 1.0), sil(0.9), tone(550, 0.08), sil(5.0)],
                            wait_hangup=False, info="in|998900000023||")
        await asyncio.sleep(1.0)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []

    asyncio.run(_with_operator(run))
    # LLM sekin (1,5 s) — dvigatel "Bir soniya." aytgan bo'lishi mumkin; muhimi javob yo'qolmagan va bitta
    assert any(t["user_text"] == "sekin javob bering" and t["bot_text"].endswith(ANSWER) for t in out["turns"]),         out["turns"]
    assert len(out["turns"]) == 2, out["turns"]


def test_greeting_shortcut_and_number_guard():
    """"Alo, eshityapsizmi?" — LLM'siz keshdagi "Ha, eshitaman."; model to'qigan telefon raqami aytilmaydi (guard)."""
    out = {}

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        await fake_asterisk(port, cid, [sil(2.6), tone(1650, 0.8), sil(3.0), tone(1540, 1.0), sil(5.0)],
                            wait_hangup=False, info="in|998900000024||")
        await asyncio.sleep(1.0)
        out["turns"] = (jurnal.get_call(cid) or {}).get("turns") or []
        out["bodies"] = list(mock.bodies)
        out["metrics"] = (jurnal.get_call(cid) or {}).get("metrics") or {}

    asyncio.run(_with_operator(run))
    from sunop.guards import GREETING_REPLIES, NUMBER_GUARD_TEXTS
    assert any(t["user_text"] == "alo eshityapsizmi" and t["bot_text"] == GREETING_REPLIES["uz"]
               for t in out["turns"]), out["turns"]
    assert "alo eshityapsizmi" not in _user_texts(out["bodies"]), "salom LLM'ga ketdi"
    guard = [t["bot_text"] for t in out["turns"] if t["user_text"] == "menejer raqamini ayting"]
    assert guard and guard[0] == NUMBER_GUARD_TEXTS["uz"], guard
    assert "to'qson bir" not in " ".join(t["bot_text"] for t in out["turns"])
    assert out["metrics"].get("guard_drops", 0) >= 1, out["metrics"]


def test_startup_rescue_mode():
    """POYDEVOR 3.4: ishga tushishda LLM o'tmasa — port baribir ochiladi (QUTQARUV REJIMI): har qo'ng'iroq keshdagi
    uzr + callback + go'shak; VoiceLab tiklangach startup_check qayta o'tadi."""
    out = {}
    mock = Mock()

    async def run(port, mock, stack):
        mock.llm_fail = True
        reason = await vl_call.startup_check(stack)
        assert reason and "LLM" in reason, reason
        assert vl_call.rescue_cached(stack), "uzr gaplari keshda bo'lishi kerak"
        stack.start_failed = reason
        assert not stack.healthy
        cid = str(uuid.uuid4())
        t0 = time.perf_counter()
        got, hung = await fake_asterisk(port, cid, [sil(8.0)], info="in|998901112244||")
        out["hung"], out["secs"], out["got"] = hung, time.perf_counter() - t0, got
        await asyncio.sleep(0.5)
        out["rec"] = jurnal.get_call(cid) or {}
        mock.llm_fail = False
        out["again"] = await vl_call.startup_check(stack)

    asyncio.run(_with_operator(run, mock))
    assert out["hung"] and out["got"] and out["got"][0] < 1.0, (out["hung"], out["got"][:1])
    bots = [t["bot_text"] for t in out["rec"].get("turns") or []]
    assert bots == [vl_call.RESCUE_TEXT], bots
    lead = out["rec"].get("lead_data") or {}
    assert lead.get("keyingi_qadam") == "qayta_qongiroq" and out["rec"].get("status") == "xato", out["rec"]
    assert out["again"] == "", out["again"]
