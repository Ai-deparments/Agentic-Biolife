"""
Telefonsiz matnli sinov — VoiceLab LLM bilan (telefondagi VoiceLab operatorining o'sha "miyasi": vl_llm.VoiceLabLLM,
prompt, skript, tool'lar). sun_chat.py va sun_avto_sinov.py OPERATOR=voicelab bo'lsa shuni ishlatadi; Gemini kerak emas.

matn.MatnSuhbat bilan bir xil sinxron interfeys (start, reply, hangup, record, markdown, save, tool_names, ended):
hamma VoiceLab so'rovlari bitta event loop'da (VLRuntime) — ulanish suhbatlar orasida qayta ishlatiladi.
KUMUSH: rop_ulash bajarilsa (o'tkazish iborasi aytilgan) — telefondagidek (vl_call._rop_handoff) shu suhbatda ROP
personasi: system prompt ROP varianti, tarix saqlanadi, keyin ROP salomi (alohida navbat).
"""

import asyncio
import json
import time
import uuid

from . import business, matn, personas, prompts, tahlil
from .config import AI_OSHKOR, VL_LLM_MODEL
from .personas import ALL, Persona
from .prompts import build_prompt
from .tools import ToolContext
from .vl_llm import Turn, VoiceLabLLM, VoiceLabText
from .voicelab import VoiceLab, VoiceLabChat

OUT_OPENER = "[SYSTEM: Mijoz go'shakni oldi. Hozir OPENER jumlasini ayt (so'zma-so'z).]"
ROP_TRIGGER = "[SYSTEM: Mijoz savdo bo'limi rahbariga ulandi.]"      # KUMUSH: vl_call.ROP_TRIGGER bilan bir xil


class VLRuntime:
    """Bitta event loop + VoiceLab ulanishi (sinxron skriptlar uchun)."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.vl = VoiceLab()
        self.chat = VoiceLabChat(self.vl)
        self.text = VoiceLabText(VoiceLabChat(self.vl, concurrency=2, live=False))
        self.run(self.vl.start())

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def analyze(self, rec: dict) -> dict | None:
        return self.run(tahlil.analyze(self.text, rec))

    def close(self):
        try:
            self.run(self.chat.drain_all(15))
            self.run(self.vl.close())
        finally:
            self.loop.close()


class VLMatnSuhbat(matn.MatnSuhbat):
    def __init__(self, rt: VLRuntime, direction: str = "in", phone: str = "998900000000",
                 lead_ctx: dict | None = None, persona: Persona | None = None, log=print):
        self.rt = rt
        self.client = None
        self.model = f"voicelab/{VL_LLM_MODEL}"
        self.persona = persona or ALL[0]
        self.direction = "out" if direction == "out" else "in"
        self.phone = phone
        self.log = log
        self.ctx = ToolContext(call_id="matn-" + uuid.uuid4().hex[:8], direction=self.direction, phone=phone)
        prompt = build_prompt(self.persona, self.direction, phone, lead_ctx if self.direction == "out" else None)
        self.llm = VoiceLabLLM(rt.chat, prompt + matn.TEXT_MODE, self.ctx, hold_secs=0, on_tool=self._on_tool,
                               log=lambda m: None)
        self.history = []
        self.turns: list[dict] = []
        self.errors: list[str] = []
        self.tokens: dict = {}
        self.started = time.time()
        self._events: list | None = None
        self.rop = False                         # KUMUSH: ROP personasiga o'tildi (prompt almashdi)

    def _on_tool(self, name: str, args: dict, result: str):
        if self._events is not None:
            self._events.append(("tool", f"{name}({json.dumps(args, ensure_ascii=False)}) → {result}"))

    def start(self) -> str:
        if self.direction == "out":
            return self._vl_turn("Alo?", "Alo?\n" + OUT_OPENER)
        text = business.greeting_in(self.persona.name, AI_OSHKOR)
        self.llm.add_user_text("[SYSTEM: Mijoz qo'ng'iroq qildi.]")
        self.llm.add_model_text(text)
        self.turns.append({"user_text": "", "bot_text": text, "events": [("say", text)]})
        return text

    def reply(self, user_text: str) -> str:
        return self._vl_turn(user_text, user_text)

    def _vl_turn(self, shown: str, sent: str) -> str:
        turn = {"user_text": shown, "bot_text": "", "events": []}
        self.turns.append(turn)
        self._events = turn["events"]
        t = Turn(user_text=sent)

        async def go():
            return "".join([piece async for piece in self.llm.stream(t)])

        try:
            said = " ".join(self.rt.run(go()).split())
        finally:
            self._events = None
        self.llm.commit(t)
        if said:
            turn["events"].append(("say", said))
        turn["bot_text"] = said
        if said and business.is_goodbye(said):            # telefondagidek: xayrlashuv — go'shak
            self.ctx.end_requested = True
        st = self.rt.chat.stats
        self.tokens = {"kirish": st.prompt_tok, "keshdan": st.cached_tok}
        greeting = self._rop_switch()                     # KUMUSH: o'tkazish iborasidan keyin ROP salomi
        return f"{said}\n{greeting}" if greeting else said

    def _rop_switch(self) -> str:
        """KUMUSH (QURILISH_REJASI §5): rop_ulash bajarildi — shu suhbatda ROP personasi (vl_call._rop_handoff bilan
        bir xil tartib): system prompt ROP varianti, tarixga ROP_TRIGGER, keyin ROP salomi alohida navbat bo'lib.
        Qaytaradi: ROP salomi yoki "" (o'tilmagan / kompaniya modullarida ROP yo'q)."""
        build = getattr(prompts, "build_rop_prompt", None)
        persona = getattr(personas, "ROP", None)
        greet = getattr(business, "rop_greeting", None)
        if self.rop or not getattr(self.ctx, "handoff", "") or self.ended or None in (build, persona, greet):
            return ""
        self.rop = True
        self.llm.system = build(persona, self.phone) + matn.TEXT_MODE
        self.llm.add_user_text(ROP_TRIGGER)
        text = greet(self.llm.lang if self.llm.lang in ("uz", "ru") else "uz")
        self.llm.add_model_text(text)
        self.turns.append({"user_text": "", "bot_text": text,
                           "events": [("rop", "savdo bo'limi rahbariga ulandi (ROP personasi)"), ("say", text)]})
        return text

    def analyze(self) -> dict | None:
        return self.rt.analyze(self.record())


class VLMijoz:
    """AI mijoz (avtomatik sinov) — VoiceLab LLM, tool'siz."""

    def __init__(self, rt: VLRuntime, system_prompt: str, outbound: bool):
        self.rt = rt
        self.messages = [{"role": "system", "content": system_prompt}]
        self.tokens: dict = {}
        if outbound:
            self.messages += [{"role": "user", "content": "(Telefoningiz jiringlayapti.)"},
                              {"role": "assistant", "content": "Alo?"}]

    def reply(self, operator_text: str) -> str:
        self.messages.append({"role": "user", "content": operator_text or "(jimlik)"})

        async def go():
            parts = []
            async for ev in self.rt.chat.stream(self.messages, max_tokens=300, temperature=0.7):
                if ev["type"] == "text":
                    parts.append(ev["text"])
            return " ".join("".join(parts).split())

        for _ in range(3):
            text = self.rt.run(go())
            if text:
                self.messages.append({"role": "assistant", "content": text})
                return text
        fallback = "Alo? Eshityapsizmi?"
        self.messages.append({"role": "assistant", "content": fallback})
        return fallback
