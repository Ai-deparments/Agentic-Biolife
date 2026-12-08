"""BIOLIFE: bosh operatorga jonli ulash — haqiqiy telefon dvigateli (vl_call) soxta VoiceLab va soxta Asterisk bilan
(tests/test_vl.py yordamchilari): operator_ulash → o'tkazish iborasi KESHDAN, LLM'ning qo'shimcha raundi yo'q →
bot go'shak qo'yadi → {CALLS_DIR}/<uuid>.next da bosh operator raqami (dialplan TryExec + Dial uchun, QURILISH §6)."""

import asyncio
import json
import os
import uuid

from aiohttp import web

from sunop import business, config, jurnal, murojaat, vl_call
from tests import test_vl as T
from tests.test_biolife_tools import _cfg, _soat


class UlashMock(T.Mock):
    """"menejer raqamini ayting" (1540 Hz) → LLM operator_ulash tool'ini chaqiradi."""

    async def chat(self, request):
        body = await request.json()
        msgs = body.get("messages") or []
        last = msgs[-1] if msgs else {}
        user = (last.get("content") or "").lower() if last.get("role") == "user" else ""
        if body.get("stream") is False or "menejer raqamini" not in user:
            return await super().chat(request)
        self.bodies.append(body)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "X-LLM-Request-ID": "llm_ulash"})
        await resp.prepare(request)

        def ev(delta=None, finish=None):
            return ("data: " + json.dumps({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]},
                                          ensure_ascii=False) + "\n\n").encode()
        await asyncio.sleep(0.2)
        await resp.write(ev({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_op", "type": "function",
                             "function": {"name": "operator_ulash", "arguments": ""}}]}))
        await resp.write(ev({"tool_calls": [{"index": 0, "function": {"arguments": '{"sabab": "noodatiy savol"}'}}]}))
        await resp.write(ev(finish="tool_calls"))
        await resp.write(b"data: [DONE]\n\n")
        return resp


def test_jonli_ulash_telefonda():
    out = {}
    mock = UlashMock()

    async def run(port, mock, stack):
        cid = str(uuid.uuid4())
        out["cid"] = cid
        # ibora LLM javobidek bo'laklarga bo'linib aytiladi — har bo'lak keshda bo'lsin
        out["cached"] = all(stack.tts.cached(p, "uz")
                            for p in vl_call.split_like_llm(business.OPERATOR_TRANSFER_TEXTS["uz"]))
        got, hung = await T.fake_asterisk(port, cid, [T.sil(2.6), T.tone(1540, 1.2), T.sil(9.0)],
                                          info="in|998901112299||")
        out["hung"], out["got"] = hung, got
        await asyncio.sleep(0.5)

    with _cfg(OPERATOR_ULASH=True, BOSH_OPERATOR_RAQAM="907654321"), _soat(ish=True):
        asyncio.run(T._with_operator(run, mock))
    assert out["cached"], "o'tkazish iborasi oldindan keshga yozilmagan (jonli sintez bo'lardi)"
    assert out["hung"], "ibora aytilgach bot go'shak qo'ymadi (Asterisk Dial'ga o'tmaydi)"
    path = os.path.join(config.CALLS_DIR, f"{out['cid']}.next")
    with open(path, encoding="ascii") as f:
        assert f.read() == "907654321"
    rec = jurnal.get_call(out["cid"]) or {}
    bots = [t["bot_text"] for t in rec.get("turns") or []]
    assert any(business.OPERATOR_TRANSFER_TEXTS["uz"] in b for b in bots), bots
    assert not [b for b in mock.bodies if b["messages"][-1]["role"] == "tool"], "tool natijasidan keyin LLM raundi bo'ldi"
    m = murojaat.royxat(call_id=out["cid"])
    assert [r["turi"] for r in m] == ["operator"] and m[0]["mazmun"]["jonli_ulandi"] is True, m
    assert (rec.get("lead_data") or {}).get("keyingi_qadam") == "operator", rec.get("lead_data")
    os.remove(path)
    assert vl_call.private_text("Mening ismim Aziz") and not vl_call.private_text(vl_call.greeting_text(
        vl_call.ALL_PERSONAS[0]))
