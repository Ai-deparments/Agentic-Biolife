"""live.py: soxta Gemini sessiya va soxta AudioSocket bilan to'liq qo'ng'iroq (kiruvchi va chiquvchi):
salom, tool'lar (BIOLIFE: hisobla, murojaat_saqla), xayrlashuvda go'shak, jurnal, fonda tahlil."""

import asyncio
import json
from types import SimpleNamespace as NS

from sunop import jurnal, live, murojaat, tahlil, tools
from sunop.audiosocket import KIND_AUDIO, CallInfo, packet, parse_call_info


class FakeWriter:
    def __init__(self):
        self.buf = bytearray()
        self.closed = False

    def write(self, b):
        self.buf += b

    async def drain(self):
        pass

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass

    def get_extra_info(self, _):
        return None


def _content(user="", bot="", audio=False, done=False):
    parts = [NS(inline_data=NS(data=b"\x10\x00" * 2400))] if audio else []
    return NS(tool_call=None, server_content=NS(
        interrupted=False, model_turn=NS(parts=parts) if parts else None,
        input_transcription=NS(text=user) if user else None, output_transcription=NS(text=bot) if bot else None,
        turn_complete=done))


def _tool(name, args):
    return NS(tool_call=NS(function_calls=[NS(name=name, args=args, id=name)]), server_content=None)


class FakeSession:
    def __init__(self, script):
        self.script = script
        self.client_content = []
        self.tool_responses = []
        self.audio_in = 0
        self.ev_tool = asyncio.Event()
        self.ev_say = asyncio.Event()

    async def send_client_content(self, turns, turn_complete):
        self.client_content.append((turns[0].role, turns[0].parts[0].text, turn_complete))
        if turn_complete:
            self.ev_say.set()

    async def send_realtime_input(self, audio=None, audio_stream_end=None):
        self.audio_in += 1

    async def send_tool_response(self, function_responses):
        self.tool_responses += [json.loads(r.response["result"]) for r in function_responses]
        self.ev_tool.set()

    async def receive(self):
        for item in self.script:
            if item in ("TOOL", "SAY"):
                ev = self.ev_tool if item == "TOOL" else self.ev_say
                await asyncio.wait_for(ev.wait(), 10)
                ev.clear()
                continue
            await asyncio.sleep(0.03)
            yield item
        self.script = []
        await asyncio.sleep(3600)


class FakeClient:
    def __init__(self, session):
        self.session, self.configs = session, []
        client = self

        class _Conn:
            async def __aenter__(self):
                return client.session

            async def __aexit__(self, *a):
                return False

        def connect(model, config):
            client.configs.append(config)
            return _Conn()

        async def generate_content(model, contents, config):
            return NS(text=json.dumps({"xulosa": "PP quvur narxini so'radi, yetkazib berish so'rovi yozildi",
                                       "mavzu": "narx", "natija": "murojaat_yozildi", "ism": "Anvarjon",
                                       "keyingi_qadam": "dokonga_keladi", "til": "uz", "sotuv_ehtimoli": 75,
                                       "qiziqish": "issiq"}))

        self.aio = NS(live=NS(connect=connect), models=NS(generate_content=generate_content))


def _reader(frames=40):
    r = asyncio.StreamReader()
    for i in range(frames):
        r.feed_data(packet(KIND_AUDIO, (b"\x00\x20" if i % 2 else b"\x00\x00") * 160))
    return r


GOODBYE = _content(bot="Vaqt ajratganingiz uchun rahmat! Yaxshi kun tilayman, xayr!", audio=True, done=True)


async def _run(info, script, call_id):
    session = FakeSession(script)
    client = FakeClient(session)
    writer = FakeWriter()
    call = live.LiveCall(client, _reader(), writer, call_id, info)
    await asyncio.wait_for(call.run(), 30)
    await asyncio.gather(*list(tahlil._background), return_exceptions=True)
    return session, client, writer


def test_call_info():
    assert parse_call_info("out|931112233|42|abc") == CallInfo("out", "931112233", 42, "abc")
    assert parse_call_info("in|+998901234567||") == CallInfo("in", "+998901234567", None, "")
    assert parse_call_info("998901234567") == CallInfo("in", "998901234567")


def test_kiruvchi_qongiroq():
    script = [
        _content(user="Assalomu alaykum, suv buyurtma qilmoqchiman", bot="Albatta.", audio=True),
        _content(done=True),
        _tool("hisobla", {"mahsulotlar": [{"mahsulot": "s189", "soni": 5}]}), "TOOL",
        _content(bot="Beshta o'n sakkiz butun to'qqiz litrlik bir yuz o'n ming so'm bo'ladi.", audio=True, done=True),
        _tool("boom", {}), "TOOL",
        _tool("murojaat_saqla", {"turi": "savol", "mazmun": {"matn": "yetkazib berish", "ism": "Anvar"}}), "TOOL",
        GOODBYE,
    ]
    real = live.handle_tool_call

    async def flaky(name, args, ctx):
        if name == "boom":
            raise IndexError("sinov")
        return await real(name, args, ctx)

    live.handle_tool_call = flaky
    try:
        session, client, writer = asyncio.run(_run(CallInfo("in", "998901234567"), script, "11111111-aaaa"))
    finally:
        live.handle_tool_call = real
    assert session.tool_responses[1]["ok"] is False and "error" in session.tool_responses[1]
    # salom keshi yo'q — bot salomni o'zi aytdi (SYSTEM ko'rsatmasi)
    assert session.client_content[0][0] == "user" and "salomni ayt" in session.client_content[0][1]
    assert "INBOUND" in client.configs[0].system_instruction.parts[0].text
    assert session.tool_responses[0]["jami_som"] == 110000 and session.tool_responses[2]["ok"]
    assert writer.buf.count(bytes([KIND_AUDIO])) > 10 and session.audio_in > 0
    rec = jurnal.get_call("11111111-aaaa")
    assert rec["status"] == "tugadi" and len(rec["turns"]) >= 3 and rec["direction"] == "in"
    assert rec["lead_data"]["keyingi_qadam"] == "qayta_qongiroq" and rec["calc"]["hisoblar"][0]["jami"] == 110000
    assert murojaat.royxat(call_id="11111111-aaaa")[0]["turi"] == "savol"
    assert rec["odoo_status"] == "odoo_yoq"                              # sinovda Odoo sozlanmagan
    assert rec["analysis"]["lid"]["mavzu"] == "narx" and rec["analysis"]["lid"]["ism"] == "Anvar"   # bot ustun


def test_chiquvchi_qongiroq_mijoz_jim():
    job = jurnal.add_job("931119999", "Bobur", 42, {"ism": "Bobur", "sorov": "Suv narxi"})
    script = ["SAY", _content(bot="Assalomu alaykum, Bobur! Men Biolayf kompaniyasidan, Dilnoza.",
                              audio=True, done=True),
              _content(user="Keyinroq qiling", done=False),
              _tool("murojaat_saqla", {"turi": "qayta_qongiroq", "mazmun": {"matn": "ertaga qo'ng'iroq qiling",
                                                                "qachon": "ertaga"}}), "TOOL",
              GOODBYE]
    session, client, _ = asyncio.run(_run(CallInfo("out", "931119999", 42, job), script, "22222222-bbbb"))
    prompt = client.configs[0].system_instruction.parts[0].text
    assert "OUTBOUND" in prompt and "name: Bobur" in prompt and "Suv narxi" in prompt
    assert any("OPENER" in c[1] for c in session.client_content)          # mijoz jim — bot o'zi boshladi
    rec = jurnal.get_call("22222222-bbbb")
    assert rec["direction"] == "out" and rec["lead_id"] == 42 and rec["job_id"] == job
    assert jurnal.call_by_job(job)["id"] == "22222222-bbbb"


def test_sigterm_bilan_toxtash():
    import os
    import signal

    if os.name != "posix":                               # Windows'da SIGTERM jarayonni darhol o'ldiradi
        return

    jurnal.start_call("osilgan-1", "in", "998900000001", None, "", "Dilnoza")
    with jurnal.connect() as con:                       # 1 soat oldin boshlangan, tugallanmagan qo'ng'iroq
        con.execute("UPDATE calls SET started_at='2020-01-01T00:00:00+05:00', lead_data='{\"ism\": \"A\"}' "
                    "WHERE id='osilgan-1'")

    async def main():
        task = asyncio.create_task(live.serve(FakeClient(FakeSession([])), "127.0.0.1", 0, drain_secs=2))
        await asyncio.sleep(0.3)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, 10)

    asyncio.run(main())
    rec = jurnal.get_call("osilgan-1")
    # recover_stuck_calls: servis to'xtagan payt "jarayonda" qolgan qo'ng'iroq "xato"/"uzildi" bo'lib yopiladi
    # (Windows'da bu sinov o'tkazib yuboriladi — faqat Linux serverida ishlaydi)
    assert rec["status"] == "xato" and rec["ended_by"] == "uzildi"
    assert rec["odoo_status"] in ("kutmoqda", "odoo_yoq")   # lid ma'lumoti Odoo'ga ketadi (Odoo sozlanmagan bo'lsa — odoo_yoq)
