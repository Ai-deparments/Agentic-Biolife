"""
SIP: Asterisk AudioSocket <-> Gemini Live — SUN-HIGHTECH operatori (Adamari phone_live.py asosida).

Har TCP ulanish = bitta qo'ng'iroq = bitta Gemini Live sessiya (eshitadi, o'ylaydi, gapiradi).
    Telefon 8 kHz ─► Gemini Live ─► 24 kHz ─► PhonePlayer (8 kHz, 20 ms kadrlar) ─► telefon

Ikki yo'nalish (dialplan CALLS_DIR/<uuid> fayliga yozadi, audiosocket.CallInfo):
  kiruvchi  — salom keshdan darhol chalinadi (0 ms), keyin skript;
  chiquvchi — sun_dialer.py boshlagan: mijoz "alo" desa Gemini o'zi OPENER bilan javob beradi, jim tursa
              OUT_OPENER_WAIT_SECS dan keyin bot o'zi boshlaydi. Lid ma'lumoti (ism, so'rov) navbatdan olinadi.
Qo'ng'iroq tugagach: jurnal (SQLite), fonda AI tahlil va Odoo CRM (tahlil.py).
Liniya himoyalari (Adamari'da sinalgan): moslashuvchi VAD, "gap tugadi" signali, javobsiz qolish eslatmasi,
jimlikda "eshityapsizmi?", xayrlashuvdan keyin go'shak.
"""

import asyncio
import csv
import hashlib
import json
import os
import signal
import socket
import statistics
import time
import uuid

import numpy as np
from google import genai
from google.genai import types

from . import business, jurnal, tahlil
from .audiosocket import (
    KIND_AUDIO, KIND_DTMF, KIND_ERROR, KIND_HANGUP, KIND_UUID, PHONE_BPS, CallInfo, LineVAD, PhonePlayer, Resampler,
    chunk_rms, now, packet, pop_call_info, read_packet,
)
from .config import (
    AI_OSHKOR, BRIDGE_HOST, BRIDGE_PORT, FLUSH_AFTER_SECS, FLUSH_MIN_VOICE_MS, HANGUP_AFTER_GOODBYE_SECS,
    IDLE_PROMPTS, IDLE_TIMEOUT, LIVE_BARGE_IN, LIVE_BARGE_IN_MS, LIVE_CACHE_DIR, LIVE_INPUT_RATE, LIVE_MODEL,
    LIVE_SILENCE_MS, LIVE_START_SENSITIVITY, LIVE_THINKING_BUDGET, LOG_DIR, MAX_CALL_SECS, MAX_IDLE_RETRIES,
    NO_REPLY_MIN_VOICE_MS, NO_REPLY_PROMPT, NO_REPLY_SECS, OUT_OPENER_WAIT_SECS, OUTPUT_RATE, PHONE_RATE,
    PHONE_VAD_THRESHOLD, VAD_NOISE_RATIO,
)
from .personas import ALL as ALL_PERSONAS, Persona, next_persona
from .prompts import build_prompt
from .config import CRM_NARX
from .crm_live import LiveCRM
from .tools import TOOLS, ToolContext, handle_tool_call

MIN_REAL_LATENCY_MS = 250
WRAP_UP_PROMPT = ("Suhbat vaqti tugayapti (bir daqiqa qoldi). Shu gapni tugat, keyingi qadam va vaqtni kelishib ol "
                  "(kelishilmagan bo'lsa — menejer qayta qo'ng'iroq qiladi), lid_saqla, xayrlash va end_call.")
IDLE_POLL_SECS = 0.1
GREETING_CACHE_VERSION = 1


def live_config(prompt: str, persona: Persona, thinking: bool) -> types.LiveConnectConfig:
    sensitivity = {"HIGH": types.StartSensitivity.START_SENSITIVITY_HIGH,
                   "LOW": types.StartSensitivity.START_SENSITIVITY_LOW}.get(LIVE_START_SENSITIVITY)
    cfg = types.LiveConnectConfig(
        system_instruction=types.Content(parts=[types.Part(text=prompt)]),
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(language_codes=["uz-UZ"]),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=persona.voice))),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=False, silence_duration_ms=LIVE_SILENCE_MS, prefix_padding_ms=200,
                start_of_speech_sensitivity=sensitivity),
            activity_handling=(types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS if LIVE_BARGE_IN
                               else types.ActivityHandling.NO_INTERRUPTION),
        ),
        tools=TOOLS,
    )
    if thinking and LIVE_THINKING_BUDGET >= 0:
        cfg.thinking_config = types.ThinkingConfig(thinking_budget=LIVE_THINKING_BUDGET)
    return cfg


# ── Salom keshi: kiruvchi salom har operator (ism + ovoz) uchun bir marta yoziladi ──
def greeting_text(persona: Persona) -> str:
    return business.greeting_in(persona.name, AI_OSHKOR)


def greeting_path(persona: Persona) -> str:
    raw = f"{LIVE_MODEL}|{persona.voice}|{greeting_text(persona)}|v{GREETING_CACHE_VERSION}"
    key = hashlib.sha1(raw.encode()).hexdigest()[:12]
    return os.path.join(LIVE_CACHE_DIR, f"{persona.voice}_{key}.pcm")


def greeting_pcm(persona: Persona) -> bytes | None:
    try:
        with open(greeting_path(persona), "rb") as f:
            return f.read()
    except OSError:
        return None


def trim_silence(pcm: bytes, rate: int = OUTPUT_RATE, threshold: int = 300, pad_ms: int = 80) -> bytes:
    samples = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype=np.int16)
    loud = np.flatnonzero(np.abs(samples.astype(np.int32)) > threshold)
    if loud.size == 0:
        return pcm
    pad = rate * pad_ms // 1000
    start, end = max(0, loud[0] - pad), min(samples.size, loud[-1] + pad)
    return samples[start:end].tobytes()


async def make_greeting_cache(client: genai.Client, persona: Persona) -> str:
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=persona.voice))),
    )
    audio = bytearray()
    async with client.aio.live.connect(model=LIVE_MODEL, config=cfg) as s:
        await s.send_client_content(turns=[types.Content(role="user", parts=[types.Part(
            text=("O'zbek tilida, iliq, ishonchli va ravon, tajribali call-markaz operatori kabi, faqat shu gapni "
                  f'so\'zma-so\'z ayt: "{greeting_text(persona)}"'))])], turn_complete=True)
        async for r in s.receive():
            sc = r.server_content
            if sc and sc.model_turn:
                for part in sc.model_turn.parts:
                    if part.inline_data and part.inline_data.data:
                        audio.extend(part.inline_data.data)
            if sc and sc.turn_complete:
                break
    if not audio:
        raise RuntimeError("Gemini salom audiosini qaytarmadi")
    os.makedirs(LIVE_CACHE_DIR, exist_ok=True)
    path = greeting_path(persona)
    with open(path, "wb") as f:
        f.write(trim_silence(bytes(audio)))
    return path


def _job_context(info: CallInfo) -> dict:
    if info.direction != "out" or not info.job_id:
        return {}
    try:
        job = jurnal.get_job(info.job_id)
        return (job or {}).get("context") or {}
    except Exception:
        return {}


class LiveCall:
    def __init__(self, client: genai.Client, reader, writer, call_id: str, info: CallInfo,
                 persona: Persona | None = None):
        self.client, self.reader, self.writer = client, reader, writer
        self.call_id, self.info, self.tag = call_id, info, call_id[:8]
        self.outbound = info.direction == "out"
        self.persona = persona or next_persona()
        self.started_at = jurnal.now_iso()
        self.lead_ctx = _job_context(info)
        self.ctx = ToolContext(call_id=call_id, direction=info.direction, phone=info.phone, lead_id=info.lead_id)
        # Suhbat davomida CRM'ga operator kabi yozish (fonda, bot gapirishini kutdirmaydi)
        self.crm = LiveCRM(client, call_id, info.direction, info.phone, lead_id=info.lead_id,
                           started_at=self.started_at, log=self.log)
        if CRM_NARX and self.crm.enabled:                # hisobla: КП to'ldiriladi, CRM narxi mijozga aytiladi
            self.ctx.quote = self.crm.quote
        self.player = PhonePlayer(writer)
        self.generating = False
        self.last_voice_at = 0.0
        self.awaiting_reply = False
        self.last_activity = now()
        self.idle_count = 0
        self.user_text = ""
        self.bot_text = ""
        self.turn_ms: float | None = None
        self.turns: list[dict] = []
        self.voiced_ms = 0.0
        self.drop_until_turn_end = False
        self.barge_ins = 0
        self.vad = LineVAD(PHONE_VAD_THRESHOLD, VAD_NOISE_RATIO)
        self.user_voiced_ms = 0.0
        self.flushed = False
        self.flushes = 0
        self.no_reply_nudges = 0
        self.bot_started = False            # bot birinchi marta gapirdimi (chiquvchi OPENER uchun)
        self.session_started = now()
        self.wrap_up_sent = False

    def log(self, msg: str):
        print(f"  [{time.strftime('%H:%M:%S')}] [{self.tag}] {msg}", flush=True)

    @property
    def bot_speaking(self) -> bool:
        return self.generating or self.player.is_audible(now())

    async def run(self):
        started = now()
        kind = "CHIQUVCHI" if self.outbound else "kiruvchi"
        self.log(f"Qo'ng'iroq boshlandi ({kind}), raqam: {self.info.phone or 'noma`lum'}, "
                 f"lid: {self.info.lead_id or '-'}, operator: {self.persona.name}")
        try:
            await asyncio.to_thread(jurnal.start_call, self.call_id, self.info.direction, self.info.phone,
                                    self.info.lead_id, self.info.job_id, self.persona.name)
        except Exception as e:
            self.log(f"jurnalga yozilmadi: {e!r}")
        greeting = None if self.outbound else greeting_pcm(self.persona)
        if greeting:
            self.player.enqueue(greeting)
            self.player.enqueue(b"")
            self.bot_started = True
        prompt = build_prompt(self.persona, self.info.direction, self.info.phone, self.lead_ctx)
        player_task = asyncio.create_task(self.player.run())
        try:
            for thinking in (True, False):
                try:
                    cfg = live_config(prompt, self.persona, thinking)
                    async with self.client.aio.live.connect(model=LIVE_MODEL, config=cfg) as s:
                        self.log(f"Gemini Live ulandi ({(now() - started) * 1000:.0f} ms)")
                        await self._session(s, cached_greeting=greeting is not None)
                    return
                except Exception as e:
                    if thinking and any(k in str(e).lower() for k in ("thinking", "invalid", "1007", "400")):
                        self.log(f"thinking sozlamasi qabul qilinmadi — usiz ulanmoqda ({str(e)[:80]})")
                        continue
                    raise
        finally:
            player_task.cancel()
            await asyncio.gather(player_task, return_exceptions=True)
            self._summary(now() - started)

    async def _session(self, session, cached_greeting: bool):
        extra: list[asyncio.Task] = []
        if self.outbound:
            extra.append(asyncio.create_task(self.outbound_opener(session)))
        elif cached_greeting:
            # Salom keshdan chaldi — Gemini tarixiga "buni o'zing aytding" deb yozamiz (qaytadan aytmasin)
            await session.send_client_content(
                turns=[types.Content(role="model", parts=[types.Part(text=greeting_text(self.persona))])],
                turn_complete=False)
        else:
            await self._say(session, f'Mijoz qo\'ng\'iroq qildi. Faqat shu salomni ayt: "{greeting_text(self.persona)}"')
        self.session_started = now()
        tasks = [asyncio.create_task(self.phone_in(session)), asyncio.create_task(self.receive(session)),
                 asyncio.create_task(self.idle_monitor(session))]
        try:
            done, _ = await asyncio.wait(tasks, timeout=MAX_CALL_SECS, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                self.log(f"{MAX_CALL_SECS} s limit — go'shak qo'yilmoqda")
            for t in done:
                if not t.cancelled() and t.exception():
                    raise t.exception()
        finally:
            for t in tasks + extra:
                t.cancel()
            await asyncio.gather(*tasks, *extra, return_exceptions=True)

    async def _say(self, session, instruction: str):
        await session.send_client_content(
            turns=[types.Content(role="user", parts=[types.Part(text=f"[SYSTEM: {instruction}]")])], turn_complete=True)
        self.last_activity = now()

    async def outbound_opener(self, session):
        """Chiquvchi: mijoz "alo" desa — Gemini o'zi OPENER bilan javob beradi. Jim tursa (OUT_OPENER_WAIT_SECS)
        yoki "alo"dan keyin 2,2 s javob chiqmasa — OPENER'ni o'zimiz so'raymiz ("eshitmadim" deb qolmasin)."""
        t0 = now()
        while not self.bot_started and not self.generating:
            await asyncio.sleep(0.1)
            if self.awaiting_reply:
                if now() - self.last_voice_at >= 2.2:
                    why = "mijoz gapirdi, javob chiqmadi"
                    break
            elif now() - t0 >= OUT_OPENER_WAIT_SECS:
                why = "mijoz jim"
                break
            if now() - t0 > 15:
                return
        else:
            return
        self.awaiting_reply = False
        self.user_voiced_ms = 0.0
        self.log(f"chiquvchi: {why} — OPENER bilan o'zimiz boshlaymiz")
        await self._say(session, "Mijoz go'shakni oldi. Hozir OPENER jumlasini ayt (so'zma-so'z).")

    # ── telefon → Gemini ──
    async def phone_in(self, session):
        to_live = Resampler(PHONE_RATE, LIVE_INPUT_RATE, quality="QQ") if LIVE_INPUT_RATE != PHONE_RATE else None
        mime = f"audio/pcm;rate={LIVE_INPUT_RATE}"
        try:
            while True:
                kind, payload = await read_packet(self.reader)
                if kind == KIND_AUDIO:
                    voiced = self.vad.is_voiced(chunk_rms(payload))
                    if voiced and self.flushed and not self.bot_speaking:
                        self.flushed = False
                    if LIVE_BARGE_IN and voiced and self.player.buf:
                        self.voiced_ms += len(payload) / PHONE_BPS * 1000
                        if self.voiced_ms >= LIVE_BARGE_IN_MS:
                            self._barge_in("lokal")
                    elif not voiced:
                        self.voiced_ms = 0.0
                    if voiced and not self.bot_speaking:
                        self.last_voice_at = now()
                        self.awaiting_reply = True
                        self.user_voiced_ms += len(payload) / PHONE_BPS * 1000
                    pcm = to_live(payload) if to_live else payload
                    if pcm:
                        await session.send_realtime_input(audio=types.Blob(data=pcm, mime_type=mime))
                elif kind == KIND_DTMF:
                    self.log(f"DTMF: {payload.decode(errors='replace')}")
                elif kind == KIND_HANGUP:
                    self.log("Mijoz go'shakni qo'ydi")
                    return
                elif kind == KIND_ERROR:
                    self.log(f"Asterisk xatosi: {payload.hex()}")
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            self.log("Asterisk ulanishi uzildi")

    # ── Gemini → telefon ──
    async def receive(self, session):
        while True:
            async for r in session.receive():
                if r.tool_call:
                    await self._tools(session, r.tool_call.function_calls)
                    continue
                sc = r.server_content
                if not sc:
                    continue
                if sc.interrupted:
                    if self.player.is_audible(now()) and not self.drop_until_turn_end:
                        self._barge_in("gemini")
                    self.player.interrupt()
                    self.generating = False
                    self.drop_until_turn_end = False
                    continue
                if sc.model_turn:
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data and self.drop_until_turn_end:
                            continue
                        if part.inline_data and part.inline_data.data:
                            self.bot_started = True
                            if not self.generating and self.awaiting_reply and self.last_voice_at:
                                self.awaiting_reply = False
                                self.user_voiced_ms = 0.0
                                self.flushed = False
                                last_voice = self.last_voice_at

                                def on_start(t, lv=last_voice):
                                    self.turn_ms = (t - lv) * 1000
                                    note = "" if self.turn_ms >= MIN_REAL_LATENCY_MS else " (noaniq)"
                                    self.log(f"⚡ gap tugadi → telefonga ovoz: {self.turn_ms:.0f} ms{note}")
                                self.player.enqueue(part.inline_data.data, on_start)
                            else:
                                self.player.enqueue(part.inline_data.data)
                            self.generating = True
                if sc.input_transcription and sc.input_transcription.text:
                    self.user_text += sc.input_transcription.text
                    self.last_activity = now()
                    self.idle_count = 0
                if sc.output_transcription and sc.output_transcription.text:
                    self.bot_text += sc.output_transcription.text
                if sc.turn_complete:
                    self.player.enqueue(b"")
                    self.generating = False
                    self.drop_until_turn_end = False
                    self.last_activity = now()
                    self._end_turn()
                    if self.ctx.end_requested:
                        while self.player.is_audible(now()):
                            await asyncio.sleep(0.1)
                        await asyncio.sleep(HANGUP_AFTER_GOODBYE_SECS)
                        self.log("Operator go'shakni qo'ydi")
                        return

    def _barge_in(self, source: str):
        self.player.interrupt()
        self.voiced_ms = 0.0
        if self.generating:
            self.drop_until_turn_end = True
            self.generating = False
        self.barge_ins += 1
        self.bot_text += " [bo'lindi]"
        self.log(f"✋ mijoz gapni bo'ldi ({source}) — bot to'xtadi")

    async def _tools(self, session, calls):
        async def run(fc):
            args = dict(fc.args or {})
            self.log(f"🔧 {fc.name}({json.dumps(args, ensure_ascii=False)[:160]})")
            try:
                result = await handle_tool_call(fc.name, args, self.ctx)
            except Exception as e:                 # tool xatosi qo'ng'iroqni uzmasin — modelga aytamiz
                self.log(f"tool xatosi {fc.name}: {e!r}")
                result = json.dumps({"ok": False, "error": "internal error", "hint": (
                    "Could not process this. If it was a number, repeat it back to the customer and try again; "
                    "otherwise continue the script.")})
            if fc.name == "lid_saqla":            # servis to'xtab qolsa ham ma'lumot yo'qolmasin
                self.crm.on_save(self.turns, self.ctx.lead, self.ctx.calc)
                try:
                    await asyncio.to_thread(jurnal.update_lead_data, self.call_id, self.ctx.lead, self.ctx.calc)
                except Exception as e:
                    self.log(f"lid jurnalga yozilmadi: {e!r}")
            return types.FunctionResponse(id=fc.id, name=fc.name, response={"result": result})
        responses = await asyncio.gather(*(run(fc) for fc in calls))
        await session.send_tool_response(function_responses=list(responses))

    def _end_turn(self):
        user, bot = " ".join(self.user_text.split()), " ".join(self.bot_text.split())
        if not user and not bot:
            return
        if user:
            self.log(f"🗣️  Mijoz: {user}")
        self.log(f"🤖 Bot: {bot}")
        self.turns.append({"time": time.strftime("%H:%M:%S"), "latency_ms": f"{self.turn_ms:.0f}" if self.turn_ms else "",
                           "user_text": user, "bot_text": bot})
        self.user_text = self.bot_text = ""
        self.turn_ms = None
        if user:
            self.crm.on_turn(self.turns, self.ctx.lead, self.ctx.calc)
        if not self.ctx.end_requested and business.is_goodbye(bot):
            self.ctx.end_requested = True
            self.log("👋 xayrlashuv aytildi — go'shak qo'yiladi")

    # ── Jimlik va "javobsiz qolish" himoyasi ──
    def _user_spoke_no_reply(self, secs: float, min_voice_ms: float) -> bool:
        return (self.awaiting_reply and not self.bot_speaking and self.user_voiced_ms >= min_voice_ms
                and now() - self.last_voice_at >= secs)

    def flush_due(self) -> bool:
        return not self.flushed and self._user_spoke_no_reply(FLUSH_AFTER_SECS, FLUSH_MIN_VOICE_MS)

    def no_reply_due(self) -> bool:
        return self._user_spoke_no_reply(NO_REPLY_SECS, NO_REPLY_MIN_VOICE_MS)

    async def idle_monitor(self, session):
        while True:
            await asyncio.sleep(IDLE_POLL_SECS)
            if self.flush_due():
                self.flushed = True
                self.flushes += 1
                await session.send_realtime_input(audio_stream_end=True)
                continue
            if not self.wrap_up_sent and now() - self.session_started >= MAX_CALL_SECS - min(75, MAX_CALL_SECS // 5):
                self.wrap_up_sent = True
                self.log("[LIMIT] suhbat vaqti tugayapti — yakunlash eslatmasi")
                await self._say(session, WRAP_UP_PROMPT)
                continue
            if self.no_reply_due():
                self.awaiting_reply = False
                self.user_voiced_ms = 0.0
                self.no_reply_nudges += 1
                self.log(f"[JAVOBSIZ] mijoz gapirdi, {NO_REPLY_SECS:.0f} s javob yo'q — modelga eslatma")
                await self._say(session, NO_REPLY_PROMPT)
                continue
            if self.bot_speaking or self.awaiting_reply:
                self.last_activity = now()
                continue
            if now() - self.last_activity < IDLE_TIMEOUT:
                continue
            self.idle_count += 1
            if self.idle_count > MAX_IDLE_RETRIES:
                self.log("[IDLE] mijoz javob bermadi — go'shak qo'yilmoqda")
                return
            self.log(f"[IDLE] {self.idle_count}-urinish")
            await self._say(session, IDLE_PROMPTS.get(self.idle_count, IDLE_PROMPTS[MAX_IDLE_RETRIES]))

    def record(self, secs: float) -> dict:
        lat = [float(t["latency_ms"]) for t in self.turns
               if t["latency_ms"] and float(t["latency_ms"]) >= MIN_REAL_LATENCY_MS]
        return {
            "id": self.call_id, "direction": self.info.direction, "started_at": self.started_at, "duration_s": secs,
            "phone": self.info.phone, "lead_id": self.info.lead_id, "job_id": self.info.job_id,
            "persona": self.persona.name, "turns": self.turns, "lead_data": self.ctx.lead, "calc": self.ctx.calc,
            "latency_p50_ms": statistics.median(lat) if lat else None, "barge_ins": self.barge_ins,
            "odoo_status": "kutmoqda",
        }

    def _summary(self, secs: float):
        self.crm.stop()
        self._end_turn()
        rec = self.record(secs)
        lat = rec["latency_p50_ms"]
        self.log(f"Qo'ng'iroq tugadi: {secs:.0f} s, {len(self.turns)} ta turn, kechikish p50: "
                 f"{f'{lat:.0f} ms' if lat else '—'}, bo'lishlar: {self.barge_ins}, "
                 f"lid_saqla: {'ha' if self.ctx.lead else 'yo`q'}")
        if self.turns:
            try:
                os.makedirs(LOG_DIR, exist_ok=True)
                path = os.path.join(LOG_DIR, f"sip_{time.strftime('%Y%m%d_%H%M%S')}_{self.tag}.csv")
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.DictWriter(f, fieldnames=list(self.turns[0]))
                    w.writeheader()
                    w.writerows(self.turns)
            except OSError as e:
                self.log(f"CSV yozilmadi: {e}")
        try:
            jurnal.finish_call(rec)
        except Exception as e:                         # jurnal xatosi qo'ng'iroqqa ta'sir qilmasin
            self.log(f"Jurnalga yozilmadi: {e!r}")
        try:
            tahlil.schedule(self.client, rec, before=self._crm_done(rec))   # fonda: AI tahlil va Odoo
        except Exception as e:
            self.log(f"Tahlil boshlanmadi: {e!r}")

    async def _crm_done(self, rec: dict):
        """Yakuniy yozuvdan oldin: suhbat davomidagi CRM yozuvi tugasin, o'sha lid ishlatilsin (dublikat yo'q)."""
        await self.crm.finish()
        if self.crm.lead_id:
            rec["odoo_lead_id"] = self.crm.lead_id
            try:
                await asyncio.to_thread(jurnal.set_odoo, self.call_id, "kutmoqda", lead_id=self.crm.lead_id)
            except Exception as e:
                self.log(f"jurnalga lid yozilmadi: {e!r}")


ACTIVE: set = set()          # hozirgi qo'ng'iroqlar (to'g'ri to'xtatish uchun)


async def handle_connection(client: genai.Client, reader, writer):
    sock = writer.get_extra_info("socket")
    if sock is not None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    task = asyncio.current_task()
    ACTIVE.add(task)
    try:
        kind, payload = await asyncio.wait_for(read_packet(reader), timeout=5)
        if kind != KIND_UUID or len(payload) != 16:
            print(f"  Birinchi paket UUID emas (tur={kind:#x}), ulanish yopildi")
            return
        call_id = str(uuid.UUID(bytes=payload))
        await LiveCall(client, reader, writer, call_id, pop_call_info(call_id)).run()
    except Exception as e:
        print(f"  [SIP] qo'ng'iroqda xato: {e!r}", flush=True)
    finally:
        ACTIVE.discard(task)
        try:
            if not writer.is_closing():
                writer.write(packet(KIND_HANGUP))
                await writer.drain()
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def serve(client: genai.Client, host: str = BRIDGE_HOST, port: int = BRIDGE_PORT, drain_secs: int = 120):
    try:
        n = jurnal.recover_stuck_calls()
        if n:
            print(f"  {n} ta tugallanmay qolgan qo'ng'iroq yopildi (lid ma'lumoti bo'lsa — Odoo'ga yoziladi)")
    except Exception as e:
        print(f"  jurnal tiklanmadi: {e!r}")
    server = await asyncio.start_server(lambda r, w: handle_connection(client, r, w), host, port)
    ops = ", ".join(f"{p.name} ({p.voice}, salom: {'ha' if greeting_pcm(p) else 'YO`Q'})" for p in ALL_PERSONAS)
    print(f"\n  SUN-HIGHTECH — AI OPERATOR (Gemini Live, SIP)\n  Model {LIVE_MODEL} | jimlik {LIVE_SILENCE_MS} ms | "
          f"barge-in: {'ha' if LIVE_BARGE_IN else 'yo`q'} ({LIVE_BARGE_IN_MS} ms)\n  Operator: {ops}\n"
          f"  📞 AudioSocket server tayyor: {host}:{port}\n", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):     # Windows
            pass
    retry = asyncio.create_task(tahlil.retry_loop(client))
    try:
        await stop.wait()
    finally:
        server.close()                                  # yangi qo'ng'iroq qabul qilinmaydi
        retry.cancel()
        if ACTIVE:
            print(f"  To'xtatish: {len(ACTIVE)} ta qo'ng'iroq tugashi kutilmoqda (≤{drain_secs} s)", flush=True)
            _, pending = await asyncio.wait(set(ACTIVE), timeout=drain_secs)
            for t in pending:                           # vaqt tugadi — yopamiz, _summary baribir yozadi
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        if tahlil._background:                          # tahlil va Odoo yozuvi tugasin
            await asyncio.wait(set(tahlil._background), timeout=60)
        await asyncio.gather(retry, return_exceptions=True)
